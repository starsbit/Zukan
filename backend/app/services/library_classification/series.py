from __future__ import annotations

from collections import defaultdict
import logging
import time
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.app.config import settings
from backend.app.models.media import Media, TaggingStatus
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.schemas import ImportBatchRecommendationSuggestionRead

from .models import (
    MAX_SUGGESTIONS,
    elapsed_ms,
    trusted_entity_sql_filter,
    unique_clean_names,
)

logger = logging.getLogger(__name__)


def empty_series_decision(reason: str) -> dict[str, Any]:
    return {
        "auto_names": [],
        "confidence": None,
        "suggestions": [],
        "metadata": {"reason": reason},
    }


def series_decision_from_ranked(
    normalized_character_names: list[str],
    ranked: list[tuple[str, int]],
) -> dict[str, Any]:
    if not ranked:
        return empty_series_decision("no_character_series_matches")

    max_count = ranked[0][1] or 1
    suggestions = [
        ImportBatchRecommendationSuggestionRead(
            name=name,
            confidence=round(count / max_count, 3),
        )
        for name, count in ranked[:MAX_SUGGESTIONS]
    ]

    _, top_count = ranked[0]
    runner_up_count = ranked[1][1] if len(ranked) > 1 else 0
    total_count = sum(count for _, count in ranked) or 1
    top_confidence = top_count / total_count
    runner_up_confidence = runner_up_count / total_count if runner_up_count else 0.0
    margin = top_confidence - runner_up_confidence
    auto_allowed = (
        top_confidence >= settings.library_classification_auto_min_similarity
        and top_count >= settings.library_classification_auto_min_support
        and margin >= settings.library_classification_auto_min_margin
    )
    return {
        "auto_names": [ranked[0][0]] if auto_allowed else [],
        "confidence": round(top_confidence, 3) if auto_allowed else None,
        "suggestions": suggestions,
        "metadata": {
            "reason": (
                "character_inference_auto_apply"
                if auto_allowed
                else "character_inference_suggest_only"
            ),
            "character_names": normalized_character_names,
            "top_support": top_count,
            "runner_up_support": runner_up_count,
            "top_similarity": round(top_confidence, 3),
            "margin": round(margin, 3),
            "observed_series_count": len(ranked),
        },
    }


async def infer_series_from_characters(
    db: AsyncSession,
    *,
    target_media_id: uuid.UUID,
    character_names: list[str],
) -> dict[str, Any]:
    normalized_character_names = unique_clean_names(character_names)
    if not normalized_character_names:
        return empty_series_decision("no_character_context")
    character_model = aliased(MediaEntity)
    series_model = aliased(MediaEntity)
    count_expr = func.count(series_model.media_id.distinct())
    stmt = (
        select(series_model.name.label("name"), count_expr.label("media_count"))
        .join(character_model, character_model.media_id == series_model.media_id)
        .join(Media, Media.id == series_model.media_id)
        .where(
            series_model.entity_type == MediaEntityType.series,
            character_model.entity_type == MediaEntityType.character,
            character_model.name.in_(normalized_character_names),
            trusted_entity_sql_filter(character_model),
            trusted_entity_sql_filter(series_model),
            series_model.name != "",
            Media.deleted_at.is_(None),
            Media.tagging_status == TaggingStatus.DONE,
            Media.id != target_media_id,
        )
        .group_by(series_model.name)
        .order_by(count_expr.desc(), series_model.name.asc())
        .limit(MAX_SUGGESTIONS + 1)
    )
    rows = (await db.execute(stmt)).all()
    ranked = [
        (row.name.strip(), int(row.media_count or 0))
        for row in rows
        if row.name and row.name.strip() and (int(row.media_count or 0) > 0)
    ]
    ranked.sort(key=lambda item: (-item[1], item[0].casefold()))
    return series_decision_from_ranked(normalized_character_names, ranked)


async def infer_series_from_character_contexts(
    db: AsyncSession,
    *,
    target_character_names: dict[uuid.UUID, list[str]],
) -> dict[uuid.UUID, dict[str, Any]]:
    started_at = time.perf_counter()
    normalized_by_media_id = {
        media_id: unique_clean_names(names)
        for media_id, names in target_character_names.items()
    }
    all_character_names = sorted(
        {name for names in normalized_by_media_id.values() for name in names},
        key=str.casefold,
    )
    decisions = {
        media_id: empty_series_decision("no_character_context")
        for media_id, names in normalized_by_media_id.items()
        if not names
    }
    if not all_character_names:
        logger.info(
            "Library classification batch series inference skipped user_id=%s targets=%d reason=no_character_context elapsed_ms=%.1f",
            None,
            len(target_character_names),
            elapsed_ms(started_at),
        )
        return decisions
    target_media_ids = list(normalized_by_media_id)
    character_model = aliased(MediaEntity)
    series_model = aliased(MediaEntity)
    count_expr = func.count(series_model.media_id.distinct())
    stmt = (
        select(
            character_model.name.label("character_name"),
            series_model.name.label("series_name"),
            count_expr.label("media_count"),
        )
        .join(character_model, character_model.media_id == series_model.media_id)
        .join(Media, Media.id == series_model.media_id)
        .where(
            series_model.entity_type == MediaEntityType.series,
            character_model.entity_type == MediaEntityType.character,
            character_model.name.in_(all_character_names),
            trusted_entity_sql_filter(character_model),
            trusted_entity_sql_filter(series_model),
            series_model.name != "",
            Media.deleted_at.is_(None),
            Media.tagging_status == TaggingStatus.DONE,
            Media.id.not_in(target_media_ids),
        )
        .group_by(character_model.name, series_model.name)
    )
    rows = (await db.execute(stmt)).all()
    rows_by_character: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for row in rows:
        character_name = str(getattr(row, "character_name", "") or "").strip()
        series_name = str(getattr(row, "series_name", "") or "").strip()
        media_count = int(getattr(row, "media_count", 0) or 0)
        if character_name and series_name and (media_count > 0):
            rows_by_character[character_name].append((series_name, media_count))
    for media_id, character_names in normalized_by_media_id.items():
        if not character_names:
            continue
        series_counts: dict[str, int] = defaultdict(int)
        for character_name in character_names:
            for series_name, media_count in rows_by_character.get(character_name, []):
                series_counts[series_name] += media_count
        ranked = sorted(
            series_counts.items(), key=lambda item: (-item[1], item[0].casefold())
        )
        decisions[media_id] = series_decision_from_ranked(character_names, ranked)
    suggestion_count = sum(
        (len(decision.get("suggestions", [])) for decision in decisions.values())
    )
    auto_apply_count = sum(
        (1 for decision in decisions.values() if decision.get("auto_names"))
    )
    logger.info(
        "Library classification batch series inference finished user_id=%s targets=%d unique_characters=%d library_rows=%d suggestions=%d auto_candidates=%d elapsed_ms=%.1f",
        None,
        len(target_character_names),
        len(all_character_names),
        len(rows),
        suggestion_count,
        auto_apply_count,
        elapsed_ms(started_at),
    )
    return decisions
