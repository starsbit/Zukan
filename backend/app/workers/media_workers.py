from __future__ import annotations

import asyncio
import logging
import os
import socket
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import asyncpg
from PIL import Image as PILImage, ImageOps
from sqlalchemy import or_, select
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.database import AsyncSessionLocal
from backend.app.ml.embedding import embedding_backend
from backend.app.ml.ocr import ocr_backend
from backend.app.ml.tagger import create_tagger, tagger
from backend.app.models.auth import User
from backend.app.models.background_jobs import (
    BackgroundJob,
    BackgroundJobStatus,
    BackgroundJobType,
)
from backend.app.models.media import Media, MediaType, ProcessingStatus, TaggingStatus
from backend.app.models.processing import (
    BatchStatus,
    BatchType,
    ImportBatch,
    ImportBatchItem,
    ItemStatus,
    ProcessingStep,
)
from backend.app.repositories.background_jobs import BackgroundJobRepository
from backend.app.services import library_storage
from backend.app.services.admin import AdminService
from backend.app.services.background_jobs import JOBS_CHANNEL, enqueue_job
from backend.app.services.events import (
    EVENT_BATCH_UPDATED,
    EVENT_MEDIA_UPDATED,
    EVENT_TAGGER_UPDATED,
    asyncpg_dsn,
    publish_event,
)
from backend.app.services.library_classification import MediaLibraryEnrichmentService
from backend.app.services.media.lifecycle import MediaLifecycleService
from backend.app.services.media.processing import MediaProcessingService
from backend.app.services.media.query import MediaQueryService
from backend.app.services.media.upload import MediaUploadService
from backend.app.services.processing import ProcessingService
from backend.app.services.storage_gate import storage_gate
from backend.app.services.tagger_settings import (
    apply_saved_runtime_config,
    get_app_settings_row,
    load_saved_tagger_backend,
    tagger_event_payload,
    update_tagger_runtime_status,
)
from backend.app.services.tags import TagService
from backend.app.storage.filesystem import StorageUnavailable, current_filesystem
from backend.app.storage.io import run_storage_io, run_storage_read_io
from backend.app.utils.library_paths import resolve_media_path, stored_path
from backend.app.utils.memory import release_freed_memory
from backend.app.utils.rate_limit import rate_limit_store
from backend.app.utils.storage import poster_path
from backend.app.utils.thumbnails import (
    _extract_video_poster,
    extract_dominant_color,
    generate_preview_and_color,
)

logger = logging.getLogger("backend.app")
tag_queue: asyncio.Queue = asyncio.Queue()
embedding_backfill_queue: asyncio.Queue = asyncio.Queue()
post_tag_queue: asyncio.Queue = asyncio.Queue()

CONTROL_JOB_TYPES = (
    BackgroundJobType.RELOAD_TAGGER,
    BackgroundJobType.SCAN_LIBRARY,
    BackgroundJobType.INGEST_LIBRARY,
    BackgroundJobType.STORAGE_MIGRATION,
)


def _main_dep(name: str, default: Any) -> Any:
    """Resolve symbol through backend.app.main when loaded so test monkeypatches apply."""
    main_mod = sys.modules.get("backend.app.main")
    if main_mod is not None and hasattr(main_mod, name):
        return getattr(main_mod, name)
    return default


class _MlStartupState:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._ready = asyncio.Event()
        self._error: Exception | None = None

    def mark_ready(self) -> None:
        self._error = None
        self._ready.set()

    def mark_failed(self, exc: Exception) -> None:
        self._error = exc
        self._ready.set()

    async def wait_until_ready(self) -> None:
        await self._ready.wait()
        if self._error is not None:
            raise RuntimeError("ML services failed to initialize") from self._error

    async def wait_until_settled(self) -> None:
        await self._ready.wait()


ml_startup_state = _MlStartupState()
_tagger_lifecycle_lock = asyncio.Lock()


class JobWakeupListener:
    """PostgreSQL LISTEN zukan_jobs dispatcher for immediate worker wakeups."""

    def __init__(self) -> None:
        self._pool_events: dict[str, tuple[tuple[str, ...], asyncio.Event]] = {}
        self._stop_event: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def register_pool(self, pool_name: str, job_types: Sequence[str]) -> asyncio.Event:
        event = asyncio.Event()
        self._pool_events[pool_name] = (tuple(job_types), event)
        return event

    def wake(self, job_type: str | None = None) -> None:
        for _types, event in self._pool_events.values():
            if not job_type or job_type == "*" or job_type in _types:
                event.set()

    async def wait_for_pool(self, pool_name: str, timeout: float = 5.0) -> None:
        entry = self._pool_events.get(pool_name)
        if entry is None:
            await asyncio.sleep(timeout)
            return
        _, event = entry
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    def _on_notify(self, _conn, _pid: int, _channel: str, payload: str) -> None:
        if self._loop is None:
            return
        self._loop.call_soon_threadsafe(self._handle_payload, payload)

    def _handle_payload(self, payload: str) -> None:
        if payload == "reload_app_config":
            asyncio.create_task(self._reload_app_config())
            return
        if payload == "reload_storage_config":
            asyncio.create_task(self._reload_storage_config())
            return
        self.wake(payload or None)

    async def _reload_app_config(self) -> None:
        try:
            await apply_saved_runtime_config()
            await rate_limit_store.reset()
        except Exception:
            logger.exception("Worker failed to reload app runtime config")

    async def _reload_storage_config(self) -> None:
        try:
            await library_storage.reload_storage_config()
        except Exception:
            logger.exception("Worker failed to reload storage config")

    async def _listen_loop(self) -> None:
        assert self._stop_event is not None
        backoff = 1.0
        while not self._stop_event.is_set():
            conn: asyncpg.Connection | None = None
            try:
                parsed = make_url(settings.database_url)
                if parsed.get_backend_name() != "postgresql":
                    return
                conn = await asyncpg.connect(asyncpg_dsn(settings.database_url))
                await conn.add_listener(JOBS_CHANNEL, self._on_notify)
                logger.info("Worker listening on PostgreSQL channel=%s", JOBS_CHANNEL)
                backoff = 1.0
                self.wake(None)
                while not self._stop_event.is_set() and not conn.is_closed():
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=30.0)
                    except asyncio.TimeoutError:
                        await conn.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "JobWakeupListener disconnected (%s); reconnecting in %.1fs",
                    exc,
                    backoff,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30.0, backoff * 2)
            finally:
                if conn is not None and not conn.is_closed():
                    try:
                        await conn.remove_listener(JOBS_CHANNEL, self._on_notify)
                    except Exception:
                        pass
                    try:
                        await conn.close()
                    except Exception:
                        pass

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._listen_loop())

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        self._stop_event = None
        self._loop = None
        self._pool_events.clear()


