from __future__ import annotations

import logging
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.ml.embedding import EMBEDDING_MODEL_VERSION
from backend.app.models.library_classification import (
    LibraryClassificationFeedback,
    LibraryClassificationFeedbackAction,
)
from backend.app.models.media import Media
from backend.app.models.relations import MediaEntityType
from backend.app.schemas import BulkResult, LibraryClassificationFeedbackCreate

from .models import (
    CharacterFeedbackStats,
    normalize_entity_name,
    unique_clean_names,
)

logger = logging.getLogger(__name__)


async def load_character_feedback_stats(
    db: AsyncSession,
) -> dict[tuple[str, ...], CharacterFeedbackStats]:
    rows = (
        await db.execute(
            select(
                LibraryClassificationFeedback.suggested_name,
                LibraryClassificationFeedback.action,
                func.count(LibraryClassificationFeedback.id).label("feedback_count"),
            )
            .where(
                LibraryClassificationFeedback.entity_type
                == MediaEntityType.character.value,
                LibraryClassificationFeedback.model_version == EMBEDDING_MODEL_VERSION,
                LibraryClassificationFeedback.action.in_(
                    [
                        LibraryClassificationFeedbackAction.accepted,
                        LibraryClassificationFeedbackAction.rejected,
                    ]
                ),
            )
            .group_by(
                LibraryClassificationFeedback.suggested_name,
                LibraryClassificationFeedback.action,
            )
        )
    ).all()
    stats_by_signature: dict[tuple[str, ...], CharacterFeedbackStats] = {}
    for row in rows:
        name = getattr(row, "suggested_name", None)
        action = getattr(row, "action", None)
        count = int(getattr(row, "feedback_count", 0) or 0)
        normalized_name = normalize_entity_name(str(name or ""))
        if not normalized_name or count <= 0:
            continue
        stats = stats_by_signature.setdefault(
            (normalized_name,), CharacterFeedbackStats()
        )
        action_value = (
            action.value
            if isinstance(action, LibraryClassificationFeedbackAction)
            else str(action)
        )
        if action_value == LibraryClassificationFeedbackAction.accepted.value:
            stats.accepted += count
        elif action_value == LibraryClassificationFeedbackAction.rejected.value:
            stats.rejected += count
    return stats_by_signature


def apply_character_feedback_adjustment(
    score: float,
    normalized_signature: tuple[str, ...],
    feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None,
) -> float:
    if not feedback_stats:
        return score
    adjustments = [
        stats.adjustment
        for name_key in normalized_signature
        if (stats := feedback_stats.get((name_key,))) is not None
    ]
    if not adjustments:
        return score
    return max(0.0, score + (sum(adjustments) / len(adjustments)))


def has_positive_auto_apply_history(
    normalized_signature: tuple[str, ...],
    feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None,
) -> bool:
    if not feedback_stats:
        return False
    return any(
        stats.has_positive_auto_apply_history
        for name_key in normalized_signature
        if (stats := feedback_stats.get((name_key,))) is not None
    )


async def rejected_suggestion_keys(
    db: AsyncSession, *, media_id: uuid.UUID, entity_type: MediaEntityType
) -> set[tuple[str, ...]]:
    rows = (
        await db.execute(
            select(
                LibraryClassificationFeedback.suggested_name,
                LibraryClassificationFeedback.suggested_entity_id,
            ).where(
                LibraryClassificationFeedback.media_id == media_id,
                LibraryClassificationFeedback.entity_type == entity_type.value,
                LibraryClassificationFeedback.action
                == LibraryClassificationFeedbackAction.rejected,
            )
        )
    ).all()
    return {
        (normalize_entity_name(row.suggested_name),)
        for row in rows
        if hasattr(row, "suggested_name")
        if normalize_entity_name(row.suggested_name)
    }


