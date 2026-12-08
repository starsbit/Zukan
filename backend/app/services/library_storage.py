"""Persistent NAS library discovery and verified, resumable relocation."""

from __future__ import annotations
import asyncio
import logging
import time
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import select, text
from backend.app.config import settings
from backend.app.storage.filesystem import (
    MARKER as MARKER, current_filesystem, configured_filesystem,
    prepare_library_root, ensure_marker as initialize_marker, file_digest,
    publish_without_overwrite, StorageUnavailable,
)
from backend.app.storage.io import run_storage_io
from backend.app.storage.migration import copy_verified, cleanup_verified_source
from backend.app.storage.scanner import (
    KnownAsset, IngestCandidate, ingest_candidates, scan_files, discover_paths as walk_library,
)
from backend.app.database import AsyncSessionLocal, engine
from backend.app.models.background_jobs import BackgroundJobType
from backend.app.models.embeddings import MediaEmbedding
from backend.app.models.library_storage import LibraryStorage, StorageMigration
from backend.app.models.media import Media, ProcessingStatus, TaggingStatus
from backend.app.repositories.background_jobs import BackgroundJobRepository
from backend.app.services.background_jobs import JOBS_CHANNEL, enqueue_job
from backend.app.services.events import (
    EVENT_MEDIA_UPDATED,
    EVENT_STORAGE_UPDATED,
    publish_event,
)
from backend.app.services.storage_gate import storage_gate
from backend.app.utils.library_paths import (
    contained_path,
    root_path,
    validate_generated_dir,
    validate_ingest_dir,
)
from backend.app.utils.media_detection import resolve_supported_media_type
from backend.app.utils.media_metadata import extract_media_metadata
from backend.app.utils.thumbnails import generate_media_assets

logger = logging.getLogger(__name__)
PATH_FIELDS = ("filepath", "thumbnail_path", "poster_path", "preview_path")
REJECTED_DIR = "rejected"
INGEST_SETTLE_SECONDS = 10
STORAGE_JOB_TYPES = (
    BackgroundJobType.SCAN_LIBRARY,
    BackgroundJobType.INGEST_LIBRARY,
    BackgroundJobType.STORAGE_MIGRATION,
)
job_tasks: set[asyncio.Task] = set()
scan_lock = asyncio.Lock()
control_lock = asyncio.Lock()


def storage_available(root: Path | None = None, identity: str | None = None) -> bool:
    if root is None:
        return current_filesystem().available()
    return configured_filesystem(root, identity).available()


def legacy_relative(value: str, root: Path) -> str:
    raw = Path(value)
    # Original installs recorded either absolute paths or storage/xx/file paths.
    candidate = raw.absolute()
    root = root.absolute()
    if candidate.is_relative_to(root):
        relative = str(candidate.relative_to(root))
    else:
        raise ValueError(f'Legacy media path is outside the configured storage root: {value}')
    contained_path(root, relative)
    return relative


def apply_config(config: LibraryStorage):
    settings.storage_dir = Path(config.root)
    settings.generated_files_dir = config.generated_dir
    settings.ingest_dir = config.ingest_dir
    settings.library_root_identity = config.root_identity
    settings.library_paths_relative = True


async def acquire_storage_lease():
    # The filesystem gate belongs to one API process. Enforce that invariant
    # across replicas/workers instead of allowing an unsafe second writer.
    connection = await engine.connect()
    try:
        locked = await connection.scalar(text('SELECT pg_try_advisory_lock(1515544910)'))
        await connection.commit()
        if not locked:
            raise RuntimeError('Another Zukan API process owns this library; run a single API worker')
        return connection
    except BaseException:
        await connection.close()
        raise


async def release_storage_lease(connection):
    if connection is not None:
        try:
            await connection.execute(text('SELECT pg_advisory_unlock(1515544910)'))
        finally:
            await connection.close()


async def pause_version_trigger(db):
    exists = await db.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_trigger WHERE tgrelid = 'media'::regclass AND tgname = 'trg_media_version' AND tgenabled <> 'D')"))
    if exists:
        await db.execute(text('ALTER TABLE media DISABLE TRIGGER trg_media_version'))
    return exists


async def restore_version_trigger(db, paused):
    await db.flush()
    if paused:
        await db.execute(text('ALTER TABLE media ENABLE TRIGGER trg_media_version'))


