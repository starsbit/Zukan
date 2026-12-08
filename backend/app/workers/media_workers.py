from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import sys
from typing import Any
import uuid

from PIL import Image as PILImage, ImageOps
from sqlalchemy import or_, select

from backend.app.config import settings
from backend.app.database import AsyncSessionLocal
from backend.app.ml.embedding import embedding_backend
from backend.app.ml.ocr import ocr_backend
from backend.app.ml.tagger import tagger
from backend.app.models.auth import User
from backend.app.models.media import Media, MediaType, ProcessingStatus, TaggingStatus
from backend.app.models.processing import (
    BatchStatus,
    BatchType,
    ImportBatch,
    ImportBatchItem,
    ItemStatus,
    ProcessingStep,
)
from backend.app.services.admin import AdminService
from backend.app.services.library_classification import MediaLibraryEnrichmentService
from backend.app.services.media.lifecycle import MediaLifecycleService
from backend.app.services.media.processing import MediaProcessingService
from backend.app.services.media.query import MediaQueryService
from backend.app.services.media.upload import MediaUploadService
from backend.app.services.processing import ProcessingService
from backend.app.services.storage_gate import storage_gate
from backend.app.services.tagger_settings import load_saved_tagger_backend
from backend.app.services.tags import TagService
from backend.app.storage.filesystem import StorageUnavailable, current_filesystem
from backend.app.storage.io import run_storage_io, run_storage_read_io
from backend.app.utils.library_paths import resolve_media_path, stored_path
from backend.app.utils.memory import release_freed_memory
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


ml_startup_state = _MlStartupState()


async def tagging_worker():
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    active_tag_queue = _main_dep("tag_queue", tag_queue)
    active_post_tag_queue = _main_dep("post_tag_queue", post_tag_queue)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    mark_failed = _main_dep("_mark_tagging_job_failed", _mark_tagging_job_failed)
    processing_cls = _main_dep("MediaProcessingService", MediaProcessingService)
    upload_cls = _main_dep("MediaUploadService", MediaUploadService)
    while True:
        media_id: uuid.UUID = await active_tag_queue.get()
        async with storage_gate.operation(wait_for_storage=True):
            try:
                async with session_local() as db:
                    result = await db.execute(select(Media).where(Media.id == media_id))
                    media_item = result.scalar_one_or_none()
                    if media_item is not None and (getattr(media_item, "file_status", None) or "available") != "available":
                        continue
                    if media_item is None:
                        logger.warning("Tagging worker skipped missing media media_id=%s", media_id)
                        continue
                    logger.info(
                        "Tagging worker picked media_id=%s status=%s queue_depth=%s",
                        media_id,
                        getattr(media_item.tagging_status, "value", media_item.tagging_status),
                        active_tag_queue.qsize(),
                    )
                    await startup_state.wait_until_ready()
                    query = MediaQueryService(db)
                    upload_service = upload_cls(db, processing_cls(db, query), query)
                    if media_item.tagging_status in ("pending", "processing"):
                        logger.info("Tagging worker running tag prediction media_id=%s", media_id)
                        await TagService(db, tagger).tag_media(media_id)
                    else:
                        logger.info(
                            "Tagging worker skipped tag prediction media_id=%s status=%s",
                            media_id,
                            getattr(media_item.tagging_status, "value", media_item.tagging_status),
                        )
                    await upload_service.mark_upload_batch_item_done(media_id)
                    try:
                        await ProcessingService(db).precompute_review_suggestions_for_media(media_id)
                    except Exception:
                        logger.exception("Failed to precompute missing-name review suggestions media_id=%s", media_id)
                    if settings.post_tag_worker_count > 0:
                        await active_post_tag_queue.put(media_id)
                    logger.info("Tagging worker completed media_id=%s", media_id)

            except Exception as exc:
                if settings.library_paths_relative and not await run_storage_read_io(current_filesystem().available):
                    await active_tag_queue.put(media_id)
                    logger.warning("Tagging deferred until library reconnects media_id=%s", media_id)
                else:
                    await mark_failed(media_id, exc)
                    logger.exception("Tagging failed for media_id=%s", media_id)
            finally:
                active_tag_queue.task_done()
                release_freed_memory()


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


async def post_tag_worker():
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    active_post_tag_queue = _main_dep("post_tag_queue", post_tag_queue)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    processing_cls = _main_dep("MediaProcessingService", MediaProcessingService)
    enrichment_cls = _main_dep("MediaLibraryEnrichmentService", MediaLibraryEnrichmentService)
    while True:
        media_id: uuid.UUID = await active_post_tag_queue.get()
        async with storage_gate.operation(wait_for_storage=True):
            try:
                await startup_state.wait_until_ready()
                async with session_local() as db:
                    media_item = await db.get(Media, media_id)
                    if media_item is not None and (getattr(media_item, "file_status", None) or "available") != "available":
                        continue
                    query = MediaQueryService(db)
                    processing = processing_cls(db, query)
                    logger.info(
                        "Post-tag worker picked media_id=%s queue_depth=%s",
                        media_id,
                        active_post_tag_queue.qsize(),
                    )
                    logger.info("Post-tag worker running OCR media_id=%s", media_id)
                    await processing.run_ocr_for_media(media_id, ocr_backend)
                    logger.info("Post-tag worker refreshing embedding media_id=%s", media_id)
                    await enrichment_cls(db).ensure_media_embedding(media_id)
                    logger.info("Post-tag worker completed media_id=%s", media_id)
            except Exception:
                if settings.library_paths_relative and not await run_storage_read_io(current_filesystem().available):
                    await active_post_tag_queue.put(media_id)
                    logger.warning("Post-processing deferred until library reconnects media_id=%s", media_id)
                else:
                    logger.exception("Post-tag processing failed for media_id=%s", media_id)
            finally:
                active_post_tag_queue.task_done()
                release_freed_memory()


