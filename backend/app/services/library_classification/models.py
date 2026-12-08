from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
import time
import uuid
from typing import Any

from sqlalchemy import and_, or_

from backend.app.config import settings
from backend.app.models.media import Media, MediaTag
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.schemas import ImportBatchRecommendationSuggestionRead
from backend.app.services.hybrid_similarity import MediaSimilarityProfile

TOKEN_RE = re.compile("[a-z0-9]+")
MAX_SUGGESTIONS = 3
EXACT_MATCH_CONFIDENCE = 0.99
TRUSTED_ENTITY_SOURCE_WEIGHTS = {"manual": 1.0, "tagger": 0.92}
FEEDBACK_ACCEPTED_REWARD = 0.04
FEEDBACK_ACCEPTED_REWARD_CAP = 0.16
FEEDBACK_REJECTED_PENALTY = 0.08
FEEDBACK_REJECTED_PENALTY_CAP = 0.32
FEEDBACK_AUTO_APPLY_MIN_ACCEPTED = 2
CHARACTER_LOW_TAG_OVERLAP_THRESHOLD = 0.1
CHARACTER_LOW_TAG_OVERLAP_VISUAL_ESCAPE = 0.9
CHARACTER_LOW_TAG_OVERLAP_MULTIPLIER = 0.45


@dataclass
class SignatureVote:
    names: list[str]
    normalized_signature: tuple[str, ...]
    score: float = 0.0
    support: int = 0
    max_similarity: float = 0.0
    source: str = "neighbor"
    explanation: str | None = None
    entity_id: uuid.UUID | None = None


@dataclass
class CharacterPrototype:
    names: list[str]
    normalized_signature: tuple[str, ...]
    centroid: list[float]
    support_keys: set[str] = field(default_factory=set)
    entity_id: uuid.UUID | None = None
    tags: set[str] = field(default_factory=set)
    color_histogram: list[float] = field(default_factory=list)
    series_names: set[str] = field(default_factory=set)


@dataclass
class CharacterFeedbackStats:
    accepted: int = 0
    rejected: int = 0

    @property
    def adjustment(self) -> float:
        reward = min(FEEDBACK_ACCEPTED_REWARD_CAP, self.accepted * FEEDBACK_ACCEPTED_REWARD)
        penalty = min(FEEDBACK_REJECTED_PENALTY_CAP, self.rejected * FEEDBACK_REJECTED_PENALTY)
        return reward - penalty

    @property
    def has_positive_auto_apply_history(self) -> bool:
        return self.accepted >= FEEDBACK_AUTO_APPLY_MIN_ACCEPTED and self.accepted > self.rejected


@dataclass
class LibraryClassificationResult:
    applied: dict[MediaEntityType, list[str]] = field(default_factory=dict)
    suggestions: dict[MediaEntityType, list[ImportBatchRecommendationSuggestionRead]] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class BatchClassificationContext:
    target_embeddings: dict[uuid.UUID, Any] = field(default_factory=dict)
    neighbors_by_media_id: dict[uuid.UUID, list[Any]] = field(default_factory=dict)
    neighbor_media_by_id: dict[uuid.UUID, Media] = field(default_factory=dict)
    exact_matches_by_phash: dict[str, list[Media]] = field(default_factory=dict)
    character_feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] = field(default_factory=dict)
    character_prototypes: list[CharacterPrototype] = field(default_factory=list)
    rejected_character_keys_by_media_id: dict[uuid.UUID, set[tuple[str, ...]]] = field(default_factory=dict)
    series_decisions_by_media_id: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)


def normalize_entity_name(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(TOKEN_RE.findall(value.replace("_", " ").casefold())).strip()


def unique_clean_names(names: list[str]) -> list[str]:
    cleaned_names: list[str] = []
    seen: set[str] = set()
    for raw_name in names:
        name = raw_name.strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned_names.append(name)
    return cleaned_names


def media_entities(media: Media) -> list[MediaEntity]:
    try:
        entities = getattr(media, "entities", None)
    except Exception:
        return []
    return list(entities or [])


def is_trusted_entity(entity: MediaEntity) -> bool:
    if entity.source == "manual":
        return True
    if entity.source != "tagger":
        return False
    return (
        entity.confidence is not None
        and entity.confidence >= settings.library_classification_trusted_tagger_min_confidence
    )


def trusted_entity_weight(entity: MediaEntity) -> float:
    if not is_trusted_entity(entity):
        return 0.0
    return TRUSTED_ENTITY_SOURCE_WEIGHTS.get(entity.source, 0.0)


def trusted_entity_sql_filter(model):
    return or_(
        model.source == "manual",
        and_(
            model.source == "tagger",
            model.confidence.is_not(None),
            model.confidence >= settings.library_classification_trusted_tagger_min_confidence,
        ),
    )


def trusted_entity_names(media: Media, entity_type: MediaEntityType) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for entity in media_entities(media):
        if entity.entity_type != entity_type or not is_trusted_entity(entity):
            continue
        name = entity.name.strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def entity_names(media: Media, entity_type: MediaEntityType) -> list[str]:
    return unique_clean_names([
        entity.name
        for entity in media_entities(media)
        if entity.entity_type == entity_type
    ])


def source_weight(media: Media, entity_type: MediaEntityType) -> float:
    weights = [
        trusted_entity_weight(entity)
        for entity in media_entities(media)
        if entity.entity_type == entity_type and entity.name.strip() and is_trusted_entity(entity)
    ]
    return max(weights, default=0.0)


def has_non_empty_entities(media: Media, entity_type: MediaEntityType) -> bool:
    return any(
        entity.entity_type == entity_type and entity.name.strip()
        for entity in media_entities(media)
    )


def missing_entity_types(media: Media) -> list[MediaEntityType]:
    return [
        entity_type
        for entity_type in (MediaEntityType.character, MediaEntityType.series)
        if not has_non_empty_entities(media, entity_type)
    ]


def general_tag_names(media: Media) -> set[str]:
    names: set[str] = set()
    for media_tag in getattr(media, "media_tags", []) or []:
        if not isinstance(media_tag, MediaTag) and not hasattr(media_tag, "tag"):
            continue
        tag = getattr(media_tag, "tag", None)
        name = str(getattr(tag, "name", "") or "").strip().casefold()
        category = int(getattr(tag, "category", 0) or 0)
        if not name or category in {3, 4, 9}:
            continue
        names.add(name)
    return names


def normalized(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(float(value) * float(value) for value in vector))
    if norm <= 0:
        return []
    return [float(value) / norm for value in vector]


def cosine_similarity(left: list[float], right: list[float]) -> float:
    if not left or not right:
        return 0.0
    limit = min(len(left), len(right))
    return sum(float(left[index]) * float(right[index]) for index in range(limit))


def synthetic_cosine_vector(similarity: float) -> list[float]:
    clamped = max(0.0, min(1.0, float(similarity)))
    return [clamped, math.sqrt(max(0.0, 1.0 - clamped * clamped))]


def profile_from_character_prototype(prototype: CharacterPrototype) -> MediaSimilarityProfile:
    return MediaSimilarityProfile(
        embedding=prototype.centroid,
        tags=set(prototype.tags),
        color_histogram=list(prototype.color_histogram),
        series_names=set(prototype.series_names),
        support_count=max(1, len(prototype.support_keys)),
    )


def elapsed_ms(started_at: float) -> float:
    return (time.perf_counter() - started_at) * 1000
