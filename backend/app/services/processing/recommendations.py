from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Coroutine
from itertools import combinations
import logging
import re
import time
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from backend.app.models.media import Media
from backend.app.models.processing import ImportBatchItem
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.models.tags import MediaTag
from backend.app.schemas import (
    ImportBatchRecommendationGroupRead,
    ImportBatchRecommendationSignalRead,
    ImportBatchRecommendationSuggestionRead,
    ImportBatchReviewItemRead,
)
from backend.app.services.library_matching import MediaSimilarityMatcher

from .batches import elapsed_ms

TOKEN_RE = re.compile("[a-z0-9]+")
MAX_GROUP_SUGGESTIONS = 3
TAG_SIMILARITY_THRESHOLD = 0.34
PAIR_SCORE_THRESHOLD = 0.36
logger = logging.getLogger(__name__)
SuggestionSource = Coroutine[Any, Any, list[ImportBatchRecommendationSuggestionRead]]


async def _resolved(
    value: list[ImportBatchRecommendationSuggestionRead],
) -> list[ImportBatchRecommendationSuggestionRead]:
    return value


def result_rows(result: Any) -> list[Any]:
    if result is None:
        return []
    all_rows = getattr(result, "all", None)
    if callable(all_rows):
        return list(all_rows())
    return []


def merge_suggestions(
    primary: list[ImportBatchRecommendationSuggestionRead],
    secondary: list[ImportBatchRecommendationSuggestionRead],
) -> list[ImportBatchRecommendationSuggestionRead]:
    if not secondary:
        return primary[:MAX_GROUP_SUGGESTIONS]
    if not primary:
        return secondary[:MAX_GROUP_SUGGESTIONS]

    merged_scores: dict[str, float] = {}
    order: dict[str, int] = {}
    for index, suggestion in enumerate(primary):
        merged_scores[suggestion.name] = suggestion.confidence
        order.setdefault(suggestion.name, index)
    primary_count = len(order)
    for index, suggestion in enumerate(secondary):
        merged_scores[suggestion.name] = max(
            merged_scores.get(suggestion.name, 0.0), suggestion.confidence * 0.92
        )
        order.setdefault(suggestion.name, primary_count + index)

    sorted_scores = sorted(
        merged_scores.items(),
        key=lambda item: (-item[1], order.get(item[0], primary_count), item[0].casefold()),
    )
    return [
        ImportBatchRecommendationSuggestionRead(name=name, confidence=round(score, 3))
        for name, score in sorted_scores[:MAX_GROUP_SUGGESTIONS]
    ]


def build_named_suggestions(
    names: list[str],
) -> list[ImportBatchRecommendationSuggestionRead]:
    if not names:
        return []
    limited = names[:MAX_GROUP_SUGGESTIONS]
    total = len(limited)
    return [
        ImportBatchRecommendationSuggestionRead(
            name=name,
            confidence=(
                round(max(0.55, 1.0 - (index * 0.12)), 3) if total > 1 else 1.0
            ),
        )
        for index, name in enumerate(limited)
    ]


def best_suggested_entity_name(
    suggestions: list[ImportBatchRecommendationSuggestionRead],
    *,
    min_confidence: float = 0.5,
) -> str | None:
    best: ImportBatchRecommendationSuggestionRead | None = None
    for suggestion in suggestions:
        if not suggestion.name.strip():
            continue
        confidence = suggestion.confidence or 0.0
        if confidence < min_confidence:
            continue
        if best is None or confidence > (best.confidence or 0.0):
            best = suggestion
    return best.name.strip() if best is not None else None


async def collect_suggestions(
    sources: list[SuggestionSource],
) -> list[ImportBatchRecommendationSuggestionRead]:
    results: list[ImportBatchRecommendationSuggestionRead] = []
    for source in sources:
        if len(results) >= MAX_GROUP_SUGGESTIONS:
            source.close()
            continue
        results = merge_suggestions(results, await source)
    return results


