from __future__ import annotations
from backend.app.utils.library_paths import stored_path
from backend.app.storage.io import run_storage_io, run_storage_read_io
import asyncio
import hashlib
import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timezone
from typing import Any
from fastapi import UploadFile
from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.errors.error import AppError
from backend.app.models.auth import User
from backend.app.models.background_jobs import BackgroundJobType
from backend.app.models.media import Media, MediaType
from backend.app.models.processing import (
    BatchStatus,
    BatchType,
    ImportBatch,
    ImportBatchItem,
    ItemStatus,
    ProcessingStep,
)
from backend.app.models.relations import MediaEntity
from backend.app.repositories.tags import TagRepository
from backend.app.schemas import BatchUploadResponse, ExternalRefCreate, UploadResult
from backend.app.utils.media_common import (
    build_tag_payloads,
    limit_error_message,
    normalize_manual_tags,
)
from backend.app.services.background_jobs import enqueue_job
from backend.app.services.events import EVENT_BATCH_UPDATED, publish_event
from backend.app.services.media import get_tag_queue
from backend.app.services.media.processing import MediaProcessingService
from backend.app.services.media.query import MediaQueryService
from backend.app.services.relations import RelationService
from backend.app.utils.media_metadata import extract_media_metadata
from backend.app.utils.storage import (
    SavedUpload,
    delete_file,
    delete_media_files,
    save_bytes,
    save_upload,
)
from backend.app.utils.tagging import tag_names_mark_nsfw, tag_names_mark_sensitive
from backend.app.utils.thumbnails import generate_media_assets

logger = logging.getLogger(__name__)


@dataclass
class UploadBatchContext:
    accepted: int = 0
    duplicates: int = 0
    errors: int = 0
    pending_items: int = 0
    done_items: int = 0
    failed_items: int = 0
    queued_media_ids: list[uuid.UUID] = field(default_factory=list)
    processing_media_ids: list[uuid.UUID] = field(default_factory=list)
    results: list[UploadResult] = field(default_factory=list)


def calculate_batch_status(*, total: int, pending: int, processing: int, failed: int) -> BatchStatus:
    if pending or processing:
        return BatchStatus.running
    if failed == total and total > 0:
        return BatchStatus.failed
    if failed > 0:
        return BatchStatus.partial_failed
    return BatchStatus.done


# Files of one batch whose slow part (library write, thumbnails) runs at the same time.
# Bounded because every slot can hold a fully decoded image.
PREPARE_CONCURRENCY = 3


@dataclass(frozen=True)
class PreparedUpload:
    saved: SavedUpload
    metadata: Any
    modified_at: datetime
    assets: Any


# Larger files are only hashed while they are written to the library.
PRECHECK_MAX_BYTES = 64 * 1024 * 1024


def _spooled_sha256(upload: UploadFile) -> str | None:
    if (upload.size or 0) > PRECHECK_MAX_BYTES:
        return None
    upload.file.seek(0)
    digest = hashlib.sha256()
    while chunk := upload.file.read(1024 * 1024):
        digest.update(chunk)
    upload.file.seek(0)
    return digest.hexdigest()


async def prepare_upload(upload: UploadFile, *, with_assets: bool = True) -> PreparedUpload | None:
    """Store one file and create its thumbnails. Touches no database state.

    Probable duplicates skip the thumbnails; they are created later if needed after all.
    """
    saved = await save_upload(upload)
    if saved is None:
        return None
    try:
        metadata = await run_storage_io(
            extract_media_metadata, str(saved.path), saved.media_type
        )
        file_mtime = (await run_storage_io(saved.path.stat)).st_mtime
        assets = None
        if with_assets:
            assets = await run_storage_io(
                generate_media_assets,
                str(saved.path),
                saved.media_type,
                _media_id_for(saved),
            )
    except Exception:
        await _discard_files(saved)
        raise
    return PreparedUpload(
        saved, metadata, datetime.fromtimestamp(file_mtime, tz=UTC), assets
    )