async def initialize_library():
    async with AsyncSessionLocal() as db:
        bind = db.get_bind() if hasattr(db, "get_bind") else None
        if bind is not None and bind.dialect.name == "postgresql":
            await db.execute(text("SELECT pg_advisory_xact_lock(1515544913)"))
        config = await db.get(LibraryStorage, 1)
        if config is None and settings.demo_mode:
            raise RuntimeError("Demo mode requires a database cloned from an initialized Zukan instance")
        if config is None:
            root = settings.storage_dir.absolute()
            identity = await run_storage_io(prepare_library_root, root, settings.library_mount_path,
                                            tuple(x.strip() for x in settings.library_mount_types.split(",") if x.strip()))
            config = LibraryStorage(id=1, root=str(root), generated_dir='.zukan', ingest_dir='ingest', ingest_interval_seconds=60)
            config.root_identity = identity
            paused = await pause_version_trigger(db)
            for media in (await db.scalars(select(Media))).all():
                for field in PATH_FIELDS:
                    value = getattr(media, field)
                    if value:
                        setattr(media, field, legacy_relative(value, root))
            db.add(config)
            await restore_version_trigger(db, paused)
            await db.commit()
        apply_config(config)
        storage_gate.available = await run_storage_io(storage_available)


async def reload_storage_config() -> None:
    async with AsyncSessionLocal() as db:
        config = await db.get(LibraryStorage, 1)
        if config is not None:
            apply_config(config)


async def has_active_storage_jobs(db) -> bool:
    return await BackgroundJobRepository(db).has_active_jobs(STORAGE_JOB_TYPES)


async def _latest_migration_status(db) -> str | None:
    latest = await db.scalar(
        select(StorageMigration).order_by(StorageMigration.created_at.desc()).limit(1)
    )
    return latest.state if isinstance(latest, StorageMigration) else None


async def publish_storage_updated(
    db,
    *,
    scanning: bool,
    available: bool | None = None,
    migration_status: str | None = None,
) -> None:
    await publish_event(
        db,
        EVENT_STORAGE_UPDATED,
        {
            "scanning": scanning,
            "available": storage_gate.available if available is None else available,
            "migration_status": migration_status,
        },
    )


async def sync_storage_state_from_event(data: dict) -> None:
    if "available" in data:
        next_available = bool(data["available"])
        if storage_gate.available != next_available:
            storage_gate.invalidate_availability_cache()
        storage_gate.available = next_available
    migration_status = data.get("migration_status")
    if migration_status in ("copying", "verifying", "cleanup"):
        async with storage_gate.condition:
            storage_gate.pending = True
            storage_gate.paused = True
            storage_gate.invalidate_availability_cache()
            storage_gate.condition.notify_all()
    elif migration_status in (None, "complete", "failed", "cleanup_pending"):
        async with storage_gate.condition:
            storage_gate.pending = False
            storage_gate.paused = False
            storage_gate.invalidate_availability_cache()
            storage_gate.condition.notify_all()
    await reload_storage_config()


def ensure_marker(root: Path, identity: str | None = None) -> str:
    return initialize_marker(configured_filesystem(root), identity)


async def get_storage_status(db):
    config = await db.get(LibraryStorage, 1)
    availability_error = None
    try:
        await run_storage_io(current_filesystem().snapshot)
        available = True
    except OSError as exc:
        available = False
        availability_error = str(exc)
    storage_gate.available = available
    latest = await db.scalar(
        select(StorageMigration).order_by(StorageMigration.created_at.desc()).limit(1)
    )
    conflicts = (
        await db.scalars(select(Media).where(Media.file_status != "available"))
    ).all()
    return {
        "root": config.root,
        "generated_dir": config.generated_dir,
        "folder_configured": config.folder_configured,
        "ingest_dir": config.ingest_dir,
        "ingest_interval_seconds": config.ingest_interval_seconds,
        "available": available,
        "availability_error": availability_error,
        "mount_path": str(settings.library_mount_path) if settings.library_mount_path else None,
        "scanning": scan_lock.locked() or await has_active_storage_jobs(db),
        "last_scan": config.last_scan,
        "last_ingest": config.last_ingest,
        "migration": job_status(latest) if latest else None,
        "conflicts": [
            {"id": str(m.id), "path": m.filepath, "status": m.file_status}
            for m in conflicts
        ],
    }


def job_status(job):
    return {'id': job.id, 'state': job.state, 'error': job.error,
            'source_root': job.source_root, 'destination_root': job.destination_root,
            'total_files': len(job.manifest),
            'copied_files': sum(bool(x.get('copied')) for x in job.manifest),
            'cleaned_files': sum(bool(x.get('cleaned')) for x in job.manifest)}


async def confirm_storage_folder(db, root: str):
    if storage_gate.paused:
        raise ValueError('Wait for migration to finish before confirming the folder')
    async with control_lock, storage_gate.operation():
        config = await db.get(LibraryStorage, 1, populate_existing=True)
        if root != config.root:
            raise ValueError('The library folder changed; refresh and confirm the current folder')
        if not await run_storage_io(storage_available, Path(config.root), config.root_identity):
            raise ValueError('The library folder must be available, readable and writable')
        await run_storage_io(configured_filesystem(Path(config.root), config.root_identity).probe_writable)
        config.folder_configured = True
        await db.commit()
    return {'folder_configured': True}