async def infer_entity_suggestions_from_library(
    db: AsyncSession,
    similarity: MediaSimilarityMatcher,
    candidates: list[ImportBatchItem],
    entity_type: MediaEntityType,
) -> list[ImportBatchRecommendationSuggestionRead]:
    shared_tag_weights = similarity.shared_tag_weights(candidates)
    if not shared_tag_weights:
        return []
    current_media_ids = [
        candidate.media.id
        for candidate in candidates
        if candidate.media is not None
    ]
    stmt = (
        select(
            MediaEntity.name.label("name"),
            MediaTag.tag_id.label("tag_id"),
            func.count(Media.id.distinct()).label("media_count"),
        )
        .join(Media, Media.id == MediaEntity.media_id)
        .join(MediaTag, MediaTag.media_id == Media.id)
        .where(
            MediaEntity.entity_type == entity_type,
            MediaEntity.name != "",
            Media.deleted_at.is_(None),
            MediaTag.tag_id.in_(list(shared_tag_weights)),
            Media.id.not_in(current_media_ids),
        )
        .group_by(MediaEntity.name, MediaTag.tag_id)
    )
    rows = result_rows(await db.execute(stmt))
    if not rows:
        return []
    name_scores: dict[str, float] = defaultdict(float)
    for row in rows:
        name = row.name.strip() if row.name else ""
        if not name:
            continue
        tag_weight = shared_tag_weights.get(int(row.tag_id), 0.0)
        media_count = int(row.media_count or 0)
        if tag_weight <= 0 or media_count <= 0:
            continue
        name_scores[name] += tag_weight * media_count
    if not name_scores:
        return []
    sorted_scores = sorted(
        name_scores.items(), key=lambda item: (-item[1], item[0].casefold())
    )
    max_score = sorted_scores[0][1] or 1.0
    return [
        ImportBatchRecommendationSuggestionRead(
            name=name, confidence=round(score / max_score, 3)
        )
        for name, score in sorted_scores[:MAX_GROUP_SUGGESTIONS]
    ]


async def infer_series_suggestions_from_characters(
    db: AsyncSession, character_names: list[str]
) -> list[ImportBatchRecommendationSuggestionRead]:
    if not character_names:
        return []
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
            character_model.name.in_(character_names),
            Media.deleted_at.is_(None),
        )
        .group_by(series_model.name)
        .order_by(count_expr.desc(), series_model.name.asc())
        .limit(MAX_GROUP_SUGGESTIONS)
    )
    rows = result_rows(await db.execute(stmt))
    if not rows:
        return []
    max_count = max((int(row.media_count or 0) for row in rows)) or 1
    return [
        ImportBatchRecommendationSuggestionRead(
            name=row.name,
            confidence=round(int(row.media_count or 0) / max_count, 3),
        )
        for row in rows
        if row.name
    ]


async def build_name_suggestions(
    similarity: MediaSimilarityMatcher,
    candidates: list[ImportBatchItem],
    entity_type: MediaEntityType,
) -> list[ImportBatchRecommendationSuggestionRead]:
    entity_scores: dict[str, float] = defaultdict(float)
    for candidate in candidates:
        for entity in candidate.media.entities:
            if entity.entity_type != entity_type or not entity.name.strip():
                continue
            entity_scores[entity.name.strip()] += entity.confidence or 1.0

    if not entity_scores:
        tag_category = 4 if entity_type == MediaEntityType.character else 3
        for candidate in candidates:
            for _, media_tag, weight in similarity.iter_groupable_tags(
                candidate, include_common=True
            ):
                tag = media_tag.tag
                if tag.category != tag_category:
                    continue
                entity_scores[tag.name.strip()] += weight

    sorted_scores = sorted(
        entity_scores.items(), key=lambda item: (-item[1], item[0].casefold())
    )
    if not sorted_scores:
        return []

    max_score = sorted_scores[0][1] or 1.0
    return [
        ImportBatchRecommendationSuggestionRead(
            name=name,
            confidence=round(score / max_score, 3),
        )
        for name, score in sorted_scores[:MAX_GROUP_SUGGESTIONS]
    ]


def build_shared_signals(
    similarity: MediaSimilarityMatcher, candidates: list[ImportBatchItem]
) -> list[ImportBatchRecommendationSignalRead]:
    tag_scores: dict[str, float] = defaultdict(float)
    phash_counts = Counter(
        candidate.media.phash for candidate in candidates if candidate.media.phash
    )
    entity_counts: Counter[str] = Counter()
    ocr_counts: Counter[str] = Counter()

    for candidate in candidates:
        for tag_name, _, weight in similarity.iter_groupable_tags(
            candidate, include_common=True
        ):
            tag_scores[tag_name] += weight
        for entity in candidate.media.entities:
            if entity.name.strip():
                entity_counts[entity.name.strip()] += 1
        for token in similarity.ocr_tokens(candidate.media.ocr_text):
            ocr_counts[token] += 1

    signals: list[ImportBatchRecommendationSignalRead] = []
    for name, score in sorted(
        tag_scores.items(), key=lambda item: (-item[1], item[0])
    )[:2]:
        signals.append(
            ImportBatchRecommendationSignalRead(
                kind="tag",
                label=name,
                confidence=round(min(score / len(candidates), 1.0), 3),
            )
        )

    shared_phash = next(
        (phash for phash, count in phash_counts.items() if count >= 2), None
    )
    if shared_phash:
        signals.append(
            ImportBatchRecommendationSignalRead(
                kind="visual", label="Visual match", confidence=0.9
            )
        )

    for name, count in entity_counts.most_common(1):
        if count >= 2:
            signals.append(
                ImportBatchRecommendationSignalRead(
                    kind="entity",
                    label=name,
                    confidence=round(count / len(candidates), 3),
                )
            )

    for token, count in ocr_counts.most_common(1):
        if count >= 2:
            signals.append(
                ImportBatchRecommendationSignalRead(
                    kind="ocr",
                    label=token,
                    confidence=round(count / len(candidates), 3),
                )
            )

    return signals[:4]


