from __future__ import annotations

import uuid
from typing import Any

from backend.app.config import settings
from backend.app.ml.embedding import EMBEDDING_MODEL_VERSION
from backend.app.models.media import Media
from backend.app.models.relations import MediaEntityType
from backend.app.schemas import ImportBatchRecommendationSuggestionRead
from backend.app.services.hybrid_similarity import (
    HybridScoreBreakdown,
    HybridSimilarityScorer,
    MediaSimilarityProfile,
)

from .feedback import (
    apply_character_feedback_adjustment,
    has_positive_auto_apply_history,
)
from .models import (
    CHARACTER_LOW_TAG_OVERLAP_MULTIPLIER,
    CHARACTER_LOW_TAG_OVERLAP_THRESHOLD,
    CHARACTER_LOW_TAG_OVERLAP_VISUAL_ESCAPE,
    MAX_SUGGESTIONS,
    CharacterFeedbackStats,
    CharacterPrototype,
    SignatureVote,
    general_tag_names,
    normalize_entity_name,
    normalized,
    profile_from_character_prototype,
    source_weight,
    synthetic_cosine_vector,
    trusted_entity_names,
)
from .prototypes import build_media_profile


def pick_exact_signature(
    candidates: list[Media], entity_type: MediaEntityType
) -> list[str] | None:
    grouped: dict[tuple[str, ...], list[str]] = {}
    for candidate in candidates:
        names = trusted_entity_names(candidate, entity_type)
        if not names:
            continue
        signature = tuple(sorted(normalize_entity_name(name) for name in names))
        grouped.setdefault(signature, names)
    if len(grouped) != 1:
        return None
    return next(iter(grouped.values()))


def tag_overlap_score(target_tags: set[str], candidate_tags: set[str]) -> float:
    if not target_tags or not candidate_tags:
        return 0.0
    intersection = len(target_tags & candidate_tags)
    union = len(target_tags | candidate_tags)
    return intersection / union if union else 0.0


def character_evidence_score(
    score: float,
    breakdown: HybridScoreBreakdown,
    target_profile: MediaSimilarityProfile,
    candidate_profile: MediaSimilarityProfile,
) -> float:
    tag_overlap = breakdown.tags or 0.0
    visual = breakdown.visual or 0.0
    if (
        target_profile.tags
        and candidate_profile.tags
        and tag_overlap < CHARACTER_LOW_TAG_OVERLAP_THRESHOLD
        and visual < CHARACTER_LOW_TAG_OVERLAP_VISUAL_ESCAPE
    ):
        return score * CHARACTER_LOW_TAG_OVERLAP_MULTIPLIER
    return score


def build_suggestions(
    ranked: list[SignatureVote],
) -> list[ImportBatchRecommendationSuggestionRead]:
    if not ranked:
        return []
    suggestions: list[ImportBatchRecommendationSuggestionRead] = []
    seen_names: set[str] = set()
    for vote in ranked:
        for name in vote.names:
            key = name.casefold()
            if key in seen_names:
                continue
            seen_names.add(key)
            suggestions.append(
                ImportBatchRecommendationSuggestionRead(
                    name=name,
                    confidence=round(min(0.999, max(0.0, vote.score)), 3),
                    entity_id=vote.entity_id,
                    entity_type=None,
                    source=vote.source,
                    model_version=EMBEDDING_MODEL_VERSION,
                    visual_similarity=round(vote.max_similarity, 3),
                    explanation=vote.explanation,
                )
            )
            if len(suggestions) >= MAX_SUGGESTIONS:
                return suggestions
    return suggestions


def merge_suggestion_lists(
    primary: list[ImportBatchRecommendationSuggestionRead],
    secondary: list[ImportBatchRecommendationSuggestionRead],
) -> list[ImportBatchRecommendationSuggestionRead]:
    by_name: dict[str, ImportBatchRecommendationSuggestionRead] = {}
    order: list[str] = []
    for suggestion in [*primary, *secondary]:
        key = suggestion.name.casefold()
        current = by_name.get(key)
        if current is None:
            by_name[key] = suggestion
            order.append(key)
        elif suggestion.confidence > current.confidence:
            by_name[key] = suggestion
    ordered = sorted(
        by_name.values(),
        key=lambda suggestion: (
            -suggestion.confidence,
            order.index(suggestion.name.casefold()),
        ),
    )
    return ordered[:MAX_SUGGESTIONS]