async def update_storage_settings(db, changes):
    if storage_gate.paused:
        raise ValueError("Wait for migration to finish")
    async with control_lock, storage_gate.operation(require_available=False):
        if (
            storage_gate.migration_lock.locked()
            or scan_lock.locked()
            or await has_active_storage_jobs(db)
        ):
            raise ValueError("Wait for the current storage operation to finish")
        config = await db.get(LibraryStorage, 1)
        generated = changes.get("generated_dir")
        if generated is not None:
            validate_generated_dir(generated)
        ingest = changes.get("ingest_dir")
        if ingest is not None:
            validate_ingest_dir(ingest, generated or config.generated_dir)
            prefix = ingest.rstrip("/") + "/"
            cataloged = await db.scalar(
                select(Media.id).where(Media.filepath.startswith(prefix, autoescape=True)).limit(1)
            )
            if cataloged:
                raise ValueError("The ingest folder must not contain files already in the library")
        for key, value in changes.items():
            setattr(config, key, value)
        await BackgroundJobRepository(db).notify_channel(
            JOBS_CHANNEL, "reload_storage_config"
        )
        await publish_storage_updated(
            db,
            scanning=False,
            migration_status=await _latest_migration_status(db),
        )
        await db.commit()
        apply_config(config)
    return await get_storage_status(db)


def inspect_destination(destination: str, manifest: list, source: Path):
    target = Path(destination)
    if not target.is_absolute() or target.is_symlink():
        raise ValueError('Destination must be an absolute, mounted directory')
    target = target.resolve()
    if target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('Source and destination must not overlap')
    if not target.is_dir():
        raise ValueError('Destination directory does not exist; mount it first')
    configured_filesystem(target).probe_writable()
    required = 0
    for entry in manifest:
        src = contained_path(source, entry['source'])
        size, digest = file_digest(src)
        if (size, digest) != (entry['size'], entry['sha256']):
            raise ValueError(f"Source changed: {entry['source']}")
        dest = contained_path(target, entry['destination'])
        if dest.exists():
            if file_digest(dest) != (size, digest):
                raise ValueError(f"Destination contains different content: {entry['destination']}")
        else:
            required += size
    if shutil.disk_usage(target).free < required:
        raise ValueError('Insufficient destination space')
    return {'destination_root': str(target), 'required_bytes': required, 'total_files': len(manifest)}


async def build_manifest(db):
    entries = []
    for media in (await db.scalars(select(Media).execution_options(populate_existing=True))).all():
        for field in PATH_FIELDS:
            relative = getattr(media, field)
            if not relative:
                continue
            path = contained_path(root_path(), relative)
            try:
                size, digest = await run_storage_io(file_digest, path)
            except FileNotFoundError as exc:
                raise ValueError(f'Source asset is missing: {relative}. Open Database maintenance to review and clean missing records before migration.') from exc
            if field == "filepath" and media.sha256 and digest != media.sha256 and media.file_status == "available":
                raise ValueError(f"Source content changed; scan and review it before migration: {relative}")
            destination = relative
            if field != 'filepath':
                folder = {
                    'thumbnail_path': 'thumbnails',
                    'poster_path': 'posters',
                    'preview_path': 'previews',
                }[field]
                destination = f'{settings.generated_files_dir}/{folder}/{media.id.hex[:2]}/{media.id.hex}{path.suffix}'
            entries.append({'media_id': str(media.id), 'field': field, 'source': relative,
                            'destination': destination, 'size': size, 'sha256': digest,
                            'media_type': getattr(media.media_type, 'value', media.media_type),
                            'copied': False, 'cleaned': False})
    return entries


async def validate_destination(db, destination):
    if not await run_storage_io(storage_available):
        raise ValueError('Source library is unavailable')
    manifest = await build_manifest(db)
    return await run_storage_io(inspect_destination, destination, manifest, root_path())


async def start_migration(db, destination):
    async with control_lock:
        return await _start_migration(db, destination)