def candidate_pairs_from_shared_signals(
    similarity: MediaSimilarityMatcher,
    candidates: list[ImportBatchItem],
    batch_tag_counts: Counter[str],
) -> list[tuple[ImportBatchItem, ImportBatchItem]]:
    candidates_by_id = {
        candidate.media.id: candidate
        for candidate in candidates
        if candidate.media is not None
    }
    signal_buckets: dict[tuple[str, str], set[uuid.UUID]] = defaultdict(set)

    for candidate in candidates:
        media = candidate.media
        if media is None:
            continue
        media_id = media.id
        for tag_name in similarity.tag_weight_map(
            candidate, batch_tag_counts, len(candidates)
        ):
            signal_buckets[("tag", tag_name)].add(media_id)
        if media.phash:
            signal_buckets[("phash", str(media.phash))].add(media_id)
        for token in similarity.entity_tokens(media):
            signal_buckets[("entity", token)].add(media_id)
        for token in similarity.ocr_tokens(media.ocr_text):
            signal_buckets[("ocr", token)].add(media_id)

    pair_ids: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for bucket in signal_buckets.values():
        if len(bucket) < 2:
            continue
        ordered_ids = sorted(bucket, key=str)
        for left_id, right_id in combinations(ordered_ids, 2):
            pair_ids.add((left_id, right_id))

    return [
        (candidates_by_id[left_id], candidates_by_id[right_id])
        for left_id, right_id in sorted(
            pair_ids, key=lambda pair: (str(pair[0]), str(pair[1]))
        )
        if left_id in candidates_by_id and right_id in candidates_by_id
    ]


async def build_recommendation_group(
    db: AsyncSession,
    similarity: MediaSimilarityMatcher,
    candidates: list[ImportBatchItem],
    review_item_by_media_id: dict[uuid.UUID, ImportBatchReviewItemRead],
    pair_scores: dict[frozenset[uuid.UUID], float],
    group_index: int,
    *,
    extra_character_suggestions: list[ImportBatchRecommendationSuggestionRead]
    | None = None,
    extra_series_suggestions: list[ImportBatchRecommendationSuggestionRead]
    | None = None,
    confidence_override: float | None = None,
) -> ImportBatchRecommendationGroupRead:
    media_ids = [candidate.media.id for candidate in candidates]
    pair_values = [
        pair_scores[key] for key in pair_scores if key.issubset(set(media_ids))
    ]
    confidence = (
        confidence_override
        if confidence_override is not None
        else round(sum(pair_values) / len(pair_values), 3)
        if pair_values
        else PAIR_SCORE_THRESHOLD
    )
    missing_character_count = sum(
        (
            1
            for media_id in media_ids
            if review_item_by_media_id[media_id].missing_character
        )
    )
    missing_series_count = sum(
        (
            1
            for media_id in media_ids
            if review_item_by_media_id[media_id].missing_series
        )
    )
    character_sources: list[SuggestionSource] = []
    if extra_character_suggestions:
        character_sources.append(_resolved(extra_character_suggestions))
    character_sources.extend(
        [
            build_name_suggestions(similarity, candidates, MediaEntityType.character),
            infer_entity_suggestions_from_library(
                db, similarity, candidates, MediaEntityType.character
            ),
        ]
    )
    suggested_characters = await collect_suggestions(character_sources)
    series_sources: list[SuggestionSource] = []
    if extra_series_suggestions:
        series_sources.append(_resolved(extra_series_suggestions))
    series_sources.extend(
        [
            build_name_suggestions(similarity, candidates, MediaEntityType.series),
            infer_entity_suggestions_from_library(
                db, similarity, candidates, MediaEntityType.series
            ),
            infer_series_suggestions_from_characters(
                db, [s.name for s in suggested_characters]
            ),
        ]
    )
    suggested_series = await collect_suggestions(series_sources)
    shared_signals = build_shared_signals(similarity, candidates)
    return ImportBatchRecommendationGroupRead(
        id=f"batch-group-{group_index + 1}",
        media_ids=media_ids,
        item_count=len(media_ids),
        missing_character_count=missing_character_count,
        missing_series_count=missing_series_count,
        suggested_characters=suggested_characters,
        suggested_series=suggested_series,
        shared_signals=shared_signals,
        confidence=min(confidence, 0.999),
    )