async def _discard_files(saved: SavedUpload, assets: Any = None) -> None:
    """Remove the files of an upload that will not get a database row."""
    try:
        if assets is None:
            await run_storage_io(delete_file, str(saved.path))
            return
        await run_storage_io(
            delete_media_files,
            str(saved.path),
            getattr(assets, "poster_path", None),
            getattr(assets, "thumbnail_path", None),
            getattr(assets, "preview_path", None),
        )
    except Exception:
        # The error that ended the upload is the one to report.
        logger.warning("Could not remove abandoned upload path=%s", saved.path, exc_info=True)


async def prepare_uploads(
    files: list[UploadFile], probable_duplicates: frozenset[int] = frozenset()
) -> list[PreparedUpload | None]:
    slots = asyncio.Semaphore(PREPARE_CONCURRENCY)

    async def prepare(index: int, upload: UploadFile) -> PreparedUpload | None:
        async with slots:
            return await prepare_upload(
                upload, with_assets=index not in probable_duplicates
            )

    # Let every file finish before reporting an error: no write may outlive the request.
    results = await asyncio.gather(
        *(prepare(index, upload) for index, upload in enumerate(files)),
        return_exceptions=True,
    )
    error = next((r for r in results if isinstance(r, BaseException)), None)
    if error is not None:
        for result in results:
            if isinstance(result, PreparedUpload):
                await _discard_files(result.saved, result.assets)
        raise error
    return results


def _media_id_for(saved: SavedUpload) -> uuid.UUID:
    stem = saved.path.stem
    return uuid.UUID(stem) if len(stem) == 32 else uuid.uuid4()


class MediaPostProcessor:
    def __init__(self, processing: MediaProcessingService) -> None:
        self._processing = processing

    async def dispatch(self, media_ids: list[uuid.UUID]) -> None:
        if not media_ids:
            return
        queue = get_tag_queue()
        if queue is not None:
            logger.info("Queued media for background post-processing count=%s", len(media_ids))
            for media_id in media_ids:
                await queue.put(media_id)


