"""Slow background backfills that walk the whole library.

* fingerprint backfill: computes the perceptual hash (``media.phash``) used to
  find look-alikes, from the small WebP preview when there is one.
* OCR refresh: re-reads media whose OCR text came from an older OCR pipeline
  (``media.ocr_version`` != ``OCR_VERSION``), one item at a time.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from typing import Any

from PIL import Image as PILImage
from sqlalchemy import or_, select

from backend.app.config import settings
from backend.app.database import AsyncSessionLocal
from backend.app.ml.ocr import OCR_VERSION, ocr_backend
from backend.app.models.media import Media, MediaType, ProcessingStatus, TaggingStatus
from backend.app.services.storage_gate import storage_gate
from backend.app.storage.filesystem import StorageUnavailable
from backend.app.storage.io import run_storage_io
from backend.app.utils.fingerprint import compute_phash
from backend.app.utils.library_paths import resolve_media_path
from backend.app.utils.memory import release_freed_memory

logger = logging.getLogger("backend.app")


def _fingerprint_source(media: Media):
    """Pick the cheapest readable image for hashing: preview, poster, original."""
    candidates = [media.preview_path, media.poster_path]
    media_type = getattr(media.media_type, "value", media.media_type)
    if media_type != MediaType.VIDEO.value:
        candidates.append(media.filepath)
    for candidate in candidates:
        if not candidate:
            continue
        try:
            path = resolve_media_path(candidate)
        except StorageUnavailable:
            raise
        except (OSError, ValueError):
            continue
        if path.is_file():
            return path
    return None


def compute_media_phash(media: Media) -> str | None:
    path = _fingerprint_source(media)
    if path is None:
        return None
    try:
        with PILImage.open(path) as image:
            image.seek(0)
            return compute_phash(image)
    except StorageUnavailable:
        raise
    except (OSError, ValueError, SyntaxError):
        return None


async def run_fingerprint_backfill_batch(
    failed_ids: set[uuid.UUID],
    *,
    batch_size: int = 25,
    session_local: Callable[[], Any] | None = None,
) -> tuple[int, int]:
    session_local = session_local or AsyncSessionLocal
    async with session_local() as db:
        stmt = (
            select(Media)
            .where(
                Media.deleted_at.is_(None),
                Media.file_status == "available",
                Media.phash.is_(None),
                or_(
                    Media.preview_path.is_not(None),
                    Media.thumbnail_status == ProcessingStatus.DONE,
                ),
            )
            .order_by(Media.uploaded_at.desc(), Media.id.asc())
        )
        if failed_ids:
            stmt = stmt.where(Media.id.notin_(failed_ids))
        rows = list((await db.execute(stmt.limit(batch_size))).scalars().all())
        if not rows:
            return 0, 0
        processed = 0
        async with storage_gate.operation(writer=False, wait_for_storage=False):
            for media in rows:
                value = await run_storage_io(compute_media_phash, media)
                if value is None:
                    failed_ids.add(media.id)
                    continue
                media.phash = value
                processed += 1
        await db.commit()
    release_freed_memory()
    return len(rows), processed


async def fingerprint_backfill_worker(
    interval_seconds: float = 60.0,
    batch_delay_seconds: float = 1.0,
    batch_size: int = 25,
) -> None:
    failed_ids: set[uuid.UUID] = set()
    while True:
        try:
            fetched, processed = await run_fingerprint_backfill_batch(
                failed_ids, batch_size=batch_size
            )
            if processed:
                logger.info("Fingerprint backfill processed=%s", processed)
            if fetched >= batch_size:
                await asyncio.sleep(batch_delay_seconds)
                continue
            await asyncio.sleep(interval_seconds)
        except StorageUnavailable:
            logger.warning("Fingerprint backfill deferred; library storage unavailable")
            await asyncio.sleep(15.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Fingerprint backfill run failed")
            await asyncio.sleep(interval_seconds)


def _ocr_refresh_candidates_stmt():
    return (
        select(Media.id)
        .where(
            Media.deleted_at.is_(None),
            Media.file_status == "available",
            Media.tagging_status == TaggingStatus.DONE,
            or_(Media.ocr_version.is_(None), Media.ocr_version != OCR_VERSION),
        )
        .order_by(Media.uploaded_at.desc(), Media.id.asc())
    )


async def run_ocr_refresh_item(
    failed_ids: set[uuid.UUID],
    *,
    ocr_model: Any = None,
    session_local: Callable[[], Any] | None = None,
) -> bool:
    """Re-read one media's OCR text. Returns False when nothing is left to do."""
    session_local = session_local or AsyncSessionLocal
    ocr_model = ocr_model or ocr_backend
    async with session_local() as db:
        stmt = _ocr_refresh_candidates_stmt()
        if failed_ids:
            stmt = stmt.where(Media.id.notin_(failed_ids))
        media_id = (await db.execute(stmt.limit(1))).scalar_one_or_none()
        if media_id is None:
            return False
        media = await db.get(Media, media_id)
        if media is None:
            return True
        async with storage_gate.operation(writer=False, wait_for_storage=False):
            try:
                text = await ocr_model.extract_text(media.filepath, media.media_type)
            except StorageUnavailable:
                raise
            except Exception as exc:
                logger.warning("OCR refresh failed media_id=%s error=%s", media_id, exc)
                failed_ids.add(media_id)
                return True
        media.ocr_text = text
        media.ocr_version = OCR_VERSION
        await db.commit()
    release_freed_memory()
    return True


async def ocr_refresh_worker(
    startup_state: Any,
    idle_seconds: float = 300.0,
) -> None:
    """Walk the library re-running OCR on media from an older OCR pipeline."""
    failed_ids: set[uuid.UUID] = set()
    await startup_state.wait_until_ready()
    while True:
        try:
            if (
                not settings.ocr_enabled
                or not settings.ocr_refresh_enabled
                or getattr(ocr_backend, "_pytesseract", None) is None
            ):
                await asyncio.sleep(idle_seconds)
                continue
            if not await run_ocr_refresh_item(failed_ids):
                await asyncio.sleep(idle_seconds)
                continue
            await asyncio.sleep(max(0.0, float(settings.ocr_refresh_delay_seconds)))
        except StorageUnavailable:
            logger.warning("OCR refresh deferred; library storage unavailable")
            await asyncio.sleep(15.0)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("OCR refresh run failed")
            await asyncio.sleep(60.0)