async def _run_library_enrichment_after_post_tag(db, media_id: uuid.UUID) -> None:
    enrichment_cls = _main_dep("MediaLibraryEnrichmentService", MediaLibraryEnrichmentService)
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
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    active_backfill_queue = _main_dep("embedding_backfill_queue", embedding_backfill_queue)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    while True:
        item_id: uuid.UUID = await active_backfill_queue.get()
        async with storage_gate.operation(wait_for_storage=True):
            async with session_local() as db:
                try:
                    await startup_state.wait_until_ready()
                    await AdminService(db).run_embedding_backfill_item(item_id)
                except Exception:
                    await db.rollback()
                    if settings.library_paths_relative and not await run_storage_read_io(current_filesystem().available):
                        await active_backfill_queue.put(item_id)
                        logger.warning("Embedding backfill deferred until library reconnects item_id=%s", item_id)
                    else:
                        logger.exception("Embedding backfill failed for item_id=%s", item_id)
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
    active_tag_queue = _main_dep("tag_queue", tag_queue)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    retry_fn = _main_dep("_retry_failed_media_jobs", _retry_failed_media_jobs)
    interval_seconds = max(60, settings.failed_tagging_retry_interval_seconds)
    while True:
        try:
            await startup_state.wait_until_ready()
            retried = await retry_fn(active_tag_queue)
            if retried:
                logger.info("Requeued %s failed media tagging jobs", retried)
        except Exception:
            logger.exception("Scheduled failed tagging retry run failed")
        await asyncio.sleep(interval_seconds)


async def _recover_pending_media_jobs(queue: asyncio.Queue) -> int:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        pending_media = (
            (
                await db.execute(
                    select(Media).where(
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
                        ImportBatchItem.status.in_([ItemStatus.pending, ItemStatus.processing]),
                        Media.deleted_at.is_(None),
                        Media.tagging_status.in_(["pending", "processing"]),
                    )
                    .order_by(ImportBatch.created_at.asc(), ImportBatchItem.updated_at.asc())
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

        if updated:
            await db.commit()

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

    for media_id in ordered_media_ids:
        await queue.put(media_id)

    return len(ordered_media_ids)


async def _retry_failed_media_jobs(queue: asyncio.Queue) -> int:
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
            reset_counts_by_batch_id[item.batch_id] = reset_counts_by_batch_id.get(item.batch_id, 0) + 1

        if reset_counts_by_batch_id:
            batches = (
                (
                    await db.execute(
                        select(ImportBatch).where(ImportBatch.id.in_(list(reset_counts_by_batch_id)))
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

        await db.commit()

    for media_id in media_ids:
        await queue.put(media_id)

    return len(media_ids)


async def _recover_pending_embedding_backfill_jobs(queue: asyncio.Queue) -> int:
    session_local = _main_dep("AsyncSessionLocal", AsyncSessionLocal)
    async with session_local() as db:
        pending_items = (
            (
                await db.execute(
                    select(ImportBatchItem)
                    .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
                    .where(
                        ImportBatch.type == BatchType.embedding_backfill,
                        ImportBatchItem.status.in_([ItemStatus.pending, ItemStatus.processing]),
                    )
                    .order_by(ImportBatchItem.updated_at.asc(), ImportBatchItem.id.asc())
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
        if updated:
            await db.commit()

    for item in pending_items:
        await queue.put(item.id)
    return len(pending_items)


async def _initialize_ml_services() -> None:
    load_backend = _main_dep("load_saved_tagger_backend", load_saved_tagger_backend)
    startup_state = _main_dep("ml_startup_state", ml_startup_state)
    active_tagger = _main_dep("tagger", tagger)
    active_ocr = _main_dep("ocr_backend", ocr_backend)
    active_embedding = _main_dep("embedding_backend", embedding_backend)
    try:
        logger.info("Startup phase: loading tagger model")
        saved_tagger_backend = await load_backend()
        if saved_tagger_backend is not None:
            active_tagger.select(saved_tagger_backend)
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
        logger.exception("Background ML startup failed")
        return

    startup_state.mark_ready()
    logger.info("Background ML startup completed successfully")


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
    if media_type_val in (MediaType.GIF.value, MediaType.VIDEO.value) and media.poster_path:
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