class MediaUploadWorkflow:
    def __init__(
        self,
        *,
        db: AsyncSession,
        query: MediaQueryService,
        tags_repo: TagRepository,
        post_processor: MediaPostProcessor,
    ) -> None:
        self._db = db
        self._query = query
        self._tags_repo = tags_repo
        self._post_processor = post_processor

    async def run(
        self,
        *,
        user: User,
        files: list[UploadFile],
        album_id: uuid.UUID | None,
        tags: list[str] | None,
        captured_at_override: datetime | None = None,
        captured_at_values: list[datetime] | None = None,
        external_refs_values: list[list[ExternalRefCreate]] | None = None,
    ) -> BatchUploadResponse:
        await self._require_album(album_id, user)
        upload_batch = await self._create_upload_batch(user, len(files))
        ctx = UploadBatchContext()
        prepared_files = await prepare_uploads(
            files, await self._probable_duplicates(files)
        )
        for index, (upload, prepared) in enumerate(zip(files, prepared_files)):
            per_file_override = captured_at_override
            if captured_at_values and index < len(captured_at_values):
                per_file_override = captured_at_values[index]
            per_file_external_refs = None
            if external_refs_values and index < len(external_refs_values):
                per_file_external_refs = external_refs_values[index]
            await self._process_single_upload(
                upload_batch=upload_batch,
                original_name=upload.filename or "unknown",
                prepared=prepared,
                user=user,
                tags=tags,
                captured_at_override=per_file_override,
                external_refs=per_file_external_refs,
                ctx=ctx,
            )
        self._finalize_upload_batch(upload_batch, ctx)
        await self._enqueue_background_jobs(upload_batch, ctx.processing_media_ids)
        await self._db.commit()
        await self._attach_album_if_needed(album_id, ctx.queued_media_ids, user)
        await self._post_processor.dispatch(ctx.processing_media_ids)
        logger.info(
            "Upload batch finished batch_id=%s accepted=%s duplicates=%s errors=%s queued=%s",
            upload_batch.id,
            ctx.accepted,
            ctx.duplicates,
            ctx.errors,
            len(ctx.processing_media_ids),
        )
        return self._build_response(upload_batch, ctx)

    async def _probable_duplicates(self, files: list[UploadFile]) -> frozenset[int]:
        hashes = [await run_storage_read_io(_spooled_sha256, file) for file in files]
        seen = await self._query.get_existing_sha256(
            [digest for digest in hashes if digest]
        )
        duplicates = set()
        for index, digest in enumerate(hashes):
            if digest is None:
                continue
            if digest in seen:
                duplicates.add(index)
            seen.add(digest)
        return frozenset(duplicates)

    async def _create_upload_batch(self, user: User, total_items: int) -> ImportBatch:
        now = datetime.now(timezone.utc)
        upload_batch = ImportBatch(
            type=BatchType.upload,
            status=BatchStatus.running,
            total_items=total_items,
            started_at=now,
            last_heartbeat_at=now,
        )
        self._db.add(upload_batch)
        await self._db.flush()
        return upload_batch

    async def _process_single_upload(
        self,
        *,
        upload_batch: ImportBatch,
        original_name: str,
        prepared: PreparedUpload | None,
        user: User,
        tags: list[str] | None,
        captured_at_override: datetime | None,
        external_refs: list[ExternalRefCreate] | None = None,
        ctx: UploadBatchContext,
    ) -> None:
        batch_item = self._new_batch_item(upload_batch.id, original_name)
        if prepared is None:
            logger.warning("Upload file rejected original_name=%s", original_name)
            await self._handle_failed_upload(batch_item, original_name, ctx)
            return
        saved = prepared.saved
        file_metadata = prepared.metadata
        if captured_at_override is not None:
            captured_at = _normalize_utc(captured_at_override)
        elif file_metadata.captured_at:
            captured_at = file_metadata.captured_at
        else:
            captured_at = prepared.modified_at
        existing = await self._query.get_media_by_sha256(saved.sha256)
        if existing is not None:
            logger.info(
                "Upload file matched existing media original_name=%s existing_media_id=%s",
                original_name,
                existing.id,
            )
            await self._handle_existing_media(
                batch_item=batch_item,
                existing=existing,
                original_name=original_name,
                captured_at=captured_at,
                saved_path=str(saved.path),
                assets=prepared.assets,
                tags=tags,
                external_refs=external_refs,
                ctx=ctx,
            )
            return
        await self._handle_new_media(
            batch_item=batch_item,
            user=user,
            original_name=original_name,
            saved=saved,
            file_metadata=file_metadata,
            assets=prepared.assets,
            tags=tags,
            external_refs=external_refs,
            captured_at=captured_at,
            ctx=ctx,
        )

    def _new_batch_item(self, batch_id: uuid.UUID, original_name: str) -> ImportBatchItem:
        return ImportBatchItem(
            batch_id=batch_id,
            source_filename=original_name,
            status=ItemStatus.pending,
            step=ProcessingStep.ingest,
            progress_percent=0,
        )

    async def _handle_failed_upload(
        self,
        batch_item: ImportBatchItem,
        original_name: str,
        ctx: UploadBatchContext,
        error: str = "Unsupported type or file too large",
    ) -> None:
        batch_item.status = ItemStatus.failed
        batch_item.error = error
        batch_item.progress_percent = 100

        self._db.add(batch_item)
        await self._db.flush()

        ctx.errors += 1
        ctx.failed_items += 1
        logger.warning("Upload file failed original_name=%s reason=%s", original_name, batch_item.error)
        ctx.results.append(
            UploadResult(
                id=None,
                batch_item_id=batch_item.id,
                original_filename=original_name,
                status="error",
                message=batch_item.error,
            )
        )

    async def _handle_existing_media(
        self,
        *,
        batch_item: ImportBatchItem,
        existing: Media,
        original_name: str,
        captured_at: datetime,
        saved_path: str,
        assets: Any = None,
        tags: list[str] | None = None,
        external_refs: list[ExternalRefCreate] | None = None,
        ctx: UploadBatchContext,
    ) -> None:
        await run_storage_io(
            delete_media_files,
            saved_path,
            getattr(assets, "poster_path", None),
            getattr(assets, "thumbnail_path", None),
            getattr(assets, "preview_path", None),
        )

        if existing.deleted_at is None:
            batch_item.media_id = existing.id
            batch_item.status = ItemStatus.skipped
            batch_item.error = "Media already exists"
            batch_item.progress_percent = 100

            self._db.add(batch_item)
            await self._db.flush()

            ctx.duplicates += 1
            ctx.done_items += 1
            logger.info("Upload duplicate skipped media_id=%s original_name=%s", existing.id, original_name)
            ctx.results.append(
                UploadResult(
                    id=existing.id,
                    batch_item_id=batch_item.id,
                    original_filename=original_name,
                    status="duplicate",
                    message=batch_item.error,
                )
            )
            return

        existing.deleted_at = None
        existing.original_filename = original_name
        normalized_tags = normalize_manual_tags(tags) if tags else []
        has_manual_annotations = bool(normalized_tags)
        existing.tagging_status = "done" if has_manual_annotations else "pending"
        existing.tagging_error = None
        existing.captured_at = existing.captured_at or captured_at
        if has_manual_annotations:
            await self._apply_manual_annotations(
                media=existing,
                normalized_tags=normalized_tags,
            )
        if external_refs is not None:
            await self._replace_external_refs(existing, external_refs)

        batch_item.media_id = existing.id
        batch_item.status = ItemStatus.done if has_manual_annotations else ItemStatus.pending
        batch_item.step = ProcessingStep.tag
        batch_item.progress_percent = 100 if has_manual_annotations else 0

        self._db.add(batch_item)
        await self._db.flush()

        ctx.accepted += 1
        if has_manual_annotations:
            ctx.done_items += 1
        else:
            ctx.pending_items += 1
        ctx.queued_media_ids.append(existing.id)
        ctx.processing_media_ids.append(existing.id)
        logger.info("Upload restored deleted media media_id=%s original_name=%s", existing.id, original_name)
        ctx.results.append(
            UploadResult(
                id=existing.id,
                batch_item_id=batch_item.id,
                original_filename=original_name,
                status="accepted",
            )
        )

    async def _handle_new_media(
        self,
        *,
        batch_item: ImportBatchItem,
        user: User,
        original_name: str,
        saved: Any,
        file_metadata: Any,
        tags: list[str] | None,
        captured_at: datetime,
        external_refs: list[ExternalRefCreate] | None = None,
        assets: Any = None,
        ctx: UploadBatchContext,
    ) -> None:
        media_id = _media_id_for(saved)
        if assets is None:
            assets = await run_storage_io(
                generate_media_assets, str(saved.path), saved.media_type, media_id
            )
        normalized_tags = normalize_manual_tags(tags) if tags else []
        has_manual_annotations = bool(normalized_tags)
        media = Media(
            id=media_id,
            filename=saved.path.name,
            original_filename=original_name,
            filepath=stored_path(saved.path),
            file_size=saved.file_size,
            sha256=saved.sha256,
            mime_type=saved.mime_type,
            media_type=saved.media_type,
            width=file_metadata.width,
            height=file_metadata.height,
            duration_seconds=file_metadata.duration_seconds,
            frame_count=file_metadata.frame_count,
            tagging_status="done" if has_manual_annotations else "pending",
            tagging_error=None,
            thumbnail_path=assets.thumbnail_path,
            thumbnail_status="done" if assets.thumbnail_path else "failed",
            poster_path=assets.poster_path,
            poster_status="done"
            if assets.poster_path or saved.media_type == MediaType.IMAGE
            else "failed",
            preview_path=assets.preview_path,
            preview_width=assets.preview_width,
            preview_height=assets.preview_height,
            dominant_color=assets.dominant_color,
            captured_at=captured_at,
        )
        self._db.add(media)
        await self._db.flush()
        if has_manual_annotations:
            await self._apply_manual_annotations(
                media=media,
                normalized_tags=normalized_tags,
            )
        if external_refs is not None:
            await self._replace_external_refs(media, external_refs)
        batch_item.media_id = media.id
        if has_manual_annotations:
            batch_item.status = ItemStatus.done
            batch_item.step = ProcessingStep.tag
            batch_item.progress_percent = 100
            ctx.done_items += 1
        else:
            batch_item.status = ItemStatus.pending
            batch_item.step = ProcessingStep.tag
            batch_item.progress_percent = 0
            ctx.pending_items += 1
        self._db.add(batch_item)
        await self._db.flush()
        ctx.accepted += 1
        ctx.queued_media_ids.append(media.id)
        ctx.processing_media_ids.append(media.id)
        logger.info(
            "Upload accepted media_id=%s original_name=%s manual_tags=%s",
            media.id,
            original_name,
            len(normalized_tags),
        )
        ctx.results.append(
            UploadResult(
                id=media.id,
                batch_item_id=batch_item.id,
                original_filename=original_name,
                status="accepted",
            )
        )

    async def _apply_manual_annotations(
        self,
        *,
        media: Media,
        normalized_tags: list[str],
    ) -> None:
        if normalized_tags:
            await self._tags_repo.set_media_tag_links(
                media, build_tag_payloads(normalized_tags), source="manual"
            )
        media.is_nsfw = tag_names_mark_nsfw(normalized_tags)
        media.is_sensitive = tag_names_mark_sensitive(normalized_tags)

        state = inspect(media)
        if state.pending or not hasattr(self._db, "sync_session"):
            existing_entities: list[MediaEntity] = []
        else:
            result = await self._db.execute(
                select(MediaEntity).where(MediaEntity.media_id == media.id)
            )
            scalars = getattr(result, "scalars", None)
            if callable(scalars):
                scalar_result = scalars()
                all_rows = getattr(scalar_result, "all", None)
                existing_entities = all_rows() if callable(all_rows) else []
            else:
                existing_entities = []
        for entity in existing_entities:
            await self._db.delete(entity)
        await self._db.flush()


    async def _replace_external_refs(self, media: Media, external_refs: list[ExternalRefCreate]) -> None:
        await RelationService(self._db).replace_external_refs(media, external_refs)

    async def run_from_url(
        self,
        *,
        user: User,
        url: str,
        album_id: uuid.UUID | None,
        tags: list[str] | None,
        captured_at_override: datetime | None = None,
        external_refs: list[ExternalRefCreate] | None = None,
    ) -> BatchUploadResponse:
        from backend.app.services.media.cobalt import cobalt_enabled, resolve_via_cobalt
        from backend.app.services.media.vxtwitter import resolve_via_vxtwitter, twitter_status_path

        await self._require_album(album_id, user)
        resolved_items: list[tuple[str, bool]] = []
        if cobalt_enabled():
            try:
                resolved_items = [
                    (item.url, True) for item in await resolve_via_cobalt(url)
                ]
            except AppError as exc:
                logger.info(
                    "Cobalt resolution failed url=%s error=%s",
                    url,
                    exc.detail.get("message")
                    if isinstance(exc.detail, dict)
                    else exc.detail,
                )
        if not resolved_items:
            status_path = twitter_status_path(url)
            if status_path:
                resolved_items = [
                    (media_url, False) for media_url in await resolve_via_vxtwitter(status_path)
                ]
            else:
                resolved_items = [(url, False)]
        upload_batch = await self._create_upload_batch(
            user, total_items=len(resolved_items)
        )
        logger.info(
            "URL ingest batch started batch_id=%s user_id=%s url=%s item_count=%s",
            upload_batch.id,
            user.id,
            url,
            len(resolved_items),
        )
        ctx = UploadBatchContext()
        for item_url, item_trusted in resolved_items:
            await self._process_single_url_item(
                upload_batch=upload_batch,
                url=item_url,
                trusted=item_trusted,
                user=user,
                tags=tags,
                captured_at_override=captured_at_override,
                external_refs=external_refs,
                ctx=ctx,
            )
        self._finalize_upload_batch(upload_batch, ctx)
        await self._enqueue_background_jobs(upload_batch, ctx.processing_media_ids)
        await self._db.commit()
        await self._attach_album_if_needed(album_id, ctx.queued_media_ids, user)
        await self._post_processor.dispatch(ctx.processing_media_ids)
        logger.info(
            "URL ingest batch finished batch_id=%s accepted=%s duplicates=%s errors=%s",
            upload_batch.id,
            ctx.accepted,
            ctx.duplicates,
            ctx.errors,
        )
        return self._build_response(upload_batch, ctx)

    async def _process_single_url_item(
        self,
        *,
        upload_batch: ImportBatch,
        url: str,
        trusted: bool = False,
        user: User,
        tags: list[str] | None,
        captured_at_override: datetime | None,
        external_refs: list[ExternalRefCreate] | None,
        ctx: UploadBatchContext,
    ) -> None:
        from backend.app.services.media.url_fetch import fetch_url_as_bytes

        path_segment = url.rstrip("/").split("/")[-1].split("?")[0] or "download"
        original_name = path_segment[:255]
        batch_item = self._new_batch_item(upload_batch.id, original_name)
        max_size_bytes = 10 * 1024**3
        try:
            content, mime_type = await fetch_url_as_bytes(
                url, max_size_bytes=max_size_bytes, trusted=trusted
            )
        except AppError as exc:
            message = (
                exc.detail.get("message")
                if isinstance(exc.detail, dict)
                else str(exc.detail)
            )
            await self._handle_failed_upload(
                batch_item, original_name, ctx, error=message
            )
            return
        saved = await save_bytes(content, declared_mime_type=mime_type, source_name=url)
        if saved is None:
            await self._handle_failed_upload(batch_item, original_name, ctx)
            return
        if "." not in original_name:
            extension = saved.path.suffix
            original_name = original_name[:255 - len(extension)] + extension
            batch_item.source_filename = original_name
        file_metadata = await run_storage_io(extract_media_metadata, str(saved.path), saved.media_type)
        captured_at = (
            _normalize_utc(captured_at_override)
            if captured_at_override is not None
            else datetime.now(UTC)
        )
        existing = await self._query.get_media_by_sha256(saved.sha256)
        if existing is not None:
            await self._handle_existing_media(
                batch_item=batch_item,
                existing=existing,
                original_name=original_name,
                captured_at=captured_at,
                saved_path=str(saved.path),
                tags=tags,
                external_refs=external_refs,
                ctx=ctx,
            )
            return
        await self._handle_new_media(
            batch_item=batch_item,
            user=user,
            original_name=original_name,
            saved=saved,
            file_metadata=file_metadata,
            tags=tags,
            external_refs=external_refs,
            captured_at=captured_at,
            ctx=ctx,
        )

    async def create_media_from_saved_upload(
        self,
        *,
        user: User,
        original_name: str,
        saved: SavedUpload,
        captured_at: datetime,
        tags: list[str] | None = None,
    ) -> Media:
        file_metadata = await run_storage_io(extract_media_metadata, str(saved.path), saved.media_type)
        media_id = (
            uuid.UUID(saved.path.stem)
            if len(saved.path.stem) == 32
            else uuid.uuid4()
        )
        assets = await run_storage_io(
            generate_media_assets, str(saved.path), saved.media_type, media_id
        )
        normalized_tags = normalize_manual_tags(tags) if tags else []
        media = Media(
            id=media_id,
            filename=saved.path.name,
            original_filename=original_name,
            filepath=stored_path(saved.path),
            file_size=saved.file_size,
            sha256=saved.sha256,
            mime_type=saved.mime_type,
            media_type=saved.media_type,
            width=file_metadata.width,
            height=file_metadata.height,
            duration_seconds=file_metadata.duration_seconds,
            frame_count=file_metadata.frame_count,
            tagging_status="done" if normalized_tags else "pending",
            tagging_error=None,
            thumbnail_path=assets.thumbnail_path,
            thumbnail_status="done" if assets.thumbnail_path else "failed",
            poster_path=assets.poster_path,
            poster_status="done"
            if assets.poster_path or saved.media_type == MediaType.IMAGE
            else "failed",
            preview_path=assets.preview_path,
            preview_width=assets.preview_width,
            preview_height=assets.preview_height,
            dominant_color=assets.dominant_color,
            captured_at=captured_at,
        )
        self._db.add(media)
        await self._db.flush()
        if normalized_tags:
            await self._tags_repo.set_media_tag_links(
                media, build_tag_payloads(normalized_tags), source="manual"
            )
            media.is_nsfw = tag_names_mark_nsfw(normalized_tags)
            media.is_sensitive = tag_names_mark_sensitive(normalized_tags)
        return media

    async def _enqueue_background_jobs(
        self, upload_batch: ImportBatch, media_ids: list[uuid.UUID]
    ) -> None:
        for media_id in media_ids:
            await enqueue_job(
                self._db,
                BackgroundJobType.TAG_MEDIA,
                entity_id=media_id,
                dedupe_key=f"tag_media:{media_id}",
                priority=10,
            )
        status_value = (
            upload_batch.status.value
            if hasattr(upload_batch.status, "value")
            else str(upload_batch.status)
        )
        await publish_event(
            self._db,
            EVENT_BATCH_UPDATED,
            {"batch_id": str(upload_batch.id), "status": status_value},
        )

    def _finalize_upload_batch(self, upload_batch: ImportBatch, ctx: UploadBatchContext) -> None:
        upload_batch.queued_items = ctx.pending_items
        upload_batch.processing_items = 0
        upload_batch.done_items = ctx.done_items
        upload_batch.failed_items = ctx.failed_items
        upload_batch.last_heartbeat_at = datetime.now(timezone.utc)
        status = calculate_batch_status(
            total=upload_batch.total_items,
            pending=ctx.pending_items,
            processing=0,
            failed=ctx.failed_items,
        )
        upload_batch.status = status
        if status == BatchStatus.running:
            upload_batch.finished_at = None
        else:
            upload_batch.finished_at = datetime.now(timezone.utc)

    async def _require_album(self, album_id: uuid.UUID | None, user: User) -> None:
        """Refuse an unknown album before anything is stored, not after."""
        if album_id is None:
            return
        from backend.app.services.albums import AlbumService

        await AlbumService(self._db).require_manual_album_for_edit(album_id, user)

    async def _attach_album_if_needed(
        self,
        album_id: uuid.UUID | None,
        queued_media_ids: list[uuid.UUID],
        user: User,
    ) -> None:
        if album_id is None or not queued_media_ids:
            return
        from backend.app.services.albums import AlbumService

        await AlbumService(self._db).add_media_to_album(album_id, queued_media_ids, user)
        logger.info("Attached uploaded media to album album_id=%s user_id=%s media_count=%s", album_id, user.id, len(queued_media_ids))

    def _build_response(self, upload_batch: ImportBatch, ctx: UploadBatchContext) -> BatchUploadResponse:
        return BatchUploadResponse(
            batch_id=upload_batch.id,
            batch_url=f"/api/v1/me/import-batches/{upload_batch.id}",
            batch_items_url=f"/api/v1/me/import-batches/{upload_batch.id}/items",
            accepted=ctx.accepted,
            duplicates=ctx.duplicates,
            errors=ctx.errors,
            results=ctx.results,
        )


