import asyncio
import uuid
from pathlib import Path
from datetime import datetime, timezone
import pytest
from PIL import Image
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker
from backend.app.config import settings
from backend.app.models.library_storage import LibraryStorage, StorageMigration
from backend.app.models.media import Media, MediaType, TaggingStatus, ProcessingStatus
from backend.app.services import library_storage as service
from backend.app.services.storage_gate import StorageGate

@pytest.fixture
def library(tmp_path, monkeypatch, db_engine):
    source = tmp_path / 'old'; source.mkdir()
    target = tmp_path / 'nas'; target.mkdir()
    monkeypatch.setattr(settings, 'storage_dir', source)
    monkeypatch.setattr(settings, 'library_paths_relative', False)
    monkeypatch.setattr(settings, 'library_root_identity', None)
    monkeypatch.setattr(settings, 'generated_files_dir', '.zukan')
    monkeypatch.setattr(service, 'AsyncSessionLocal', async_sessionmaker(db_engine, expire_on_commit=False))
    monkeypatch.setattr(service, 'storage_gate', StorageGate())
    return source, target

@pytest.mark.asyncio
async def test_disconnect_does_not_mark_library_missing(library, db_session, make_user):
    source, _ = library
    user = await make_user()
    await service.initialize_library()
    await service.update_storage_settings(db_session, {'discovery_owner_id': str(user.id)})
    marker = source / service.MARKER; marker.unlink()
    with pytest.raises((ValueError, OSError)):
        await service.scan_library(asyncio.Queue())
    config = await db_session.get(LibraryStorage, 1)
    assert config.last_scan is None