async def rejected_suggestion_keys_for_media(
    db: AsyncSession, *, media_ids: list[uuid.UUID], entity_type: MediaEntityType
) -> dict[uuid.UUID, set[tuple[str, ...]]]:
    if not media_ids:
        return {}
    rows = (
        await db.execute(
            select(
                LibraryClassificationFeedback.media_id,
                LibraryClassificationFeedback.suggested_name,
                LibraryClassificationFeedback.suggested_entity_id,
            ).where(
                LibraryClassificationFeedback.media_id.in_(media_ids),
                LibraryClassificationFeedback.entity_type == entity_type.value,
                LibraryClassificationFeedback.action
                == LibraryClassificationFeedbackAction.rejected,
            )
        )
    ).all()
    rejected_by_media_id: dict[uuid.UUID, set[tuple[str, ...]]] = {}
    for row in rows:
        media_id = getattr(row, "media_id", None)
        normalized_name = normalize_entity_name(getattr(row, "suggested_name", None))
        if isinstance(media_id, uuid.UUID) and normalized_name:
            rejected_by_media_id.setdefault(media_id, set()).add((normalized_name,))
    return rejected_by_media_id


async def record_internal_feedback(
    db: AsyncSession,
    *,
    media_id: uuid.UUID,
    entity_type: MediaEntityType,
    names: list[str],
    action: LibraryClassificationFeedbackAction,
    source: str | None,
    similarity: float | None,
    explanation: str | None,
) -> None:
    for name in unique_clean_names(names):
        db.add(
            LibraryClassificationFeedback(
                media_id=media_id,
                entity_type=entity_type.value,
                suggested_entity_id=None,
                suggested_name=name,
                series_name=None,
                model_version=EMBEDDING_MODEL_VERSION,
                action=action,
                source=source,
                similarity=similarity,
                explanation=explanation,
            )
        )
    logger.info(
        "Library classification feedback recorded user_id=%s media_id=%s entity_type=%s action=%s names=%s source=%s similarity=%s",
        None,
        media_id,
        entity_type.value,
        action.value,
        names,
        source,
        similarity,
    )


async def record_feedback(
    db: AsyncSession, payload: LibraryClassificationFeedbackCreate
) -> LibraryClassificationFeedback | None:
    media = await db.get(Media, payload.media_id)
    if media is None or media.deleted_at is not None:
        return None
    action = LibraryClassificationFeedbackAction(payload.action)
    feedback = LibraryClassificationFeedback(
        media_id=payload.media_id,
        entity_type=payload.entity_type.value,
        suggested_entity_id=payload.suggested_entity_id,
        suggested_name=payload.suggested_name.strip(),
        series_name=payload.series_name.strip() if payload.series_name else None,
        model_version=payload.model_version or EMBEDDING_MODEL_VERSION,
        action=action,
        source=payload.source,
        similarity=payload.similarity,
        explanation=payload.explanation,
    )
    db.add(feedback)
    await db.commit()
    await db.refresh(feedback)
    logger.info(
        "Library classification feedback submitted user_id=%s media_id=%s entity_type=%s action=%s suggested_name=%s source=%s similarity=%s",
        None,
        payload.media_id,
        payload.entity_type.value,
        action.value,
        feedback.suggested_name,
        feedback.source,
        feedback.similarity,
    )
    return feedback


async def record_feedback_bulk(
    db: AsyncSession, payloads: list[LibraryClassificationFeedbackCreate]
) -> BulkResult:
    if not payloads:
        return BulkResult(processed=0, skipped=0)
    media_ids = list({payload.media_id for payload in payloads})
    rows = (
        await db.execute(
            select(Media.id).where(
                Media.id.in_(media_ids), Media.deleted_at.is_(None)
            )
        )
    ).all()
    allowed_ids: set[uuid.UUID] = set()
    for row in rows:
        row_id = getattr(row, "id", None)
        if row_id is None:
            try:
                row_id = row[0]
            except (IndexError, TypeError):
                row_id = None
        if isinstance(row_id, uuid.UUID):
            allowed_ids.add(row_id)
    processed = 0
    skipped = 0
    for payload in payloads:
        if payload.media_id not in allowed_ids:
            skipped += 1
            continue
        db.add(
            LibraryClassificationFeedback(
                media_id=payload.media_id,
                entity_type=payload.entity_type.value,
                suggested_entity_id=payload.suggested_entity_id,
                suggested_name=payload.suggested_name.strip(),
                series_name=payload.series_name.strip()
                if payload.series_name
                else None,
                model_version=payload.model_version or EMBEDDING_MODEL_VERSION,
                action=LibraryClassificationFeedbackAction(payload.action),
                source=payload.source,
                similarity=payload.similarity,
                explanation=payload.explanation,
            )
        )
        processed += 1
    if processed:
        await db.commit()
    return BulkResult(processed=processed, skipped=skipped)