def merge_decisions(
    primary: dict[str, Any], secondary: dict[str, Any]
) -> dict[str, Any]:
    merged_suggestions = merge_suggestion_lists(
        primary.get("suggestions", []), secondary.get("suggestions", [])
    )
    if primary.get("auto_names"):
        primary["suggestions"] = merged_suggestions
        return primary
    primary_rank = primary.get("suggestions", [])
    secondary_rank = secondary.get("suggestions", [])
    if not primary_rank and secondary_rank:
        secondary["suggestions"] = merged_suggestions
        return secondary
    primary["suggestions"] = merged_suggestions
    return primary


def score_signatures(
    hybrid_similarity: HybridSimilarityScorer,
    *,
    entity_type: MediaEntityType,
    neighbors,
    media_by_id: dict[uuid.UUID, Media],
    target: Media,
    auto_apply: bool,
    feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None = None,
    histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
) -> dict[str, Any]:
    votes: dict[tuple[str, ...], SignatureVote] = {}
    target_profile: MediaSimilarityProfile | None = None
    for neighbor in neighbors:
        if neighbor.similarity < settings.library_classification_min_visual_similarity:
            continue
        media = media_by_id.get(neighbor.media_id)
        if media is None:
            continue
        names = trusted_entity_names(media, entity_type)
        if not names:
            continue
        signature = tuple(sorted(normalize_entity_name(name) for name in names))
        if not signature:
            continue

        trust = source_weight(media, entity_type)
        vote = votes.setdefault(
            signature, SignatureVote(names=names, normalized_signature=signature)
        )
        if entity_type == MediaEntityType.character:
            if target_profile is None:
                target_profile = build_media_profile(
                    hybrid_similarity,
                    target,
                    [1.0, 0.0],
                    histograms_by_media_id=histograms_by_media_id,
                )
                target_profile.support_count = 10
            candidate_profile = build_media_profile(
                hybrid_similarity,
                media,
                synthetic_cosine_vector(neighbor.similarity),
                histograms_by_media_id=histograms_by_media_id,
            )
            candidate_profile.support_count = 10
            hybrid = hybrid_similarity.score(
                target_profile, candidate_profile, apply_confidence=False
            )
            adjusted_similarity = character_evidence_score(
                hybrid.score,
                hybrid.breakdown,
                target_profile,
                candidate_profile,
            )
            explanation = (
                f"Matched nearby library item for {', '.join(names)}, "
                f"hybrid similarity {adjusted_similarity:.2f} "
                f"(visual {hybrid.breakdown.visual or 0.0:.2f}, tags {hybrid.breakdown.tags or 0.0:.2f}, color {hybrid.breakdown.color or 0.0:.2f})."
            )
        else:
            tag_boost = tag_overlap_score(
                general_tag_names(target), general_tag_names(media)
            )
            adjusted_similarity = min(
                0.999,
                neighbor.similarity * (1.0 - settings.library_classification_tag_overlap_weight)
                + tag_boost * settings.library_classification_tag_overlap_weight,
            )
            explanation = (
                f"Matched nearby library item for {', '.join(names)}, "
                f"visual similarity {neighbor.similarity:.2f}."
            )
        vote.score += adjusted_similarity * trust
        vote.support += 1
        vote.max_similarity = max(vote.max_similarity, adjusted_similarity)
        vote.explanation = explanation

    if entity_type == MediaEntityType.character:
        for vote in votes.values():
            vote.score = apply_character_feedback_adjustment(
                vote.score, vote.normalized_signature, feedback_stats
            )

    ranked = sorted(
        votes.values(),
        key=lambda vote: (
            -vote.score,
            -vote.max_similarity,
            -vote.support,
            vote.normalized_signature,
        ),
    )
    suggestions = build_suggestions(ranked)
    if not ranked:
        return {
            "auto_names": [],
            "confidence": None,
            "suggestions": suggestions,
            "metadata": {"reason": "no_ranked_neighbors"},
        }

    top = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    margin = top.score - (runner_up.score if runner_up is not None else 0.0)
    auto_allowed = auto_apply and (
        top.max_similarity >= settings.library_classification_auto_min_similarity
        and top.support >= settings.library_classification_auto_min_support
        and margin >= settings.library_classification_auto_min_margin
        and (
            entity_type != MediaEntityType.character
            or has_positive_auto_apply_history(
                top.normalized_signature, feedback_stats
            )
        )
    )
    return {
        "auto_names": top.names if auto_allowed else [],
        "confidence": round(top.max_similarity, 3) if auto_allowed else None,
        "suggestions": suggestions,
        "metadata": {
            "reason": "auto_apply" if auto_allowed else "suggest_only",
            "top_support": top.support,
            "top_similarity": round(top.max_similarity, 3),
            "margin": round(margin, 3),
            "explanation": top.explanation,
        },
    }