@pytest.mark.asyncio
async def test_failed_copy_resumes_without_cutover_or_losing_metadata(library, db_session, make_user, monkeypatch):
    source, target = library
    user = await make_user()
    await service.initialize_library()
    await service.update_storage_settings(db_session, {'discovery_owner_id': str(user.id)})
    for name, color in [('a.png', 'red'), ('b.png', 'blue')]:
        Image.new('RGB', (20, 30), color).save(source / name)
    await service.scan_library(asyncio.Queue())
    original_copy = service.copy_verified
    calls = 0
    def interrupted_copy(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('Simulated NAS interruption')
        return original_copy(*args)
    monkeypatch.setattr(service, 'copy_verified', interrupted_copy)
    result = await service.start_migration(db_session, str(target))
    await service.run_migration(result['id'])
    job = await db_session.get(StorageMigration, result['id'], populate_existing=True)
    assert job.state == 'failed' and settings.storage_dir == source
    assert (source / 'a.png').exists() and (source / 'b.png').exists()
    assert any(entry['copied'] for entry in job.manifest)
    monkeypatch.setattr(service, 'copy_verified', original_copy)
    await service.run_migration(job.id)
    await db_session.refresh(job)
    assert job.state == 'complete' and settings.storage_dir == target
    assert len(list((await db_session.scalars(select(Media))).all())) == 2

@pytest.mark.asyncio
async def test_cleanup_retains_source_changed_after_switch(library, db_session, make_user, monkeypatch):
    source, target = library
    user = await make_user()
    await service.initialize_library()
    await service.update_storage_settings(db_session, {'discovery_owner_id': str(user.id)})
    path = source / 'a.png'; Image.new('RGB', (20, 30), 'red').save(path)
    original_bytes = path.read_bytes()
    await service.scan_library(asyncio.Queue())
    check = service.verify_runtime_assets
    def alter_source(manifest):
        check(manifest)
        path.write_bytes(b'new externally edited content')
    monkeypatch.setattr(service, 'verify_runtime_assets', alter_source)
    result = await service.start_migration(db_session, str(target))
    await service.run_migration(result['id'])
    job = await db_session.get(StorageMigration, result['id'], populate_existing=True)
    assert job.state == 'cleanup_pending' and settings.storage_dir == target
    assert path.read_bytes() == b'new externally edited content'
    assert (target / 'a.png').read_bytes() == original_bytes
    monkeypatch.setattr(service, 'verify_runtime_assets', check)
    path.write_bytes(original_bytes)
    await service.run_migration(job.id); await db_session.refresh(job)
    assert job.state == 'complete' and not path.exists()

@pytest.mark.asyncio
async def test_distinct_duplicate_files_are_imported_and_original_trash_state_survives(library, db_session, make_user):
    source, _ = library
    user = await make_user()
    await service.initialize_library()
    await service.update_storage_settings(db_session, {'discovery_owner_id': str(user.id)})
    path = source / 'a.png'
    Image.new('RGB', (20, 30), 'red').save(path)
    queue = asyncio.Queue()
    await service.scan_library(queue)
    media = await db_session.scalar(select(Media))
    media.deleted_at = datetime.now(timezone.utc)
    await db_session.commit()
    await service.scan_library(queue)
    await db_session.refresh(media)
    assert media.deleted_at and queue.qsize() == 1
    content = path.read_bytes()
    path.unlink()
    (source / 'copy1.png').write_bytes(content)
    (source / 'copy2.png').write_bytes(content)
    result = await service.scan_library(queue)
    await db_session.refresh(media)
    assert result['duplicates'] == [] and result['added'] == 2 and result['moved'] == 0
    assert media.file_status == 'missing' and media.deleted_at

@pytest.mark.asyncio
async def test_file_routes_and_processing_after_migration(library, db_session, make_user, monkeypatch):
    import io
    import httpx
    from fastapi import FastAPI
    from backend.app.database import get_db
    from backend.app.routers import media as media_router
    from backend.app.routers.deps import current_user, get_current_user_for_media_asset
    from backend.app.utils.frame_sampling import sample_media_frames
    from backend.app.utils.storage import zip_media
    source, target = library
    user = await make_user()
    await service.initialize_library()
    await service.update_storage_settings(db_session, {'discovery_owner_id': str(user.id)})
    Image.new('RGB', (20, 30), 'red').save(source / 'a.png')
    await service.scan_library(asyncio.Queue())
    record = await db_session.scalar(select(Media))
    migration = await service.start_migration(db_session, str(target))
    await service.run_migration(migration['id'])
    await db_session.refresh(record)
    app = FastAPI(); app.include_router(media_router.router, prefix='/api/v1')
    async def db_override():
        yield db_session
    app.dependency_overrides[get_db] = db_override
    app.dependency_overrides[current_user] = lambda: user
    app.dependency_overrides[get_current_user_for_media_asset] = lambda: user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get(f'/api/v1/media/{record.id}/file')
        assert response.status_code == 200 and response.content == (target / record.filepath).read_bytes()
        thumbnail = await client.get(f'/api/v1/media/{record.id}/thumbnail')
        assert thumbnail.status_code == 200
        with Image.open(io.BytesIO(thumbnail.content)) as image:
            assert image.format == 'WEBP'
    assert sample_media_frames(record.filepath, MediaType.IMAGE) == [target / record.filepath]
    import zipfile
    with zipfile.ZipFile(zip_media([record])) as archive:
        assert archive.read(record.filename) == response.content

@pytest.mark.asyncio
async def test_gif_and_video_migration_with_posters(library, db_session, make_user):
    import subprocess
    import shutil
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('ffmpeg and ffprobe are required for video migration checks')
    source, target = library
    user = await make_user()
    await service.initialize_library()
    await service.update_storage_settings(db_session, {'discovery_owner_id': str(user.id)})
    Image.new('RGB', (32, 32), 'red').save(source / 'animation.gif', save_all=True,
        append_images=[Image.new('RGB', (32, 32), 'blue')], duration=100, loop=0)
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'color=c=red:s=32x32:d=0.3', '-c:v', 'mpeg4', str(source / 'clip.mp4')], check=True, capture_output=True, timeout=30)
    result = await service.scan_library(asyncio.Queue())
    assert result['added'] == 2
    records = list((await db_session.scalars(select(Media))).all())
    assert {r.media_type for r in records} == {MediaType.GIF, MediaType.VIDEO}
    assert all(r.poster_path and r.thumbnail_path and r.preview_path and r.dominant_color for r in records)
    migration = await service.start_migration(db_session, str(target))
    await service.run_migration(migration['id'])
    job = await db_session.scalar(select(StorageMigration))
    assert job.state == 'complete', job.error
    for record in records:
        await db_session.refresh(record)
        assert (target / record.filepath).exists() and (target / record.poster_path).exists() and (target / record.preview_path).exists()
        assert not (source / record.filepath).exists()

@pytest.mark.asyncio
async def test_storage_schema_upgrade_from_previous_revision(db_engine, db_session, make_user, make_media):
    from importlib import import_module
    from unittest.mock import patch
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    user = await make_user()
    media = await make_media()
    mid = media.id
    migration = import_module('backend.migrations.versions.0020_nas_library')
    await db_session.commit()
    async with db_engine.begin() as connection:
        await connection.execute(text('DROP TABLE storage_migrations'))
        await connection.execute(text('DROP TABLE library_storage'))
        await connection.execute(text('ALTER TABLE media DROP COLUMN file_status'))

        def upgrade(sync_connection):
            with patch.object(migration, 'op', Operations(MigrationContext.configure(sync_connection))):
                migration.upgrade()
                migration.upgrade()
            setup_migration = import_module('backend.migrations.versions.0021_storage_setup_prompt')
            with patch.object(setup_migration, 'op', Operations(MigrationContext.configure(sync_connection))):
                setup_migration.upgrade()
        await connection.run_sync(upgrade)
    await db_session.refresh(media)
    assert media.id == mid and media.file_status == 'available'

