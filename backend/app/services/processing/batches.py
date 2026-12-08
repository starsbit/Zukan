from __future__ import annotations

from datetime import datetime, timezone
import logging
import time
import uuid
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.errors.error import AppError
from backend.app.models.auth import User
from backend.app.models.media import Media, TaggingStatus
from backend.app.models.processing import (
    BatchStatus,
    ImportBatch,
    ImportBatchItem,
    ItemStatus,
    ProcessingStep,
)
from backend.app.models.relations import MediaEntityType
from backend.app.models.tags import MediaTag
from backend.app.repositories.media_interactions import UserFavoriteRepository
from backend.app.repositories.processing import (
    ImportBatchItemRepository,
    ImportBatchRepository,
)
from backend.app.schemas import (
    ImportBatchItemListResponse,
    ImportBatchListResponse,
    ImportBatchRecommendationSuggestionRead,
    ImportBatchReviewItemRead,
    ImportBatchReviewSummaryResponse,
)
from backend.app.utils.media_projections import build_media_read
from backend.app.utils.pagination import (
    apply_cursor_where_expr,
    decode_cursor_typed,
    encode_cursor,
)

logger = logging.getLogger(__name__)


def elapsed_ms(started_at: float) -> float:
    return (time.perf_counter() - started_at) * 1000


async def list_batches(
    db: AsyncSession, *, after: str | None = None, page_size: int = 20
) -> ImportBatchListResponse:
    repo = ImportBatchRepository(db)
    total = await repo.count_for_user()
    stmt = select(ImportBatch)
    if after:
        decoded = decode_cursor_typed(after, "datetime")
        if decoded is not None:
            cursor_val, cursor_id = decoded
            stmt = apply_cursor_where_expr(
                stmt,
                sort_expr=ImportBatch.created_at,
                id_expr=ImportBatch.id,
                sort_order="desc",
                cursor_val=cursor_val,
                cursor_id=cursor_id,
            )
    rows = (
        (
            await db.execute(
                stmt.order_by(
                    ImportBatch.created_at.desc(), ImportBatch.id.desc()
                ).limit(page_size + 1)
            )
        )
        .scalars()
        .all()
    )
    has_more = len(rows) > page_size
    rows = rows[:page_size]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.created_at, last.id)
    return ImportBatchListResponse(
        total=total,
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        items=list(rows),
    )


async def get_batch_for_user(db: AsyncSession, batch_id: uuid.UUID) -> ImportBatch:
    batch = await ImportBatchRepository(db).get_by_id_for_user(batch_id)
    if batch is None:
        raise AppError(
            status_code=404, code="batch_not_found", detail="Batch not found"
        )
    return batch


async def list_batch_items(
    db: AsyncSession,
    batch_id: uuid.UUID,
    *,
    after: str | None = None,
    page_size: int = 50,
) -> ImportBatchItemListResponse:
    total = await ImportBatchItemRepository(db).count_for_batch(batch_id)
    stmt = select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
    if after:
        decoded = decode_cursor_typed(after, "datetime")
        if decoded is not None:
            cursor_val, cursor_id = decoded
            stmt = apply_cursor_where_expr(
                stmt,
                sort_expr=ImportBatchItem.updated_at,
                id_expr=ImportBatchItem.id,
                sort_order="desc",
                cursor_val=cursor_val,
                cursor_id=cursor_id,
            )
    rows = (
        (
            await db.execute(
                stmt.order_by(
                    ImportBatchItem.updated_at.desc(), ImportBatchItem.id.desc()
                ).limit(page_size + 1)
            )
        )
        .scalars()
        .all()
    )
    has_more = len(rows) > page_size
    rows = rows[:page_size]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.updated_at, last.id)
    return ImportBatchItemListResponse(
        total=total,
        next_cursor=next_cursor,
        has_more=has_more,
        page_size=page_size,
        items=list(rows),
    )