async def _start_migration(db, destination):
    if (
        storage_gate.migration_lock.locked()
        or scan_lock.locked()
        or job_tasks
        or await has_active_storage_jobs(db)
    ):
        raise ValueError('A storage operation is already running')
    unfinished = await db.scalar(select(StorageMigration).where(StorageMigration.state != 'complete').limit(1))
    if unfinished:
        raise ValueError('Resume the existing migration before starting another')
    # Hold writer pause through manifest construction, then transfer it to the job.
    async with storage_gate.migration():
        manifest = await build_manifest(db)
        if not await run_storage_io(storage_available):
            raise ValueError('Source library is unavailable')
        result = await run_storage_io(inspect_destination, destination, manifest, root_path())
        target = Path(result['destination_root'])
        identity = await run_storage_io(ensure_marker, target)
        job = StorageMigration(id=str(uuid.uuid4()), source_root=str(root_path()),
                               destination_root=str(target), destination_identity=identity,
                               state='copying', source_identity=settings.library_root_identity, manifest=manifest)
        db.add(job)
        await db.flush()
        previous_pending = storage_gate.pending
        previous_paused = storage_gate.paused
        storage_gate.pending = True
        storage_gate.paused = True
        try:
            await enqueue_job(
                db,
                BackgroundJobType.STORAGE_MIGRATION,
                payload={"migration_id": job.id},
                dedupe_key=f"storage_migration:{job.id}",
                priority=20,
                max_attempts=1,
            )
            await publish_storage_updated(db, scanning=True, migration_status=job.state)
            await db.commit()
        except BaseException:
            storage_gate.pending = previous_pending
            storage_gate.paused = previous_paused
            async with storage_gate.condition:
                storage_gate.invalidate_availability_cache()
                storage_gate.condition.notify_all()
            raise
    return job_status(job)


async def resume_migration_job(db, job: StorageMigration):
    if job_tasks or scan_lock.locked() or await has_active_storage_jobs(db):
        raise ValueError('A storage operation is already running')
    if job.state != 'complete':
        previous_pending = storage_gate.pending
        previous_paused = storage_gate.paused
        async with storage_gate.condition:
            storage_gate.pending = True
            storage_gate.paused = True
            storage_gate.invalidate_availability_cache()
            storage_gate.condition.notify_all()
        try:
            await enqueue_job(
                db,
                BackgroundJobType.STORAGE_MIGRATION,
                payload={"migration_id": job.id},
                dedupe_key=f"storage_migration:{job.id}",
                priority=20,
                max_attempts=1,
            )
            await publish_storage_updated(db, scanning=True, migration_status=job.state)
            await db.commit()
        except BaseException:
            async with storage_gate.condition:
                storage_gate.pending = previous_pending
                storage_gate.paused = previous_paused
                storage_gate.invalidate_availability_cache()
                storage_gate.condition.notify_all()
            raise
    return job_status(job)


async def enqueue_scan_library(db) -> dict[str, str]:
    if storage_gate.paused or scan_lock.locked() or await has_active_storage_jobs(db):
        raise ValueError("A scan or migration is already running")
    await enqueue_job(
        db,
        BackgroundJobType.SCAN_LIBRARY,
        dedupe_key="scan_library",
        priority=15,
        max_attempts=1,
    )
    await publish_storage_updated(
        db, scanning=True, migration_status=await _latest_migration_status(db)
    )
    await db.commit()
    return {"status": "queued"}


async def enqueue_ingest_library(db) -> dict[str, str]:
    if storage_gate.paused or scan_lock.locked() or await has_active_storage_jobs(db):
        raise ValueError("A scan or migration is already running")
    await enqueue_job(
        db,
        BackgroundJobType.INGEST_LIBRARY,
        dedupe_key="ingest_library",
        priority=15,
        max_attempts=1,
    )
    await publish_storage_updated(
        db, scanning=True, migration_status=await _latest_migration_status(db)
    )
    await db.commit()
    return {"status": "queued"}


def spawn_job(job_id):
    storage_gate.pending = True
    storage_gate.paused = True
    task = asyncio.create_task(run_migration(job_id))
    job_tasks.add(task)
    task.add_done_callback(job_tasks.discard)


async def save_manifest(db, job, manifest):
    job.manifest = [dict(entry) for entry in manifest]
    await db.commit()


def verify_manifest(target: Path, manifest: list):
    for entry in manifest:
        path = contained_path(target, entry['destination'])
        if file_digest(path) != (entry['size'], entry['sha256']):
            raise ValueError(f'Destination verification failed: {path}')
        # Exercise the exact paths consumed by responses and processing services.
        with path.open('rb') as stream:
            stream.read(64)


def verify_runtime_assets(manifest: list):
    from PIL import Image
    from backend.app.utils.library_paths import resolve_media_path
    from backend.app.utils.frame_sampling import sample_media_frames, cleanup_sampled_frames
    from backend.app.utils.storage import ffmpeg_available
    for entry in manifest:
        path = resolve_media_path(entry['destination'])
        with path.open('rb') as stream:
            stream.read(64)
        if entry['field'] != 'filepath' or entry.get('media_type') in ('image', 'gif'):
            with Image.open(path) as image:
                image.verify()
        elif entry.get('media_type') == 'video' and ffmpeg_available():
            frames = sample_media_frames(entry['destination'], 'video', sample_count=1)
            try:
                if not frames:
                    raise ValueError(f'Video processing check failed: {path}')
                with Image.open(frames[0]) as image:
                    image.verify()
            finally:
                cleanup_sampled_frames(frames)