@pytest.mark.asyncio
async def test_folder_confirmation_is_explicit_persistent_and_rejects_stale_roots(library, db_session):
    source, _ = library
    await service.initialize_library()
    config = await db_session.get(LibraryStorage, 1)
    assert not config.folder_configured
    with pytest.raises(ValueError, match='changed'):
        await service.confirm_storage_folder(db_session, '/wrong-folder')
    assert not config.folder_configured
    await service.confirm_storage_folder(db_session, str(source))
    await service.initialize_library()
    await db_session.refresh(config)
    assert config.folder_configured

@pytest.mark.asyncio
async def test_setup_prompt_upgrade_respects_existing_migrations(library, db_session, db_engine):
    from importlib import import_module
    from unittest.mock import patch
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    source, _ = library
    await service.initialize_library()
    config = await db_session.get(LibraryStorage, 1)
    db_session.add(StorageMigration(id=str(uuid.uuid4()), source_root='/old-library',
        source_identity=str(uuid.uuid4()), destination_root=str(source), destination_identity=config.root_identity,
        state='complete', manifest=[]))
    await db_session.commit()
    migration = import_module('backend.migrations.versions.0021_storage_setup_prompt')
    async with db_engine.begin() as connection:
        def upgrade(sync_connection):
            with patch.object(migration, 'op', Operations(MigrationContext.configure(sync_connection))):
                migration.upgrade()
        await connection.run_sync(upgrade)
    await db_session.refresh(config)
    assert config.folder_configured

@pytest.mark.asyncio
async def test_maintenance_refuses_disconnected_library_and_changed_root(library, db_session, make_user):
    from backend.app.services import storage_maintenance as maintenance
    await service.initialize_library()
    with pytest.raises(ValueError, match='Library changed'):
        await maintenance.cleanup(db_session, [], '/other', settings.library_root_identity)
    (library[0] / service.MARKER).unlink()
    with pytest.raises(ValueError, match='unavailable'):
        await maintenance.inspect(db_session)
    with pytest.raises(ValueError, match='unavailable'):
        await maintenance.cleanup(db_session, [], str(library[0]), settings.library_root_identity)

@pytest.mark.asyncio
async def test_maintenance_aborts_on_io_errors_and_unsafe_paths(library, db_session, make_user, monkeypatch):
    from backend.app.services import storage_maintenance as maintenance
    await service.initialize_library()
    user = await make_user()
    media = Media(filepath='missing.jpg', filename='missing.jpg', media_type=MediaType.IMAGE, captured_at=datetime.now(timezone.utc))
    db_session.add(media)
    await db_session.commit()

    def io_failure(_):
        raise PermissionError('NAS access denied')
    with monkeypatch.context() as patch:
        patch.setattr(maintenance, 'missing_fields', io_failure)
        with pytest.raises(PermissionError):
            await maintenance.cleanup(db_session, [media.id], str(library[0]), settings.library_root_identity)
    await db_session.refresh(media)
    assert media.filepath == 'missing.jpg'
    media.filepath = '../outside.jpg'
    await db_session.commit()
    with pytest.raises(ValueError, match='traversal'):
        await maintenance.cleanup(db_session, [media.id], str(library[0]), settings.library_root_identity)
    await db_session.refresh(media)
    assert media.id


@pytest.mark.asyncio
async def test_scheduled_nas_scan_persists_and_reuses_verified_fingerprint(library, db_session, monkeypatch):
    source, _ = library
    await service.initialize_library()
    Image.new('RGB', (20, 30), 'red').save(source / 'original.png')
    await service.scan_library(asyncio.Queue())
    record = await db_session.scalar(select(Media))
    assert record.source_mtime_ns == (source / 'original.png').stat().st_mtime_ns
    assert record.sha256
    def forbidden(*args, **kwargs):
        raise AssertionError('Unchanged scheduled scan reread the NAS original')
    monkeypatch.setattr('backend.app.storage.scanner.file_digest', forbidden)
    result = await service.scan_library(asyncio.Queue(), verify_contents=False)
    assert result['added'] == 0
    assert result['changed'] == 0
    assert result['missing'] == 0