async def get_review_summary(db: AsyncSession) -> ImportBatchReviewSummaryResponse:
    rows = await ImportBatchItemRepository(db).list_review_summary_for_user()
    unresolved_count = sum((unresolved for _, _, unresolved in rows))
    review_batch_ids = [batch_id for batch_id, _, _ in rows]
    latest_batch_id: uuid.UUID | None = None
    latest_batch_created_at: datetime | None = None
    if rows:
        latest_batch_id, latest_batch_created_at, _ = rows[0]
    return ImportBatchReviewSummaryResponse(
        unresolved_count=unresolved_count,
        review_batch_ids=review_batch_ids,
        latest_batch_id=latest_batch_id,
        latest_batch_created_at=latest_batch_created_at,
    )


def cached_review_suggestions(
    raw: object,
) -> list[ImportBatchRecommendationSuggestionRead]:
    if not isinstance(raw, list):
        return []
    suggestions: list[ImportBatchRecommendationSuggestionRead] = []
    for entry in raw:
        try:
            suggestions.append(
                ImportBatchRecommendationSuggestionRead.model_validate(entry)
            )
        except Exception:
            logger.warning("Skipping invalid cached review suggestion entry=%r", entry)
    return suggestions


async def build_review_items_from_candidates(
    db: AsyncSession,
    candidates: list[ImportBatchItem],
    *,
    include_suggestions: bool = False,
) -> tuple[list[ImportBatchReviewItemRead], list[ImportBatchItem]]:
    started_at = time.perf_counter()
    media_ids = [item.media.id for item in candidates if item.media is not None]
    favorite_repo = UserFavoriteRepository(db)
    favorited = await favorite_repo.get_favorited_ids(media_ids)
    items: list[ImportBatchReviewItemRead] = []
    review_candidates: list[ImportBatchItem] = []
    for item in candidates:
        media = item.media
        if (
            media is None
            or media.deleted_at is not None
            or media.tagging_status != TaggingStatus.DONE
        ):
            continue
        if media.metadata_review_dismissed:
            continue
        has_character = any(
            (
                entity.entity_type == MediaEntityType.character
                and entity.name.strip()
                for entity in media.entities
            )
        )
        has_series = any(
            (
                entity.entity_type == MediaEntityType.series and entity.name.strip()
                for entity in media.entities
            )
        )
        if has_character and has_series:
            continue
        suggested_characters: list[ImportBatchRecommendationSuggestionRead] = []
        suggested_series: list[ImportBatchRecommendationSuggestionRead] = []
        if include_suggestions:
            suggested_characters = cached_review_suggestions(
                media.review_suggested_characters
            )
            suggested_series = cached_review_suggestions(
                media.review_suggested_series
            )
        items.append(
            ImportBatchReviewItemRead(
                batch_item_id=item.id,
                media=build_media_read(media, media.id in favorited),
                entities=[
                    {
                        "id": entity.id,
                        "entity_type": entity.entity_type,
                        "entity_id": entity.entity_id,
                        "name": entity.name,
                        "role": entity.role,
                        "source": entity.source,
                        "confidence": entity.confidence,
                    }
                    for entity in media.entities
                ],
                source_filename=item.source_filename,
                missing_character=not has_character,
                missing_series=not has_series,
                suggested_characters=suggested_characters,
                suggested_series=suggested_series,
            )
        )
        review_candidates.append(item)
    logger.info(
        "Built review items user_id=%s raw_candidates=%d active_media=%d review_items=%d include_suggestions=%s elapsed_ms=%.1f",
        None,
        len(candidates),
        len(media_ids),
        len(items),
        include_suggestions,
        elapsed_ms(started_at),
    )
    return (items, review_candidates)


async def is_library_classification_enabled(db: AsyncSession) -> bool:
    user = await db.scalar(select(User))
    return isinstance(user, User) and bool(user.library_classification_enabled)


async def load_review_media(db: AsyncSession, media_id: uuid.UUID) -> Media | None:
    return (
        await db.execute(
            select(Media)
            .options(
                selectinload(Media.entities),
                selectinload(Media.media_tags).selectinload(MediaTag.tag),
            )
            .where(Media.id == media_id)
        )
    ).scalar_one_or_none()