@dataclass
class WorkerRuntime:
    listener: JobWakeupListener
    stop_event: asyncio.Event = field(default_factory=asyncio.Event)
    tasks: list[asyncio.Task] = field(default_factory=list)


async def _persist_tagger_status(
    *,
    active_backend: str | None = None,
    status_value: str | None = None,
    target_backend: str | None = None,
    error: str | None = None,
    execution_provider: str | None = None,
    persist_selected: bool = False,
) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    try:
        async with session_local() as db:
            row = await update_tagger_runtime_status(
                db,
                active_backend=active_backend,
                status=status_value,
                target_backend=target_backend,
                error=error,
                execution_provider=execution_provider,
                persist_selected=persist_selected,
            )
            await publish_event(db, EVENT_TAGGER_UPDATED, tagger_event_payload(row))
            await db.commit()
    except Exception:
        logger.debug("Skipped persisting tagger status update", exc_info=True)


async def _execute_tag_media(media_id: uuid.UUID, job: BackgroundJob | None = None) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    mark_failed = _main_dep("_mark_tagging_job_failed", _mark_tagging_job_failed)
    processing_cls = _main_dep("MediaProcessingService", MediaProcessingService)
    upload_cls = _main_dep("MediaUploadService", MediaUploadService)
    async with storage_gate.operation(wait_for_storage=True):
        try:
            async with session_local() as db:
                result = await db.execute(select(Media).where(Media.id == media_id))
                media_item = result.scalar_one_or_none()
                if (
                    media_item is not None
                    and (getattr(media_item, "file_status", None) or "available")
                    != "available"
                ):
                    return
                if media_item is None:
                    logger.warning(
                        "Tagging worker skipped missing media media_id=%s", media_id
                    )
                    return
                logger.info(
                    "Tagging worker picked media_id=%s status=%s",
                    media_id,
                    getattr(
                        media_item.tagging_status, "value", media_item.tagging_status
                    ),
                )
                await startup_state.wait_until_ready()
                query = MediaQueryService(db)
                upload_service = upload_cls(db, processing_cls(db, query), query)
                if media_item.tagging_status in ("pending", "processing"):
                    logger.info(
                        "Tagging worker running tag prediction media_id=%s", media_id
                    )
                    await TagService(db, tagger).tag_media(media_id)
                else:
                    logger.info(
                        "Tagging worker skipped tag prediction media_id=%s status=%s",
                        media_id,
                        getattr(
                            media_item.tagging_status,
                            "value",
                            media_item.tagging_status,
                        ),
                    )
                await upload_service.mark_upload_batch_item_done(media_id)
                try:
                    await ProcessingService(
                        db
                    ).precompute_review_suggestions_for_media(media_id)
                except Exception:
                    await db.rollback()
                    logger.exception(
                        "Failed to precompute missing-name review suggestions media_id=%s",
                        media_id,
                    )
                if settings.post_tag_worker_count > 0:
                    await enqueue_job(
                        db,
                        BackgroundJobType.POST_TAG_MEDIA,
                        entity_id=media_id,
                        dedupe_key=f"post_tag_media:{media_id}",
                        priority=5,
                    )
                    await db.commit()
                logger.info("Tagging worker completed media_id=%s", media_id)
        except Exception as exc:
            if (
                isinstance(exc, StorageUnavailable)
                or (
                    settings.library_paths_relative
                    and not await run_storage_read_io(current_filesystem().available)
                )
            ):
                logger.warning(
                    "Tagging deferred until library reconnects media_id=%s", media_id
                )
                raise StorageUnavailable("Library storage disconnected") from exc
            if job is None or job.attempts >= job.max_attempts:
                await mark_failed(media_id, exc)
            else:
                await _reset_media_to_pending_for_retry(media_id)
            logger.exception("Tagging failed for media_id=%s", media_id)
            raise


async def _reset_media_to_pending_for_retry(media_id: uuid.UUID) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    try:
        async with session_local() as db:
            media = await db.get(Media, media_id)
            if media is not None and media.tagging_status == "processing":
                media.tagging_status = "pending"
                await db.commit()
    except Exception:
        logger.exception("Failed resetting media tagging_status media_id=%s", media_id)