async def run_migration(job_id):
    async with storage_gate.migration():
        async with AsyncSessionLocal() as db:
            job = await db.get(StorageMigration, job_id)
            if job is None or job.state == 'complete':
                return
            manifest = [dict(x) for x in job.manifest]
            source, target = Path(job.source_root), Path(job.destination_root)
            config = await db.get(LibraryStorage, 1)
            switched = config.root == job.destination_root
            try:
                if not await run_storage_io(storage_available, target, job.destination_identity):
                    raise ValueError('Destination NAS is unavailable or changed identity')
                job.error = None
                if switched:
                    # Resuming cleanup rechecks the destination before removing
                    # more sources. Publish its active state immediately.
                    job.state = 'cleanup'
                    await publish_storage_updated(db, scanning=True, migration_status=job.state)
                    await db.commit()
                if not switched:
                    if not await run_storage_io(storage_available, source, config.root_identity):
                        raise ValueError('Source library is unavailable')
                    job.state = 'copying'
                    await publish_storage_updated(db, scanning=True, migration_status=job.state)
                    await db.commit()
                    checkpoint = time.monotonic()
                    for entry in manifest:
                        if not await run_storage_io(storage_available, source, job.source_identity) or not await run_storage_io(storage_available, target, job.destination_identity):
                            raise ValueError('Storage disconnected during copy')
                        src = contained_path(source, entry['source'])
                        dest = contained_path(target, entry['destination'])
                        await run_storage_io(copy_verified, src, dest, entry, job.id, target, job.destination_identity,
                                             configured_filesystem(source, job.source_identity))
                        was_copied = entry.get('copied', False)
                        entry['copied'] = True
                        if not was_copied and time.monotonic() - checkpoint >= 30:
                            await save_manifest(db, job, manifest)
                            checkpoint = time.monotonic()
                    job.state = 'verifying'
                    await save_manifest(db, job, manifest)
                    await run_storage_io(verify_manifest, target, manifest)
                    async with storage_gate.cutover():
                        # No mutation can have escaped the pause since manifest capture.
                        paused = await pause_version_trigger(db)
                        for entry in manifest:
                            media = await db.get(Media, uuid.UUID(entry['media_id']))
                            if media is None or getattr(media, entry['field']) != entry['source']:
                                raise ValueError('Library records changed during migration')
                            setattr(media, entry['field'], entry['destination'])
                        config.folder_configured = True
                        config.root = str(target)
                        config.root_identity = job.destination_identity
                        job.state = 'cleanup'
                        await restore_version_trigger(db, paused)
                        await publish_storage_updated(db, scanning=True, migration_status=job.state)
                        await db.commit()
                        apply_config(config)
                        switched = True
                if not await run_storage_io(storage_available, source, job.source_identity):
                    raise ValueError("Source storage unavailable; cleanup deferred")
                # Recheck every destination asset before removing any source asset.
                await run_storage_io(verify_manifest, target, manifest)
                await run_storage_io(verify_runtime_assets, manifest)
                checkpoint = time.monotonic()
                for entry in manifest:
                    if entry.get('cleaned'):
                        continue
                    if not await run_storage_io(storage_available, source, job.source_identity):
                        raise ValueError('Source disappeared during cleanup')
                    if not await run_storage_io(storage_available, target, job.destination_identity):
                        raise ValueError('Destination disappeared during cleanup')
                    src = contained_path(source, entry['source'])
                    dest = contained_path(target, entry['destination'])
                    expected = (entry['size'], entry['sha256'])
                    if await run_storage_io(file_digest, dest) != expected:
                        raise ValueError('Destination changed during cleanup')
                    await run_storage_io(cleanup_verified_source, src, dest, entry, job.id,
                                         configured_filesystem(source, job.source_identity),
                                         configured_filesystem(target, job.destination_identity))
                    entry['cleaned'] = True
                    if time.monotonic() - checkpoint >= 30:
                        await save_manifest(db, job, manifest)
                        checkpoint = time.monotonic()
                job.state = 'complete'
                await publish_storage_updated(db, scanning=False, migration_status=job.state)
                await save_manifest(db, job, manifest)
            except Exception as exc:
                await db.rollback()
                job = await db.get(StorageMigration, job_id)
                # Completed file operations are idempotent on resume. Save their
                # latest flags after rollback rather than discarding the checkpoint.
                job.manifest = [dict(entry) for entry in manifest]
                job.state = 'cleanup_pending' if switched else 'failed'
                job.error = str(exc)
                await publish_storage_updated(db, scanning=False, migration_status=job.state)
                await db.commit()
                logger.exception('Storage migration %s paused', job_id)