async def build_entity_name_groups(
    db: AsyncSession,
    similarity: MediaSimilarityMatcher,
    candidates: list[ImportBatchItem],
    review_item_by_media_id: dict[uuid.UUID, ImportBatchReviewItemRead],
    group_index_start: int,
) -> tuple[list[ImportBatchRecommendationGroupRead], set[uuid.UUID]]:
    series_buckets: dict[str, list[ImportBatchItem]] = defaultdict(list)
    series_names_by_key: dict[str, str] = {}
    series_character_buckets: dict[tuple[str, str], list[ImportBatchItem]] = (
        defaultdict(list)
    )
    character_names_by_key: dict[tuple[str, str], str] = {}
    character_buckets: dict[str, list[ImportBatchItem]] = defaultdict(list)
    for candidate in candidates:
        review_item = review_item_by_media_id[candidate.media.id]
        if review_item.missing_character and (not review_item.missing_series):
            series_name = next(
                (
                    e.name.strip()
                    for e in candidate.media.entities
                    if e.entity_type == MediaEntityType.series and e.name.strip()
                ),
                None,
            )
            if series_name is not None:
                series_key = series_name.casefold()
                series_buckets[series_key].append(candidate)
                series_names_by_key.setdefault(series_key, series_name)
                suggested_character = best_suggested_entity_name(
                    review_item.suggested_characters
                )
                if suggested_character is not None:
                    bucket_key = (series_key, suggested_character.casefold())
                    series_character_buckets[bucket_key].append(candidate)
                    character_names_by_key.setdefault(
                        bucket_key, suggested_character
                    )
        elif review_item.missing_series and (not review_item.missing_character):
            char_name = next(
                (
                    e.name.strip()
                    for e in candidate.media.entities
                    if e.entity_type == MediaEntityType.character and e.name.strip()
                ),
                None,
            )
            if char_name is not None:
                character_buckets[char_name.casefold()].append(candidate)
    logger.info(
        "Entity buckets built series_buckets=%s character_buckets=%s",
        {k: len(v) for k, v in series_buckets.items()},
        {k: len(v) for k, v in character_buckets.items()},
    )
    groups: list[ImportBatchRecommendationGroupRead] = []
    grouped_ids: set[uuid.UUID] = set()
    for bucket_key, bucket_candidates in sorted(
        series_character_buckets.items(),
        key=lambda item: len(item[1]),
        reverse=True,
    ):
        if len(bucket_candidates) < 2:
            continue
        series_name = series_names_by_key.get(bucket_key[0])
        character_name = character_names_by_key.get(bucket_key)
        group = await build_recommendation_group(
            db,
            similarity,
            bucket_candidates,
            review_item_by_media_id,
            {},
            group_index_start + len(groups),
            extra_character_suggestions=build_named_suggestions(
                [character_name] if character_name else []
            ),
            extra_series_suggestions=build_named_suggestions(
                [series_name] if series_name else []
            ),
            confidence_override=0.92,
        )
        groups.append(group)
        grouped_ids.update((c.media.id for c in bucket_candidates))
    for series_key, bucket_candidates in series_buckets.items():
        ungrouped = [c for c in bucket_candidates if c.media.id not in grouped_ids]
        if len(ungrouped) < 2:
            continue
        series_name = series_names_by_key.get(series_key)
        extra_series_suggestions = build_named_suggestions(
            [series_name] if series_name else []
        )
        group = await build_recommendation_group(
            db,
            similarity,
            ungrouped,
            review_item_by_media_id,
            {},
            group_index_start + len(groups),
            extra_series_suggestions=extra_series_suggestions,
            confidence_override=0.9,
        )
        groups.append(group)
        grouped_ids.update((c.media.id for c in ungrouped))
    for bucket_candidates in sorted(
        character_buckets.values(), key=len, reverse=True
    ):
        ungrouped = [c for c in bucket_candidates if c.media.id not in grouped_ids]
        if not ungrouped or len(ungrouped) < 2:
            continue
        group = await build_recommendation_group(
            db,
            similarity,
            ungrouped,
            review_item_by_media_id,
            {},
            group_index_start + len(groups),
            confidence_override=0.8,
        )
        groups.append(group)
        grouped_ids.update((c.media.id for c in ungrouped))
    return (groups, grouped_ids)


