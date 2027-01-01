from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.errors.error import AppError
from backend.app.errors.tags import tagging_job_already_queued
from backend.app.ml.ocr import OCR_VERSION, TesseractOCR
from backend.app.models.auth import User
from backend.app.models.background_jobs import BackgroundJobType
from backend.app.services.background_jobs import enqueue_job
from backend.app.services.events import EVENT_MEDIA_UPDATED, publish_event
from backend.app.services.media.query import MediaQueryService
from backend.app.storage.filesystem import current_filesystem
from backend.app.storage.io import run_storage_io
from backend.app.utils.media_common import format_tagging_error

logger = logging.getLogger(__name__)


class MediaProcessingService:
    def __init__(self, db: AsyncSession, query: MediaQueryService) -> None:
        self._db = db
        self._query = query

    async def retag_media(self, media_id: uuid.UUID, user: User) -> int:
        media = await self._query.get_media_for_management(
            media_id, user, trashed=False
        )
        if media.tagging_status in ("pending", "processing"):
            raise AppError(
                status_code=409,
                code=tagging_job_already_queued,
                detail="Tagging job is already queued or running",
            )
        media.tagging_status = "pending"
        media.tagging_error = None
        await enqueue_job(
            self._db,
            BackgroundJobType.TAG_MEDIA,
            entity_id=media_id,
            dedupe_key=f"tag_media:{media_id}",
            priority=10,
        )
        if isinstance(self._db, AsyncSession):
            await self._db.flush()
        await publish_event(
            self._db,
            EVENT_MEDIA_UPDATED,
            {
                "media_id": str(media_id),
                "tagging_status": "pending",
                "version": getattr(media, "version", 1),
            },
        )
        await self._db.commit()
        return 1

    async def bulk_retag_media(self, media_ids: list[uuid.UUID], user: User) -> int:
        rows = await self._query.get_media_by_ids(media_ids)
        queueable = []
        for media in rows:
            if media.deleted_at is not None:
                continue
            if media.tagging_status in ("pending", "processing"):
                continue
            media.tagging_status = "pending"
            media.tagging_error = None
            queueable.append(media)
        if isinstance(self._db, AsyncSession) and queueable:
            await self._db.flush()
        for media in queueable:
            await enqueue_job(
                self._db,
                BackgroundJobType.TAG_MEDIA,
                entity_id=media.id,
                dedupe_key=f"tag_media:{media.id}",
                priority=10,
            )
            await publish_event(
                self._db,
                EVENT_MEDIA_UPDATED,
                {
                    "media_id": str(media.id),
                    "tagging_status": "pending",
                    "version": getattr(media, "version", 1),
                },
            )
        await self._db.commit()
        return len(queueable)

    async def mark_tagging_failure(self, media_id: uuid.UUID, exc: Exception) -> None:
        media = await self._query.get_media_by_id(media_id)
        if media is None:
            return
        media.tagging_status = "failed"
        media.tagging_error = format_tagging_error(exc)
        media.tagging_finished_at = datetime.now(timezone.utc)
        if isinstance(self._db, AsyncSession):
            await self._db.flush()
        await publish_event(
            self._db,
            EVENT_MEDIA_UPDATED,
            {
                "media_id": str(media_id),
                "tagging_status": "failed",
                "version": getattr(media, "version", 1),
            },
        )
        await self._db.commit()

    async def run_ocr_for_media(
        self, media_id: uuid.UUID, ocr_model: TesseractOCR | None
    ) -> None:
        media = await self._query.get_media_by_id(media_id)
        if (
            media is None
            or media.deleted_at is not None
            or (getattr(media, "file_status", None) or "available") != "available"
        ):
            return

        if ocr_model is None:
            media.tagging_status = "done"
            media.tagging_error = None
            if isinstance(self._db, AsyncSession):
                await self._db.flush()
            await publish_event(
                self._db,
                EVENT_MEDIA_UPDATED,
                {
                    "media_id": str(media_id),
                    "tagging_status": "done",
                    "version": getattr(media, "version", 1),
                },
            )
            await self._db.commit()
            return

        try:
            media.ocr_text = await ocr_model.extract_text(
                media.filepath, media.media_type
            )
            media.ocr_version = OCR_VERSION
            media.tagging_status = "done"
            media.tagging_error = None
            if isinstance(self._db, AsyncSession):
                await self._db.flush()
            await publish_event(
                self._db,
                EVENT_MEDIA_UPDATED,
                {
                    "media_id": str(media_id),
                    "tagging_status": "done",
                    "version": getattr(media, "version", 1),
                },
            )
            await self._db.commit()
        except Exception as exc:
            if settings.library_paths_relative:
                await run_storage_io(current_filesystem().snapshot)
            # OCR is best-effort and should not fail the upload/tag pipeline.
            media.ocr_text = None
            media.tagging_status = "done"
            media.tagging_error = None
            if isinstance(self._db, AsyncSession):
                await self._db.flush()
            await publish_event(
                self._db,
                EVENT_MEDIA_UPDATED,
                {
                    "media_id": str(media_id),
                    "tagging_status": "done",
                    "version": getattr(media, "version", 1),
                },
            )
            await self._db.commit()
            logger.warning("OCR failed for media_id=%s error=%s", media_id, exc)