async def resume_migrations():
    async with AsyncSessionLocal() as db:
        jobs = (
            await db.scalars(
                select(StorageMigration).where(
                    StorageMigration.state.in_(('copying', 'verifying', 'cleanup'))
                )
            )
        ).all()
        for job in jobs:
            await enqueue_job(
                db,
                BackgroundJobType.STORAGE_MIGRATION,
                payload={"migration_id": job.id},
                dedupe_key=f"storage_migration:{job.id}",
                priority=20,
                max_attempts=1,
            )
        if jobs:
            storage_gate.pending = True
            storage_gate.paused = True
            await db.commit()


def discover_paths(root: Path):
    return walk_library(root, settings.generated_files_dir, settings.ingest_dir)


async def build_media(
    media_id, path: Path, relative: str, supported, size, digest, mtime_ns, mtime, original_filename,
):
    metadata = await run_storage_io(extract_media_metadata, str(path), supported.media_type)
    assets = await run_storage_io(
        generate_media_assets, str(path), supported.media_type, media_id
    )
    return Media(
        id=media_id,
        filename=Path(relative).name,
        original_filename=original_filename,
        filepath=relative,
        file_size=size,
        source_mtime_ns=mtime_ns,
        sha256=digest,
        mime_type=supported.canonical_mime_type,
        media_type=supported.media_type,
        width=metadata.width,
        height=metadata.height,
        duration_seconds=metadata.duration_seconds,
        frame_count=metadata.frame_count,
        captured_at=datetime.fromtimestamp(mtime, timezone.utc),
        tagging_status=TaggingStatus.PENDING,
        thumbnail_path=assets.thumbnail_path,
        poster_path=assets.poster_path,
        preview_path=assets.preview_path,
        preview_width=assets.preview_width,
        preview_height=assets.preview_height,
        dominant_color=assets.dominant_color,
        thumbnail_status=ProcessingStatus.DONE if assets.thumbnail_path else ProcessingStatus.FAILED,
        poster_status=ProcessingStatus.DONE if assets.poster_path else ProcessingStatus.NOT_APPLICABLE,
        file_status="available",
    )


async def scan_library(queue=None, *, verify_contents: bool = True):
    if scan_lock.locked() or storage_gate.paused:
        raise ValueError("A scan or migration is already running")
    async with scan_lock, storage_gate.operation():
        async with AsyncSessionLocal() as db:
            config = await db.get(LibraryStorage, 1)
            if not await run_storage_io(storage_available):
                storage_gate.available = False
                raise ValueError("NAS library is unavailable")
            records = list((await db.scalars(select(Media))).all())
            by_path = {m.filepath: m for m in records}
            derivative_paths = {
                getattr(m, f)
                for m in records
                for f in ("thumbnail_path", "poster_path", "preview_path")
            }
            discovered = await run_storage_io(
                scan_files, current_filesystem(), settings.generated_files_dir,
                {m.filepath: KnownAsset(m.file_size, m.source_mtime_ns, m.sha256, m.file_status == 'available') for m in records},
                derivative_paths, verify_contents=verify_contents,
                ingest_dir=settings.ingest_dir,
            )
            if not await run_storage_io(storage_available):
                raise ValueError("NAS disconnected during scan; changes discarded")
            seen = {x.relative for x in discovered}
            missing_by_hash = {}
            for media in records:
                if media.filepath not in seen and media.sha256:
                    missing_by_hash.setdefault(media.sha256, []).append(media)
            new_by_hash = {}
            for item in discovered:
                if item.relative not in by_path:
                    new_by_hash.setdefault(item.sha256, []).append(item)
            result = {
                "scanned_at": datetime.now(timezone.utc).isoformat(),
                "added": 0,
                "moved": 0,
                "missing": 0,
                "changed": 0,
                "duplicates": [],
                "errors": [],
            }
            queued = []
            for item in discovered:
                relative, path, size, digest, supported = item.relative, item.path, item.size, item.sha256, item.supported
                media = by_path.get(relative)
                if media:
                    if media.sha256 and media.sha256 != digest:
                        media.file_status = "changed"
                        result["changed"] += 1
                    else:
                        previous_status = media.file_status
                        media.sha256 = digest
                        media.file_size = size
                        media.source_mtime_ns = item.mtime_ns
                        media.file_status = "available"
                        if (
                            previous_status != "available"
                            and media.deleted_at is None
                            and (
                                media.tagging_status
                                in (TaggingStatus.PENDING, TaggingStatus.PROCESSING)
                            )
                        ):
                            queued.append(media.id)
                    continue
                matches = missing_by_hash.get(digest, [])
                if len(matches) == 1 and len(new_by_hash[digest]) == 1:
                    media = matches[0]
                    media.filepath = relative
                    media.source_mtime_ns = item.mtime_ns
                    media.file_status = "available"
                    result["moved"] += 1
                    continue
                media_id = uuid.uuid4()
                media = await build_media(
                    media_id, path, relative, supported, size, digest,
                    item.mtime_ns, item.mtime, path.name,
                )
                db.add(media)
                records.append(media)
                queued.append(media_id)
                result["added"] += 1
            for media in records:
                if media.filepath not in seen:
                    media.file_status = "missing"
                    result["missing"] += 1
            if not await run_storage_io(storage_available):
                raise ValueError("NAS disconnected during scan; changes discarded")
            config.last_scan = result
            await db.flush()
            for media_id in queued:
                await enqueue_job(
                    db,
                    BackgroundJobType.TAG_MEDIA,
                    entity_id=media_id,
                    dedupe_key=f"tag_media:{media_id}",
                    priority=10,
                )
            await publish_storage_updated(
                db,
                scanning=False,
                available=True,
                migration_status=await _latest_migration_status(db),
            )
            await db.commit()
            if queue is not None:
                for media_id in queued:
                    await queue.put(media_id)
            return result