async def _mark_tagging_job_failed(media_id: uuid.UUID, exc: Exception) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    processing_cls = _main_dep("MediaProcessingService", MediaProcessingService)
    upload_cls = _main_dep("MediaUploadService", MediaUploadService)
    try:
        async with session_local() as err_db:
            query = MediaQueryService(err_db)
            processing = processing_cls(err_db, query)
            upload_service = upload_cls(err_db, processing, query)
            await processing.mark_tagging_failure(media_id, exc)
            await upload_service.mark_upload_batch_item_failed(media_id, str(exc))
    except Exception:
        logger.exception("Failed to record tagging failure media_id=%s", media_id)


async def _execute_post_tag_media(media_id: uuid.UUID) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    processing_cls = _main_dep("MediaProcessingService", MediaProcessingService)
    enrichment_cls = _main_dep(
        "MediaLibraryEnrichmentService", MediaLibraryEnrichmentService
    )
    async with storage_gate.operation(wait_for_storage=True):
        try:
            await startup_state.wait_until_ready()
            async with session_local() as db:
                media_item = await db.get(Media, media_id)
                if (
                    media_item is not None
                    and (getattr(media_item, "file_status", None) or "available")
                    != "available"
                ):
                    return
                query = MediaQueryService(db)
                processing = processing_cls(db, query)
                logger.info("Post-tag worker running OCR media_id=%s", media_id)
                await processing.run_ocr_for_media(media_id, ocr_backend)
                logger.info(
                    "Post-tag worker refreshing embedding media_id=%s", media_id
                )
                await enrichment_cls(db).ensure_media_embedding(media_id)
                logger.info("Post-tag worker completed media_id=%s", media_id)
        except Exception as exc:
            if (
                isinstance(exc, StorageUnavailable)
                or (
                    settings.library_paths_relative
                    and not await run_storage_read_io(current_filesystem().available)
                )
            ):
                logger.warning(
                    "Post-processing deferred until library reconnects media_id=%s",
                    media_id,
                )
                raise StorageUnavailable("Library storage disconnected") from exc
            logger.exception("Post-tag processing failed for media_id=%s", media_id)
            raise


async def _execute_embedding_backfill(item_id: uuid.UUID) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    async with storage_gate.operation(wait_for_storage=True):
        async with session_local() as db:
            try:
                await startup_state.wait_until_ready()
                await AdminService(db).run_embedding_backfill_item(item_id)
            except Exception as exc:
                await db.rollback()
                if (
                    isinstance(exc, StorageUnavailable)
                    or (
                        settings.library_paths_relative
                        and not await run_storage_read_io(
                            current_filesystem().available
                        )
                    )
                ):
                    logger.warning(
                        "Embedding backfill deferred until library reconnects item_id=%s",
                        item_id,
                    )
                    raise StorageUnavailable("Library storage disconnected") from exc
                logger.exception("Embedding backfill failed for item_id=%s", item_id)
                raise


async def _execute_reload_tagger(job: BackgroundJob) -> None:
    payload = job.payload or {}
    backend = str(payload.get("backend") or "")
    if not backend:
        raise ValueError("Missing tagger backend in reload_tagger job payload")

    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    await startup_state.wait_until_settled()

    async with _tagger_lifecycle_lock:
        active_tagger = _main_dep("tagger", tagger)
        active_tagger.status = "loading"
        active_tagger.target = backend
        active_tagger.error = None
        try:
            candidate = create_tagger(backend)
            await asyncio.to_thread(candidate.load)
        except Exception as exc:
            logger.exception("Tagger switch failed backend=%s", backend)
            active_tagger.status = "failed"
            active_tagger.target = None
            active_tagger.error = str(exc)[:500]
            await _persist_tagger_status(
                active_backend=active_tagger.active_name,
                status_value="failed",
                target_backend=None,
                error=str(exc)[:500],
                execution_provider=active_tagger._active.execution_provider,
            )
            raise

        active_tagger._active = candidate
        active_tagger.active_name = backend
        active_tagger._loaded = True
        active_tagger.status = "ready"
        active_tagger.target = None
        active_tagger.error = None
        if getattr(startup_state, "_error", None) is not None:
            active_ocr = _main_dep("ocr_backend", ocr_backend)
            active_embedding = _main_dep("embedding_backend", embedding_backend)
            try:
                await asyncio.to_thread(active_ocr.load)
                await asyncio.to_thread(active_embedding.load)
                startup_state.mark_ready()
            except Exception as exc:
                logger.exception(
                    "Failed completing ML startup recovery after tagger switch"
                )
                startup_state.mark_failed(exc)
        await _persist_tagger_status(
            active_backend=backend,
            status_value="ready",
            target_backend=None,
            error=None,
            execution_provider=candidate.execution_provider,
            persist_selected=True,
        )
        logger.info("Tagger switch finished backend=%s", backend)


async def _execute_control_job(job: BackgroundJob) -> None:
    if job.job_type == BackgroundJobType.RELOAD_TAGGER:
        await _execute_reload_tagger(job)
        return
    if job.job_type == BackgroundJobType.SCAN_LIBRARY:
        await library_storage.scan_library()
        return
    if job.job_type == BackgroundJobType.INGEST_LIBRARY:
        await library_storage.ingest_library()
        return
    if job.job_type == BackgroundJobType.STORAGE_MIGRATION:
        payload = job.payload or {}
        migration_id = payload.get("migration_id") or (
            str(job.entity_id) if job.entity_id else None
        )
        if not migration_id:
            raise ValueError("Missing migration_id in storage_migration job payload")
        await library_storage.run_migration(str(migration_id))
        return
    raise ValueError(f"Unsupported control job type: {job.job_type}")


async def _publish_storage_idle_after_error() -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    try:
        async with session_local() as db:
            await library_storage.publish_storage_updated(
                db,
                scanning=False,
                available=storage_gate.available,
                migration_status=await library_storage._latest_migration_status(db),
            )
            await db.commit()
    except Exception:
        logger.debug("Failed publishing storage.updated after error", exc_info=True)