@pytest.mark.asyncio
async def test_disconnect_during_discovery_commits_no_catalog_changes(library, db_session, monkeypatch):
    source, _ = library
    await service.initialize_library()
    Image.new('RGB', (20, 30), 'red').save(source / 'original.png')
    from backend.app.storage import scanner
    real_detection = scanner.resolve_supported_media_type
    def disconnect(*args, **kwargs):
        result = real_detection(*args, **kwargs)
        (source / service.MARKER).unlink()
        return result
    monkeypatch.setattr(scanner, 'resolve_supported_media_type', disconnect)
    with pytest.raises(OSError):
        await service.scan_library(asyncio.Queue())
    assert (await db_session.scalars(select(Media))).all() == []
    config = await db_session.get(LibraryStorage, 1, populate_existing=True)
    assert config.last_scan is None


@pytest.mark.asyncio
async def test_ingest_moves_new_files_into_library_and_rejects_duplicates(library, db_session, monkeypatch):
    source, _ = library
    monkeypatch.setattr(service, 'INGEST_SETTLE_SECONDS', 0)
    await service.initialize_library()
    inbox = source / 'ingest' / 'batch'
    inbox.mkdir(parents=True)
    Image.new('RGB', (20, 30), 'red').save(inbox / 'a.png')
    (inbox / 'copy.png').write_bytes((inbox / 'a.png').read_bytes())
    (inbox / 'notes.txt').write_text('not media')
    queue = asyncio.Queue()
    result = await service.ingest_library(queue)
    assert result['added'] == 1 and queue.qsize() == 1
    assert len(result['duplicates']) == 1 and result['rejected'] == ['ingest/batch/notes.txt']
    record = await db_session.scalar(select(Media))
    assert record.filepath.startswith('uploads/') and (source / record.filepath).is_file()
    assert record.original_filename in ('a.png', 'copy.png')
    assert not list(inbox.iterdir())
    assert sorted(p.name for p in (source / 'ingest' / 'rejected').iterdir()) == sorted(
        ['notes.txt', 'copy.png' if record.original_filename == 'a.png' else 'a.png']
    )
    again = await service.ingest_library(queue)
    assert again['added'] == 0 and again['rejected'] == [] and again['duplicates'] == []
    scan = await service.scan_library(asyncio.Queue())
    assert scan['added'] == 0 and scan['missing'] == 0


@pytest.mark.asyncio
async def test_ingest_waits_for_files_to_settle(library, db_session, monkeypatch):
    source, _ = library
    monkeypatch.setattr(service, 'INGEST_SETTLE_SECONDS', 3600)
    await service.initialize_library()
    (source / 'ingest').mkdir()
    Image.new('RGB', (20, 30), 'red').save(source / 'ingest' / 'a.png')
    result = await service.ingest_library(asyncio.Queue())
    assert result['added'] == 0 and (source / 'ingest' / 'a.png').exists()


@pytest.mark.asyncio
async def test_ingest_folder_cannot_overlap_cataloged_files(library, db_session):
    source, _ = library
    await service.initialize_library()
    (source / 'photos').mkdir()
    Image.new('RGB', (20, 30), 'red').save(source / 'photos' / 'a.png')
    await service.scan_library(asyncio.Queue())
    with pytest.raises(ValueError):
        await service.update_storage_settings(db_session, {'ingest_dir': 'photos'})
    with pytest.raises(ValueError):
        await service.update_storage_settings(db_session, {'ingest_dir': 'uploads/in'})
    status = await service.update_storage_settings(db_session, {'ingest_dir': 'inbox'})
    assert status['ingest_dir'] == 'inbox'


@pytest.mark.asyncio
async def test_maintenance_cleanup_rejects_active_storage_background_job(library, db_session):
    from backend.app.models.background_jobs import BackgroundJobType
    from backend.app.services import storage_maintenance as maintenance
    from backend.app.services.background_jobs import enqueue_job

    await service.initialize_library()
    await enqueue_job(
        db_session,
        BackgroundJobType.SCAN_LIBRARY,
        dedupe_key='scan_library',
        priority=15,
        max_attempts=1,
    )
    await db_session.commit()

    with pytest.raises(ValueError, match='Finish storage scanning or migration before maintenance'):
        await maintenance.cleanup(
            db_session, [], str(library[0]), settings.library_root_identity
        )


@pytest.mark.asyncio
async def test_start_migration_restores_storage_gate_on_enqueue_error(library, db_session, monkeypatch):
    _, target = library
    await service.initialize_library()

    async def boom(*_args, **_kwargs):
        raise RuntimeError('enqueue failed')

    monkeypatch.setattr(service, 'enqueue_job', boom)
    with pytest.raises(RuntimeError, match='enqueue failed'):
        await service.start_migration(db_session, str(target))

    assert service.storage_gate.paused is False
    assert service.storage_gate.pending is False