async def accept_changed_file(db, media_id, queue=None):
    if (
        storage_gate.paused
        or scan_lock.locked()
        or await has_active_storage_jobs(db)
    ):
        raise ValueError("Wait for the current storage operation to finish")
    async with scan_lock, storage_gate.operation():
        media = await db.get(Media, media_id)
        if media is None or media.file_status != "changed" or media.deleted_at:
            raise ValueError("Select an active record with changed content")
        path = contained_path(root_path(), media.filepath)
        header = await run_storage_io(current_filesystem().read_header, media.filepath)
        supported = await run_storage_io(resolve_supported_media_type, header, source_name=path.name)
        if supported is None:
            raise ValueError("Changed file has an unsupported media type")
        size, digest = await run_storage_io(file_digest, path)
        duplicate = await db.scalar(
            select(Media).where(Media.sha256 == digest, Media.id != media.id)
        )
        if duplicate:
            raise ValueError(
                "Changed content duplicates another library record"
            )
        metadata = await run_storage_io(
            extract_media_metadata, str(path), supported.media_type
        )
        assets = await run_storage_io(
            generate_media_assets, str(path), supported.media_type, media.id
        )
        media.sha256, media.file_size = (digest, size)
        media.source_mtime_ns = None
        media.mime_type, media.media_type = (
            supported.canonical_mime_type,
            supported.media_type,
        )
        media.width, media.height = (metadata.width, metadata.height)
        media.duration_seconds, media.frame_count = (
            metadata.duration_seconds,
            metadata.frame_count,
        )
        media.thumbnail_path = assets.thumbnail_path
        media.poster_path = assets.poster_path
        media.preview_path = assets.preview_path
        media.preview_width = assets.preview_width
        media.preview_height = assets.preview_height
        media.dominant_color = assets.dominant_color
        media.thumbnail_status = (
            ProcessingStatus.DONE if assets.thumbnail_path else ProcessingStatus.FAILED
        )
        media.poster_status = (
            ProcessingStatus.DONE if assets.poster_path else ProcessingStatus.NOT_APPLICABLE
        )
        media.file_status, media.tagging_status = ("available", TaggingStatus.PENDING)
        media.ocr_text = None
        embedding = await db.scalar(
            select(MediaEmbedding).where(MediaEmbedding.media_id == media.id)
        )
        if embedding:
            await db.delete(embedding)
        media.version += 1
        await enqueue_job(
            db,
            BackgroundJobType.TAG_MEDIA,
            entity_id=media.id,
            dedupe_key=f"tag_media:{media.id}",
            priority=10,
        )
        await publish_event(
            db,
            EVENT_MEDIA_UPDATED,
            {
                "media_id": str(media.id),
                "tagging_status": TaggingStatus.PENDING.value,
                "version": media.version,
            },
        )
        await db.commit()
        if queue is not None:
            await queue.put(media.id)