class MediaUploadService:
    def __init__(
        self,
        db: AsyncSession,
        processing: MediaProcessingService,
        query: MediaQueryService,
    ) -> None:
        self._db = db
        self._processing = processing
        self._query = query
        self._tags = TagRepository(db)
        self._post_processor = MediaPostProcessor(processing)

    async def upload_files(
        self,
        user: User,
        files: list[UploadFile],
        *,
        album_id: uuid.UUID | None = None,
        tags: list[str] | None = None,
        captured_at_override: datetime | None = None,
        captured_at_values: list[datetime] | None = None,
        external_refs_values: list[list[ExternalRefCreate]] | None = None,
    ) -> BatchUploadResponse:
        workflow = MediaUploadWorkflow(
            db=self._db,
            query=self._query,
            tags_repo=self._tags,
            post_processor=self._post_processor,
        )
        return await workflow.run(
            user=user,
            files=files,
            album_id=album_id,
            tags=tags,
            captured_at_override=captured_at_override,
            captured_at_values=captured_at_values,
            external_refs_values=external_refs_values,
        )

    async def ingest_url(
        self,
        user: User,
        url: str,
        *,
        album_id: uuid.UUID | None = None,
        tags: list[str] | None = None,
        captured_at_override: datetime | None = None,
        external_refs: list[ExternalRefCreate] | None = None,
    ) -> BatchUploadResponse:
        workflow = MediaUploadWorkflow(
            db=self._db,
            query=self._query,
            tags_repo=self._tags,
            post_processor=self._post_processor,
        )
        return await workflow.run_from_url(
            user=user,
            url=url,
            album_id=album_id,
            tags=tags,
            captured_at_override=captured_at_override,
            external_refs=external_refs,
        )

    async def mark_upload_batch_item_done(self, media_id: uuid.UUID) -> None:
        item = await self._query.get_upload_batch_item_for_media(media_id)
        if item is None:
            return
        item.status = ItemStatus.done
        item.step = ProcessingStep.tag
        item.progress_percent = 100
        item.error = None
        batch = await self._refresh_import_batch_status(item.batch_id)
        if batch is not None:
            status_value = (
                batch.status.value
                if hasattr(batch.status, "value")
                else str(batch.status)
            )
            await publish_event(
                self._db,
                EVENT_BATCH_UPDATED,
                {"batch_id": str(batch.id), "status": status_value},
            )
        await self._db.commit()

    async def mark_upload_batch_item_failed(self, media_id: uuid.UUID, error_message: str) -> None:
        item = await self._query.get_upload_batch_item_for_media(media_id)
        if item is None:
            return
        item.status = ItemStatus.failed
        item.step = ProcessingStep.tag
        item.progress_percent = 100
        item.error = limit_error_message(error_message)
        batch = await self._refresh_import_batch_status(item.batch_id)
        if batch is not None:
            status_value = (
                batch.status.value
                if hasattr(batch.status, "value")
                else str(batch.status)
            )
            await publish_event(
                self._db,
                EVENT_BATCH_UPDATED,
                {"batch_id": str(batch.id), "status": status_value},
            )
        await self._db.commit()

    async def _refresh_import_batch_status(self, batch_id: uuid.UUID) -> ImportBatch | None:
        batch = await self._query.get_import_batch(batch_id)
        if batch is None:
            return None

        statuses = await self._query.get_import_batch_statuses(batch_id)
        batch.total_items = len(statuses)
        batch.queued_items = sum(1 for status in statuses if status == ItemStatus.pending)
        batch.processing_items = sum(1 for status in statuses if status == ItemStatus.processing)
        batch.done_items = sum(1 for status in statuses if status in {ItemStatus.done, ItemStatus.skipped})
        batch.failed_items = sum(1 for status in statuses if status == ItemStatus.failed)
        batch.last_heartbeat_at = datetime.now(timezone.utc)

        if batch.queued_items > 0 or batch.processing_items > 0:
            batch.status = BatchStatus.running
            batch.finished_at = None
            return batch
        if batch.failed_items == batch.total_items and batch.total_items > 0:
            batch.status = BatchStatus.failed
        elif batch.failed_items > 0:
            batch.status = BatchStatus.partial_failed
        else:
            batch.status = BatchStatus.done
        batch.finished_at = datetime.now(timezone.utc)
        return batch


def _normalize_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)