def score_character_prototypes_from_context(
    hybrid_similarity: HybridSimilarityScorer,
    *,
    target: Media,
    target_embedding: list[float] | None,
    feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None = None,
    prototypes: list[CharacterPrototype] | None = None,
    rejected: set[tuple[str, ...]] | None = None,
    histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
) -> dict[str, Any]:
    if not target_embedding:
        return {
            "auto_names": [],
            "confidence": None,
            "suggestions": [],
            "metadata": {"reason": "no_target_embedding"},
        }

    ranked: list[SignatureVote] = []
    target_profile: MediaSimilarityProfile | None = None
    rejected = rejected or set()
    for prototype in prototypes or []:
        if prototype.normalized_signature in rejected:
            continue
        if target_profile is None:
            target_profile = build_media_profile(
                hybrid_similarity,
                target,
                normalized(target_embedding),
                histograms_by_media_id=histograms_by_media_id,
            )
            target_profile.support_count = 10
        prototype_profile = profile_from_character_prototype(prototype)
        hybrid = hybrid_similarity.score(target_profile, prototype_profile)
        evidence_score = character_evidence_score(
            hybrid.score,
            hybrid.breakdown,
            target_profile,
            prototype_profile,
        )
        if evidence_score < settings.library_classification_suggestion_min_similarity:
            continue
        support = len(prototype.support_keys)
        explanation = (
            f"Matched {support} trusted example{'s' if support != 1 else ''} of "
            f"{', '.join(prototype.names)}, hybrid similarity {evidence_score:.2f} "
            f"(visual {hybrid.breakdown.visual or 0.0:.2f}, tags {hybrid.breakdown.tags or 0.0:.2f}, "
            f"color {hybrid.breakdown.color or 0.0:.2f}, confidence {hybrid.breakdown.confidence or 0.0:.2f})."
        )
        adjusted_score = apply_character_feedback_adjustment(
            evidence_score,
            prototype.normalized_signature,
            feedback_stats,
        )
        ranked.append(
            SignatureVote(
                names=prototype.names,
                normalized_signature=prototype.normalized_signature,
                score=adjusted_score,
                support=support,
                max_similarity=evidence_score,
                source="prototype",
                explanation=explanation,
                entity_id=prototype.entity_id,
            )
        )

    ranked.sort(
        key=lambda vote: (-vote.score, -vote.support, vote.normalized_signature)
    )
    suggestions = build_suggestions(ranked)
    if not ranked:
        return {
            "auto_names": [],
            "confidence": None,
            "suggestions": suggestions,
            "metadata": {"reason": "no_ranked_prototypes"},
        }

    top = ranked[0]
    runner_up = ranked[1] if len(ranked) > 1 else None
    margin = top.score - (runner_up.score if runner_up is not None else 0.0)
    auto_allowed = (
        top.max_similarity >= settings.library_classification_auto_min_similarity
        and top.support >= settings.library_classification_auto_min_support
        and margin >= settings.library_classification_auto_min_margin
        and has_positive_auto_apply_history(top.normalized_signature, feedback_stats)
    )
    return {
        "auto_names": top.names if auto_allowed else [],
        "confidence": round(top.max_similarity, 3) if auto_allowed else None,
        "suggestions": suggestions,
        "metadata": {
            "reason": "prototype_auto_apply" if auto_allowed else "prototype_suggest_only",
            "top_support": top.support,
            "top_similarity": round(top.max_similarity, 3),
            "margin": round(margin, 3),
            "explanation": top.explanation,
        },
    }