def reject_ingest_file(filesystem, ingest_dir: str, path: Path) -> str:
    folder = filesystem.path(Path(ingest_dir) / REJECTED_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / f"{path.stem}-{uuid.uuid4().hex[:8]}{path.suffix}"
    publish_without_overwrite(path, target)
    return str(filesystem.relative(target))


def move_into_library(filesystem, item: IngestCandidate, relative: str):
    snapshot = filesystem.snapshot()
    info = item.path.stat()
    if (info.st_size, info.st_mtime_ns) != (item.size, item.mtime_ns):
        raise OSError(f"File changed during ingest: {item.path}")
    target = filesystem.path(relative)
    target.parent.mkdir(parents=True, exist_ok=True)
    publish_without_overwrite(item.path, target)
    filesystem.verify(snapshot)
    with target.open("rb") as stream:
        stream.read(1)


async def ingest_library(queue=None):
    if scan_lock.locked() or storage_gate.paused:
        raise ValueError("A scan or migration is already running")
    async with scan_lock, storage_gate.operation():
        async with AsyncSessionLocal() as db:
            config = await db.get(LibraryStorage, 1)
            if not await run_storage_io(storage_available):
                storage_gate.available = False
                raise ValueError("NAS library is unavailable")
            filesystem = current_filesystem()
            ingest_dir = config.ingest_dir
            candidates = await run_storage_io(
                ingest_candidates, filesystem, ingest_dir, REJECTED_DIR,
                settle_seconds=INGEST_SETTLE_SECONDS,
            )
            result = {
                "ingested_at": datetime.now(timezone.utc).isoformat(),
                "added": 0,
                "duplicates": [],
                "rejected": [],
                "errors": [],
            }
            if not candidates:
                await publish_storage_updated(
                    db,
                    scanning=False,
                    available=True,
                    migration_status=await _latest_migration_status(db),
                )
                await db.commit()
                return result
            imported_hashes = set()
            queued = []
            for item in candidates:
                name = str(filesystem.relative(item.path))
                try:
                    if item.supported is None:
                        await run_storage_io(reject_ingest_file, filesystem, ingest_dir, item.path)
                        result["rejected"].append(name)
                        continue
                    duplicate = item.sha256 in imported_hashes or await db.scalar(
                        select(Media.id).where(Media.sha256 == item.sha256).limit(1)
                    )
                    if duplicate:
                        await run_storage_io(reject_ingest_file, filesystem, ingest_dir, item.path)
                        result["duplicates"].append(name)
                        continue
                    media_id = uuid.uuid4()
                    relative = f"uploads/{media_id.hex[:2]}/{media_id.hex}{item.supported.extension}"
                    media = await build_media(
                        media_id, item.path, relative, item.supported, item.size, item.sha256,
                        item.mtime_ns, item.mtime, item.path.name,
                    )
                    await run_storage_io(move_into_library, filesystem, item, relative)
                    db.add(media)
                    await db.commit()
                    imported_hashes.add(item.sha256)
                    queued.append(media_id)
                    result["added"] += 1
                except StorageUnavailable:
                    await db.rollback()
                    raise
                except Exception as exc:
                    await db.rollback()
                    logger.exception("Ingest failed for %s", name)
                    result["errors"].append(f"{name}: {exc}")
            config = await db.get(LibraryStorage, 1)
            config.last_ingest = result
            for media_id in queued:
                await enqueue_job(
                    db,
                    BackgroundJobType.TAG_MEDIA,
                    entity_id=media_id,
                    dedupe_key=f"tag_media:{media_id}",
                    priority=10,
                )
            await publish_storage_updated(
                db,
                scanning=False,
                available=True,
                migration_status=await _latest_migration_status(db),
            )
            await db.commit()
            if queue is not None:
                for media_id in queued:
                    await queue.put(media_id)
            return result


async def library_worker(queue=None):
    last_ingest: float | None = None
    while True:
        try:
            previous_available = storage_gate.available
            current_available = await run_storage_io(storage_available)
            storage_gate.available = current_available
            async with AsyncSessionLocal() as db:
                config = await db.get(LibraryStorage, 1)
                interval = config.ingest_interval_seconds
                if current_available != previous_available:
                    await publish_storage_updated(
                        db,
                        scanning=scan_lock.locked()
                        or await has_active_storage_jobs(db),
                        available=current_available,
                        migration_status=await _latest_migration_status(db),
                    )
                    await db.commit()
            now = asyncio.get_running_loop().time()
            if (
                storage_gate.available
                and not settings.demo_mode
                and interval
                and (last_ingest is None or now - last_ingest >= interval)
                and not storage_gate.paused
                and not scan_lock.locked()
            ):
                async with AsyncSessionLocal() as db:
                    if not storage_gate.paused and not await has_active_storage_jobs(
                        db
                    ):
                        last_ingest = now
                        enqueued = await enqueue_job(
                            db,
                            BackgroundJobType.INGEST_LIBRARY,
                            dedupe_key="ingest_library",
                            priority=15,
                            max_attempts=1,
                        )
                        if enqueued is not None:
                            await publish_storage_updated(
                                db,
                                scanning=True,
                                available=current_available,
                                migration_status=await _latest_migration_status(db),
                            )
                        await db.commit()
        except Exception:
            logger.exception("Library ingest failed; metadata retained")
        await asyncio.sleep(10)