async def _job_heartbeat_loop(job_id: uuid.UUID, stop_heartbeat: asyncio.Event) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    interval = max(10.0, min(60.0, settings.job_lease_timeout_seconds / 3.0))
    while not stop_heartbeat.is_set():
        try:
            await asyncio.wait_for(stop_heartbeat.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            pass
        try:
            async with session_local() as db:
                await BackgroundJobRepository(db).heartbeat(job_id)
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Heartbeat update failed job_id=%s", job_id, exc_info=True)


async def _run_job_pool(
    *,
    pool_name: str,
    job_types: tuple[str, ...],
    handler: Callable[[BackgroundJob], Awaitable[None]],
    listener: JobWakeupListener,
    stop_event: asyncio.Event,
    worker_index: int = 0,
) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    host = socket.gethostname()
    worker_id = f"{host}:{os.getpid()}:{pool_name}:{worker_index}"
    pool_event = listener.register_pool(f"{pool_name}:{worker_index}", job_types)
    while not stop_event.is_set():
        job: BackgroundJob | None = None
        try:
            pool_event.clear()
            async with session_local() as db:
                job = await BackgroundJobRepository(db).claim_next(job_types, worker_id)
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed claiming background job pool=%s", pool_name)
            await asyncio.sleep(1.0)
            continue

        if job is None:
            await listener.wait_for_pool(f"{pool_name}:{worker_index}", timeout=5.0)
            continue

        stop_heartbeat = asyncio.Event()
        heartbeat_task = asyncio.create_task(_job_heartbeat_loop(job.id, stop_heartbeat))
        try:
            await handler(job)
            async with session_local() as db:
                await BackgroundJobRepository(db).complete(job.id)
                await db.commit()
        except asyncio.CancelledError:
            raise
        except StorageUnavailable:
            try:
                async with session_local() as db:
                    await BackgroundJobRepository(db).defer_for_storage(
                        job.id, retry_delay_seconds=15.0
                    )
                    await db.commit()
            except Exception:
                logger.exception("Failed deferring background job job_id=%s", job.id)
        except Exception as exc:
            try:
                failed_job: BackgroundJob | None = None
                async with session_local() as db:
                    failed_job = await BackgroundJobRepository(db).fail(job.id, str(exc))
                    await db.commit()
                if (
                    failed_job is not None
                    and failed_job.status == BackgroundJobStatus.failed.value
                    and failed_job.job_type
                    in (
                        BackgroundJobType.SCAN_LIBRARY,
                        BackgroundJobType.INGEST_LIBRARY,
                    )
                ):
                    await _publish_storage_idle_after_error()
            except Exception:
                logger.exception("Failed recording background job failure job_id=%s", job.id)
        finally:
            stop_heartbeat.set()
            heartbeat_task.cancel()
            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass
            release_freed_memory()


async def _handle_tag_job(job: BackgroundJob) -> None:
    if job.entity_id is None:
        raise ValueError("tag_media job missing entity_id")
    await _execute_tag_media(job.entity_id, job=job)


async def _handle_post_tag_job(job: BackgroundJob) -> None:
    if job.entity_id is None:
        raise ValueError("post_tag_media job missing entity_id")
    await _execute_post_tag_media(job.entity_id)


async def _handle_embedding_backfill_job(job: BackgroundJob) -> None:
    if job.entity_id is None:
        raise ValueError("embedding_backfill job missing entity_id")
    await _execute_embedding_backfill(job.entity_id)


async def tagging_worker():
    active_tag_queue = _main_dep("tag_queue", tag_queue)
    active_post_tag_queue = _main_dep("post_tag_queue", post_tag_queue)
    while True:
        media_id: uuid.UUID = await active_tag_queue.get()
        try:
            await _execute_tag_media(media_id)
            if settings.post_tag_worker_count > 0:
                await active_post_tag_queue.put(media_id)
        except StorageUnavailable:
            await active_tag_queue.put(media_id)
        except Exception:
            pass
        finally:
            active_tag_queue.task_done()
            release_freed_memory()


async def post_tag_worker():
    active_post_tag_queue = _main_dep("post_tag_queue", post_tag_queue)
    while True:
        media_id: uuid.UUID = await active_post_tag_queue.get()
        try:
            await _execute_post_tag_media(media_id)
        except StorageUnavailable:
            await active_post_tag_queue.put(media_id)
        except Exception:
            pass
        finally:
            active_post_tag_queue.task_done()
            release_freed_memory()


async def _run_library_enrichment_after_post_tag(db, media_id: uuid.UUID) -> None:
    enrichment_cls = _main_dep(
        "MediaLibraryEnrichmentService", MediaLibraryEnrichmentService
    )
    media = await db.get(Media, media_id)
    if media is None or media.deleted_at is not None:
        return
    user = await db.scalar(select(User))
    if not isinstance(user, User) or not user.library_classification_enabled:
        return
    logger.info(
        "Post-tag worker running library classification enrichment media_id=%s",
        media_id,
    )
    result = await enrichment_cls(db).enrich_media(media_id, apply=True)
    if result.applied:
        logger.info(
            "Post-tag worker applied library classification media_id=%s applied=%s",
            media_id,
            {entity_type.value: names for entity_type, names in result.applied.items()},
        )


async def embedding_backfill_worker():
    active_backfill_queue = _main_dep(
        "embedding_backfill_queue", embedding_backfill_queue
    )
    while True:
        item_id: uuid.UUID = await active_backfill_queue.get()
        try:
            await _execute_embedding_backfill(item_id)
        except StorageUnavailable:
            await active_backfill_queue.put(item_id)
        except Exception:
            pass
        finally:
            active_backfill_queue.task_done()
            release_freed_memory()


async def trash_purge_worker() -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    interval_seconds = max(60, settings.trash_purge_interval_seconds)
    while True:
        async with storage_gate.operation(wait_for_storage=True):
            try:
                async with session_local() as db:
                    query = MediaQueryService(db)
                    lifecycle = MediaLifecycleService(db, query)
                    purged = await lifecycle.purge_expired_trash()
                    if purged:
                        logger.info("Purged %s expired trashed media records", purged)
            except Exception:
                logger.exception("Scheduled trash purge run failed")
        await asyncio.sleep(interval_seconds)


async def failed_tagging_retry_worker() -> None:
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    retry_fn = _main_dep("_retry_failed_media_jobs", _retry_failed_media_jobs)
    interval_seconds = max(60, settings.failed_tagging_retry_interval_seconds)
    while True:
        try:
            await startup_state.wait_until_ready()
            retried = await retry_fn()
            if retried:
                logger.info("Requeued %s failed media tagging jobs", retried)
        except Exception:
            logger.exception("Scheduled failed tagging retry run failed")
        await asyncio.sleep(interval_seconds)


async def _reconcile_failed_tag_media_job(
    db: AsyncSession, job: BackgroundJob
) -> None:
    if job.entity_id is None:
        return
    error_message = (job.last_error or "Worker lease expired")[:1024]
    media = await db.get(Media, job.entity_id)
    if media is not None and media.tagging_status == TaggingStatus.PROCESSING:
        media.tagging_status = TaggingStatus.FAILED
        media.tagging_error = error_message
        await db.flush()
        await publish_event(
            db,
            EVENT_MEDIA_UPDATED,
            {
                "media_id": str(media.id),
                "tagging_status": TaggingStatus.FAILED.value,
                "version": getattr(media, "version", 1),
            },
        )

    batch_items = (
        (
            await db.execute(
                select(ImportBatchItem)
                .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
                .where(
                    ImportBatch.type == BatchType.upload,
                    ImportBatchItem.media_id == job.entity_id,
                    ImportBatchItem.status == ItemStatus.processing,
                )
            )
        )
        .scalars()
        .all()
    )
    if batch_items:
        for item in batch_items:
            item.status = ItemStatus.failed
            item.step = ProcessingStep.tag
            item.progress_percent = 100
            item.error = error_message
        await db.flush()
        query = MediaQueryService(db)
        upload_service = MediaUploadService(
            db, MediaProcessingService(db, query), query
        )
        for batch_id in {item.batch_id for item in batch_items}:
            batch = await upload_service._refresh_import_batch_status(batch_id)
            if batch is not None:
                status_value = (
                    batch.status.value
                    if hasattr(batch.status, "value")
                    else str(batch.status)
                )
                await publish_event(
                    db,
                    EVENT_BATCH_UPDATED,
                    {"batch_id": str(batch.id), "status": status_value},
                )


async def _reconcile_exhausted_jobs(
    db: AsyncSession,
    failed_jobs: Sequence[BackgroundJob],
    *,
    reload_tagger_error: str,
) -> None:
    if not failed_jobs:
        return

    reloaded_tagger_failed = False
    storage_job_failed = False
    for job in failed_jobs:
        if job.job_type == BackgroundJobType.RELOAD_TAGGER:
            reloaded_tagger_failed = True
        elif job.job_type in (
            BackgroundJobType.SCAN_LIBRARY,
            BackgroundJobType.INGEST_LIBRARY,
        ):
            storage_job_failed = True
        elif job.job_type == BackgroundJobType.TAG_MEDIA and job.entity_id is not None:
            await _reconcile_failed_tag_media_job(db, job)

    if reloaded_tagger_failed:
        row = await update_tagger_runtime_status(
            db,
            status="failed",
            target_backend=None,
            error=reload_tagger_error,
        )
        await publish_event(db, EVENT_TAGGER_UPDATED, tagger_event_payload(row))

    if storage_job_failed and not await library_storage.has_active_storage_jobs(db):
        await library_storage.publish_storage_updated(
            db,
            scanning=False,
            available=storage_gate.available,
            migration_status=await library_storage._latest_migration_status(db),
        )


async def _reconcile_stuck_tagger_loading_state(
    db: AsyncSession, repo: BackgroundJobRepository
) -> None:
    row = await get_app_settings_row(db, for_update=True)
    if row is None or row.tagger_status != "loading":
        return
    if await repo.has_active_jobs((BackgroundJobType.RELOAD_TAGGER,)):
        return
    error_message = (
        "Worker restarted while switching tagger"
        if row.tagger_target_backend is not None
        else "Worker restarted while loading tagger"
    )
    updated_row = await update_tagger_runtime_status(
        db,
        status="failed",
        target_backend=None,
        error=error_message,
    )
    await publish_event(db, EVENT_TAGGER_UPDATED, tagger_event_payload(updated_row))


async def _reap_stale_jobs_once(listener: JobWakeupListener | None = None) -> None:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        repo = BackgroundJobRepository(db)
        reclaimed, failed_jobs = await repo.reclaim_stale_jobs_with_details(
            settings.job_lease_timeout_seconds
        )
        await _reconcile_exhausted_jobs(
            db,
            failed_jobs,
            reload_tagger_error="Worker timed out while switching tagger",
        )
        pruned = await repo.prune_finished(settings.job_prune_retention_days)
        await db.commit()
        if reclaimed and listener is not None:
            listener.wake(None)
        if reclaimed or pruned:
            logger.info(
                "Background job reaper reclaimed=%s pruned=%s",
                reclaimed,
                pruned,
            )


async def job_reaper_worker(listener: JobWakeupListener | None = None) -> None:
    while True:
        try:
            await _reap_stale_jobs_once(listener)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Background job reaper run failed")
        await asyncio.sleep(60.0)


async def _recover_pending_media_jobs(queue: asyncio.Queue | None = None) -> int:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        pending_media = (
            (
                await db.execute(
                    select(Media)
                    .where(
                        Media.deleted_at.is_(None),
                        Media.tagging_status.in_(["pending", "processing"]),
                    )
                    .order_by(Media.uploaded_at.asc(), Media.id.asc())
                )
            )
            .scalars()
            .all()
        )
        pending_upload_items = (
            (
                await db.execute(
                    select(ImportBatchItem)
                    .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
                    .join(Media, Media.id == ImportBatchItem.media_id)
                    .where(
                        ImportBatch.type == BatchType.upload,
                        ImportBatchItem.media_id.is_not(None),
                        ImportBatchItem.status.in_(
                            [ItemStatus.pending, ItemStatus.processing]
                        ),
                        Media.deleted_at.is_(None),
                        Media.tagging_status.in_(["pending", "processing"]),
                    )
                    .order_by(
                        ImportBatch.created_at.asc(), ImportBatchItem.updated_at.asc()
                    )
                )
            )
            .scalars()
            .all()
        )

        updated = False
        for media in pending_media:
            if media.tagging_status == "processing":
                media.tagging_status = "pending"
                updated = True

        for batch_item in pending_upload_items:
            if batch_item.status == ItemStatus.processing:
                batch_item.status = ItemStatus.pending
                updated = True

        ordered_media_ids: list[uuid.UUID] = []
        seen_media_ids: set[uuid.UUID] = set()

        for media in pending_media:
            media_id = media.id
            if media_id in seen_media_ids:
                continue
            seen_media_ids.add(media_id)
            ordered_media_ids.append(media_id)

        for batch_item in pending_upload_items:
            media_id = batch_item.media_id
            if media_id is None or media_id in seen_media_ids:
                continue
            seen_media_ids.add(media_id)
            ordered_media_ids.append(media_id)

        if queue is None:
            for media_id in ordered_media_ids:
                await enqueue_job(
                    db,
                    BackgroundJobType.TAG_MEDIA,
                    entity_id=media_id,
                    dedupe_key=f"tag_media:{media_id}",
                    priority=10,
                )
                updated = True

        if updated:
            await db.commit()

    if queue is not None:
        for media_id in ordered_media_ids:
            await queue.put(media_id)

    return len(ordered_media_ids)


async def _retry_failed_media_jobs(queue: asyncio.Queue | None = None) -> int:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        failed_media = (
            (
                await db.execute(
                    select(Media)
                    .where(
                        Media.deleted_at.is_(None),
                        Media.tagging_status == TaggingStatus.FAILED,
                    )
                    .order_by(
                        Media.tagging_finished_at.asc().nullsfirst(),
                        Media.uploaded_at.asc(),
                        Media.id.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        if not failed_media:
            return 0

        media_ids = [media.id for media in failed_media]
        failed_upload_items = (
            (
                await db.execute(
                    select(ImportBatchItem)
                    .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
                    .where(
                        ImportBatch.type == BatchType.upload,
                        ImportBatchItem.media_id.in_(media_ids),
                        ImportBatchItem.status == ItemStatus.failed,
                    )
                )
            )
            .scalars()
            .all()
        )

        now = datetime.now(timezone.utc)
        reset_counts_by_batch_id: dict[uuid.UUID, int] = {}

        for media in failed_media:
            media.tagging_status = TaggingStatus.PENDING
            media.tagging_error = None
            media.tagging_started_at = None
            media.tagging_finished_at = None
            media.retry_count = (media.retry_count or 0) + 1

        for item in failed_upload_items:
            item.status = ItemStatus.pending
            item.step = ProcessingStep.tag
            item.progress_percent = 0
            item.error = None
            reset_counts_by_batch_id[item.batch_id] = (
                reset_counts_by_batch_id.get(item.batch_id, 0) + 1
            )

        if reset_counts_by_batch_id:
            batches = (
                (
                    await db.execute(
                        select(ImportBatch).where(
                            ImportBatch.id.in_(list(reset_counts_by_batch_id))
                        )
                    )
                )
                .scalars()
                .all()
            )
            for batch in batches:
                reset_count = reset_counts_by_batch_id.get(batch.id, 0)
                if reset_count <= 0:
                    continue
                batch.queued_items += reset_count
                batch.failed_items = max(0, batch.failed_items - reset_count)
                batch.status = BatchStatus.running
                batch.finished_at = None
                batch.last_heartbeat_at = now

        if queue is None:
            for media_id in media_ids:
                await enqueue_job(
                    db,
                    BackgroundJobType.TAG_MEDIA,
                    entity_id=media_id,
                    dedupe_key=f"tag_media:{media_id}",
                    priority=10,
                )

        await db.commit()

    if queue is not None:
        for media_id in media_ids:
            await queue.put(media_id)

    return len(media_ids)


async def _recover_pending_embedding_backfill_jobs(
    queue: asyncio.Queue | None = None,
) -> int:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        pending_items = (
            (
                await db.execute(
                    select(ImportBatchItem)
                    .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
                    .where(
                        ImportBatch.type == BatchType.embedding_backfill,
                        ImportBatchItem.status.in_(
                            [ItemStatus.pending, ItemStatus.processing]
                        ),
                    )
                    .order_by(
                        ImportBatchItem.updated_at.asc(), ImportBatchItem.id.asc()
                    )
                )
            )
            .scalars()
            .all()
        )
        updated = False
        for item in pending_items:
            if item.status == ItemStatus.processing:
                item.status = ItemStatus.pending
                item.progress_percent = 0
                updated = True
        if queue is None:
            for item in pending_items:
                await enqueue_job(
                    db,
                    BackgroundJobType.EMBEDDING_BACKFILL,
                    entity_id=item.id,
                    dedupe_key=f"embedding_backfill:{item.id}",
                    priority=-1,
                )
                updated = True
        if updated:
            await db.commit()

    if queue is not None:
        for item in pending_items:
            await queue.put(item.id)
    return len(pending_items)


async def _has_active_reload_tagger_job(session_local: Any) -> bool:
    try:
        async with session_local() as db:
            return await BackgroundJobRepository(db).has_active_jobs(
                (BackgroundJobType.RELOAD_TAGGER,)
            )
    except Exception:
        logger.debug("Skipped active reload_tagger check", exc_info=True)
        return False


async def _initialize_ml_services() -> None:
    load_backend = _main_dep("load_saved_tagger_backend", load_saved_tagger_backend)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    active_tagger = _main_dep("tagger", tagger)
    active_ocr = _main_dep("ocr_backend", ocr_backend)
    active_embedding = _main_dep("embedding_backend", embedding_backend)
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with _tagger_lifecycle_lock:
        reload_active = False
        try:
            reload_active = await _has_active_reload_tagger_job(session_local)
            if reload_active:
                logger.info(
                    "Startup phase: skipping initial tagger load while reload_tagger job is active"
                )
            else:
                logger.info("Startup phase: loading tagger model")
                saved_tagger_backend = await load_backend()
                if saved_tagger_backend is not None:
                    active_tagger.select(saved_tagger_backend)
                await _persist_tagger_status(
                    active_backend=active_tagger.active_name,
                    status_value="loading",
                    target_backend=None,
                    error=None,
                )
                await asyncio.to_thread(active_tagger.load)
                logger.info("Startup phase complete: loading tagger model")

            logger.info("Startup phase: loading OCR model")
            await asyncio.to_thread(active_ocr.load)
            logger.info("Startup phase complete: loading OCR model")

            logger.info("Startup phase: loading embedding backend")
            await asyncio.to_thread(active_embedding.load)
            logger.info("Startup phase complete: loading embedding backend")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            startup_state.mark_failed(exc)
            if not reload_active and not await _has_active_reload_tagger_job(
                session_local
            ):
                await _persist_tagger_status(
                    active_backend=active_tagger.active_name,
                    status_value="failed",
                    target_backend=None,
                    error=str(exc)[:500],
                    execution_provider=active_tagger._active.execution_provider,
                )
            logger.exception("Background ML startup failed")
            return

        startup_state.mark_ready()
        if not reload_active and not await _has_active_reload_tagger_job(session_local):
            await _persist_tagger_status(
                active_backend=active_tagger.active_name,
                status_value="ready",
                target_backend=None,
                error=None,
                execution_provider=active_tagger._active.execution_provider,
            )
        logger.info("Background ML startup completed successfully")


async def start_worker_runtime() -> WorkerRuntime:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    startup_state.reset()

    await apply_saved_runtime_config()

    async with session_local() as db:
        repo = BackgroundJobRepository(db)
        reset_count, failed_jobs = await repo.reset_running_jobs_with_details()
        await _reconcile_exhausted_jobs(
            db,
            failed_jobs,
            reload_tagger_error="Worker restarted while switching tagger",
        )
        await _reconcile_stuck_tagger_loading_state(db, repo)
        await db.commit()
        if reset_count:
            logger.info("Reset %s interrupted running background jobs", reset_count)

    await library_storage.resume_migrations()
    recovered_count = await _recover_pending_media_jobs()
    recovered_embedding_count = await _recover_pending_embedding_backfill_jobs()
    if recovered_count:
        logger.info("Recovered %s pending media jobs after startup", recovered_count)
    if recovered_embedding_count:
        logger.info(
            "Recovered %s pending embedding backfill jobs after startup",
            recovered_embedding_count,
        )

    listener = JobWakeupListener()
    runtime = WorkerRuntime(listener=listener)
    await listener.start()

    runtime.tasks.append(asyncio.create_task(_initialize_ml_services()))

    for idx in range(max(1, settings.tagging_worker_count)):
        runtime.tasks.append(
            asyncio.create_task(
                _run_job_pool(
                    pool_name="tag_media",
                    job_types=(BackgroundJobType.TAG_MEDIA,),
                    handler=_handle_tag_job,
                    listener=listener,
                    stop_event=runtime.stop_event,
                    worker_index=idx,
                )
            )
        )

    for idx in range(max(0, settings.post_tag_worker_count)):
        runtime.tasks.append(
            asyncio.create_task(
                _run_job_pool(
                    pool_name="post_tag_media",
                    job_types=(BackgroundJobType.POST_TAG_MEDIA,),
                    handler=_handle_post_tag_job,
                    listener=listener,
                    stop_event=runtime.stop_event,
                    worker_index=idx,
                )
            )
        )

    runtime.tasks.append(
        asyncio.create_task(
            _run_job_pool(
                pool_name="embedding_backfill",
                job_types=(BackgroundJobType.EMBEDDING_BACKFILL,),
                handler=_handle_embedding_backfill_job,
                listener=listener,
                stop_event=runtime.stop_event,
                worker_index=0,
            )
        )
    )

    runtime.tasks.append(
        asyncio.create_task(
            _run_job_pool(
                pool_name="control",
                job_types=CONTROL_JOB_TYPES,
                handler=_execute_control_job,
                listener=listener,
                stop_event=runtime.stop_event,
                worker_index=0,
            )
        )
    )

    runtime.tasks.append(asyncio.create_task(library_storage.library_worker()))
    runtime.tasks.append(asyncio.create_task(trash_purge_worker()))
    runtime.tasks.append(asyncio.create_task(failed_tagging_retry_worker()))
    runtime.tasks.append(asyncio.create_task(preview_backfill_worker()))
    runtime.tasks.append(asyncio.create_task(job_reaper_worker(listener)))

    logger.info(
        "Worker runtime started tag_workers=%s post_tag_workers=%s",
        settings.tagging_worker_count,
        settings.post_tag_worker_count,
    )
    return runtime


async def stop_worker_runtime(runtime: WorkerRuntime | None) -> None:
    if runtime is None:
        return
    runtime.stop_event.set()
    for task in runtime.tasks:
        task.cancel()
    await tagger.shutdown()
    for task in runtime.tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
    await runtime.listener.stop()
    logger.info("Worker runtime stopped")


def _generate_preview_assets_for_backfill(
    media: Media,
) -> tuple[str | None, int | None, int | None, str | None, str | None]:
    if media.preview_path:
        try:
            existing_preview = resolve_media_path(media.preview_path)
            if existing_preview.is_file():
                with PILImage.open(existing_preview) as raw_img:
                    img = ImageOps.exif_transpose(raw_img)
                    color = extract_dominant_color(img)
                    return (
                        media.preview_path,
                        media.preview_width or img.width,
                        media.preview_height or img.height,
                        color,
                        None,
                    )
        except StorageUnavailable:
            raise
        except (OSError, ValueError):
            pass

    media_type_val = getattr(media.media_type, "value", media.media_type)
    if (
        media_type_val in (MediaType.GIF.value, MediaType.VIDEO.value)
        and media.poster_path
    ):
        try:
            poster = resolve_media_path(media.poster_path)
            if poster.is_file():
                preview_key, preview_w, preview_h, color = generate_preview_and_color(
                    poster, media.id
                )
                return preview_key, preview_w, preview_h, color, None
        except StorageUnavailable:
            raise
        except (OSError, ValueError):
            pass

    try:
        orig = resolve_media_path(media.filepath)
    except StorageUnavailable:
        raise
    except (OSError, ValueError):
        return None, None, None, None, None

    if not orig.is_file():
        return None, None, None, None, None

    if media_type_val == MediaType.VIDEO.value:
        poster = _extract_video_poster(orig, poster_path(media.id))
        if poster is None:
            return None, None, None, None, None
        preview_key, preview_w, preview_h, color = generate_preview_and_color(
            poster, media.id
        )
        return preview_key, preview_w, preview_h, color, stored_path(poster)

    preview_key, preview_w, preview_h, color = generate_preview_and_color(orig, media.id)
    return preview_key, preview_w, preview_h, color, None


async def _run_preview_backfill_batch(
    failed_ids: set[uuid.UUID],
    *,
    batch_size: int = 5,
    item_delay_seconds: float = 0.5,
) -> tuple[int, int]:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        stmt = (
            select(Media.id)
            .where(
                Media.deleted_at.is_(None),
                Media.file_status == "available",
                or_(Media.preview_path.is_(None), Media.dominant_color.is_(None)),
            )
            .order_by(Media.uploaded_at.desc(), Media.id.asc())
        )
        if failed_ids:
            stmt = stmt.where(Media.id.notin_(failed_ids))
        candidate_ids = list((await db.execute(stmt.limit(batch_size))).scalars().all())

    if not candidate_ids:
        return 0, 0

    processed = 0
    for idx, media_id in enumerate(candidate_ids):
        if idx > 0 and item_delay_seconds > 0:
            await asyncio.sleep(item_delay_seconds)
        async with storage_gate.operation(writer=True, wait_for_storage=False):
            async with session_local() as db:
                media = await db.get(Media, media_id)
                if (
                    media is None
                    or media.deleted_at is not None
                    or media.file_status != "available"
                ):
                    continue
                if media.preview_path is not None and media.dominant_color is not None:
                    continue
                (
                    preview_key,
                    preview_w,
                    preview_h,
                    color,
                    generated_poster_key,
                ) = await run_storage_io(_generate_preview_assets_for_backfill, media)
                if preview_key is not None and color is not None:
                    media.preview_path = preview_key
                    media.preview_width = preview_w
                    media.preview_height = preview_h
                    media.dominant_color = color
                    if generated_poster_key and not media.poster_path:
                        media.poster_path = generated_poster_key
                        media.poster_status = ProcessingStatus.DONE
                    await db.commit()
                    processed += 1
                else:
                    failed_ids.add(media_id)
        release_freed_memory()
    return len(candidate_ids), processed


async def preview_backfill_worker(
    interval_seconds: float = 60.0,
    item_delay_seconds: float = 0.5,
    batch_size: int = 5,
) -> None:
    failed_ids: set[uuid.UUID] = set()
    while True:
        try:
            fetched, processed = await _run_preview_backfill_batch(
                failed_ids,
                batch_size=batch_size,
                item_delay_seconds=item_delay_seconds,
            )
            if processed:
                logger.info("Preview backfill processed=%s", processed)
            if fetched >= batch_size:
                continue
            await asyncio.sleep(interval_seconds)
        except StorageUnavailable:
            logger.warning("Preview backfill deferred; library storage unavailable")
            await asyncio.sleep(15.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Preview backfill run failed")
            await asyncio.sleep(interval_seconds)