async def build_similarity_groups(
    db: AsyncSession,
    similarity: MediaSimilarityMatcher,
    candidates: list[ImportBatchItem],
    review_item_by_media_id: dict[uuid.UUID, ImportBatchReviewItemRead],
    group_index_start: int,
) -> list[ImportBatchRecommendationGroupRead]:
    started_at = time.perf_counter()
    batch_tag_counts = Counter()
    for candidate in candidates:
        for tag_name, _, _ in similarity.iter_groupable_tags(candidate):
            batch_tag_counts[tag_name] += 1
    adjacency: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    pair_scores: dict[frozenset[uuid.UUID], float] = {}
    candidate_pairs = candidate_pairs_from_shared_signals(
        similarity, candidates, batch_tag_counts
    )
    for left, right in candidate_pairs:
        score = similarity.pair_similarity(
            left, right, batch_tag_counts, len(candidates)
        )
        if score < PAIR_SCORE_THRESHOLD:
            continue
        left_id = left.media.id
        right_id = right.media.id
        adjacency[left_id].add(right_id)
        adjacency[right_id].add(left_id)
        pair_scores[frozenset((left_id, right_id))] = score
    groups: list[ImportBatchRecommendationGroupRead] = []
    visited: set[uuid.UUID] = set()
    for candidate in candidates:
        media_id = candidate.media.id
        if media_id in visited or media_id not in adjacency:
            continue
        component_ids: list[uuid.UUID] = []
        stack = [media_id]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            component_ids.append(current)
            stack.extend(
                (
                    neighbor
                    for neighbor in adjacency[current]
                    if neighbor not in visited
                )
            )
        if len(component_ids) < 2:
            continue
        component_candidates = [
            c for c in candidates if c.media.id in set(component_ids)
        ]
        groups.append(
            await build_recommendation_group(
                db,
                similarity,
                component_candidates,
                review_item_by_media_id,
                pair_scores,
                group_index_start + len(groups),
            )
        )
    logger.info(
        "Similarity recommendation groups built user_id=%s candidates=%d candidate_pairs=%d accepted_pairs=%d groups=%d elapsed_ms=%.1f",
        None,
        len(candidates),
        len(candidate_pairs),
        len(pair_scores),
        len(groups),
        elapsed_ms(started_at),
    )
    return groups


async def build_recommendation_groups(
    db: AsyncSession,
    similarity: MediaSimilarityMatcher,
    review_items: list[ImportBatchReviewItemRead],
    candidates: list[ImportBatchItem],
) -> list[ImportBatchRecommendationGroupRead]:
    started_at = time.perf_counter()
    review_item_by_media_id = {item.media.id: item for item in review_items}
    review_candidates = [
        candidate
        for candidate in candidates
        if candidate.media and candidate.media.id in review_item_by_media_id
    ]
    logger.info(
        "Building recommendation groups candidate_count=%d", len(review_candidates)
    )
    if len(review_candidates) < 2:
        logger.info("Skipping grouping: fewer than 2 candidates")
        return []
    groups: list[ImportBatchRecommendationGroupRead] = []
    grouped_ids: set[uuid.UUID] = set()
    remaining = [c for c in review_candidates if c.media.id not in grouped_ids]
    if len(remaining) >= 2:
        entity_groups, entity_grouped_ids = await build_entity_name_groups(
            db, similarity, remaining, review_item_by_media_id, len(groups)
        )
        groups.extend(entity_groups)
        grouped_ids |= entity_grouped_ids
    remaining = [c for c in review_candidates if c.media.id not in grouped_ids]
    if len(remaining) >= 2:
        groups.extend(
            await build_similarity_groups(
                db, similarity, remaining, review_item_by_media_id, len(groups)
            )
        )
    groups.sort(key=lambda group: (-group.confidence, -group.item_count, group.id))
    logger.info(
        "Recommendation groups built user_id=%s candidate_count=%d group_count=%d grouped_items=%d elapsed_ms=%.1f",
        None,
        len(review_candidates),
        len(groups),
        len({media_id for group in groups for media_id in group.media_ids}),
        elapsed_ms(started_at),
    )
    return groups