def media_needs_missing_name_review(media: Media) -> bool:
    if media.deleted_at is not None or media.tagging_status != TaggingStatus.DONE:
        return False
    if media.metadata_review_dismissed:
        return False
    has_character = any(
        entity.entity_type == MediaEntityType.character and entity.name.strip()
        for entity in media.entities
    )
    has_series = any(
        entity.entity_type == MediaEntityType.series and entity.name.strip()
        for entity in media.entities
    )
    return not (has_character and has_series)


def store_review_suggestions_from_result(media: Media, result: Any) -> None:
    now = datetime.now(timezone.utc)
    if not media_needs_missing_name_review(media):
        media.review_suggested_characters = None
        media.review_suggested_series = None
        media.review_suggestions_computed_at = now
        return

    suggestions = getattr(result, "suggestions", {}) or {}
    has_character = any(
        entity.entity_type == MediaEntityType.character and entity.name.strip()
        for entity in media.entities
    )
    has_series = any(
        entity.entity_type == MediaEntityType.series and entity.name.strip()
        for entity in media.entities
    )
    suggested_characters = (
        [] if has_character else suggestions.get(MediaEntityType.character, [])
    )
    suggested_series = [] if has_series else suggestions.get(MediaEntityType.series, [])
    media.review_suggested_characters = [
        suggestion.model_dump(mode="json") for suggestion in suggested_characters
    ]
    media.review_suggested_series = [
        suggestion.model_dump(mode="json") for suggestion in suggested_series
    ]
    media.review_suggestions_computed_at = now


async def invalidate_recommendation_groups_for_media(
    db: AsyncSession, media_id: uuid.UUID
) -> None:
    batch_ids = select(ImportBatchItem.batch_id).where(
        ImportBatchItem.media_id == media_id
    )
    await db.execute(
        update(ImportBatch)
        .where(ImportBatch.id.in_(batch_ids))
        .values(recommendation_groups=None, recommendations_computed_at=None)
    )


async def merged_review_batch_needs_refresh(
    db: AsyncSession,
    merged_batch: ImportBatch,
    deduped_candidates: list[ImportBatchItem],
) -> bool:
    current_media_ids = {
        candidate.media.id
        for candidate in deduped_candidates
        if candidate.media is not None
    }
    existing_media_ids = [
        media_id
        for media_id in (
            await db.execute(
                select(ImportBatchItem.media_id)
                .where(
                    ImportBatchItem.batch_id == merged_batch.id,
                    ImportBatchItem.media_id.is_not(None),
                )
                .order_by(
                    ImportBatchItem.updated_at.desc(), ImportBatchItem.id.desc()
                )
            )
        )
        .scalars()
        .all()
        if media_id is not None
    ]
    return set(existing_media_ids) != current_media_ids


async def refresh_merged_review_batch(
    db: AsyncSession,
    merged_batch: ImportBatch,
    deduped_candidates: list[ImportBatchItem],
) -> None:
    await db.execute(
        delete(ImportBatchItem).where(ImportBatchItem.batch_id == merged_batch.id)
    )
    for candidate in deduped_candidates:
        db.add(
            ImportBatchItem(
                batch_id=merged_batch.id,
                media_id=candidate.media_id,
                source_filename=candidate.source_filename,
                status=ItemStatus.done,
                step=ProcessingStep.tag,
                progress_percent=100,
            )
        )
    now = datetime.now(timezone.utc)
    merged_batch.status = BatchStatus.done
    merged_batch.total_items = len(deduped_candidates)
    merged_batch.queued_items = 0
    merged_batch.processing_items = 0
    merged_batch.done_items = len(deduped_candidates)
    merged_batch.failed_items = 0
    merged_batch.started_at = now
    merged_batch.finished_at = now
    merged_batch.last_heartbeat_at = now
    merged_batch.error_summary = None
    merged_batch.recommendation_groups = None
    merged_batch.recommendations_computed_at = None
    await db.commit()
