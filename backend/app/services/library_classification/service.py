from __future__ import annotations

from collections.abc import Iterable
import logging
import time
import uuid
from typing import Any

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import NO_VALUE

from backend.app.config import settings
from backend.app.ml.embedding import EMBEDDING_MODEL_VERSION
from backend.app.models.library_classification import (
    LibraryClassificationFeedback,
    LibraryClassificationFeedbackAction,
)
from backend.app.models.media import Media, MediaTag, TaggingStatus
from backend.app.models.relations import MediaEntityType
from backend.app.repositories.embeddings import MediaEmbeddingRepository
from backend.app.repositories.relations import MediaEntityRepository
from backend.app.schemas import (
    BulkResult,
    ImportBatchRecommendationSuggestionRead,
    LibraryClassificationFeedbackCreate,
)
from backend.app.services.embeddings import MediaEmbeddingService
from backend.app.services.hybrid_similarity import (
    HybridScoreBreakdown,
    HybridSimilarityScorer,
    MediaSimilarityProfile,
)

from . import feedback as feedback_ops
from . import prototypes as prototype_ops
from . import scoring as scoring_ops
from . import series as series_ops
from .models import (
    EXACT_MATCH_CONFIDENCE,
    BatchClassificationContext,
    CharacterFeedbackStats,
    CharacterPrototype,
    LibraryClassificationResult,
    SignatureVote,
    elapsed_ms,
    entity_names,
    general_tag_names,
    has_non_empty_entities,
    media_entities,
    missing_entity_types,
    normalize_entity_name,
    source_weight,
    trusted_entity_names,
    unique_clean_names,
)

logger = logging.getLogger(__name__)


class MediaLibraryEnrichmentService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        embedding_service: MediaEmbeddingService | None = None,
    ) -> None:
        self._db = db
        self._embeddings = embedding_service or MediaEmbeddingService(db)
        self._embedding_repo = MediaEmbeddingRepository(db)
        self._hybrid_similarity = HybridSimilarityScorer()

    async def enrich_media(
        self,
        media_id: uuid.UUID,
        *,
        apply: bool = True,
        target_media: Media | None = None,
        backfill_missing: bool = True,
    ) -> LibraryClassificationResult:
        target = (
            target_media
            if self._is_matching_media(target_media, media_id=media_id)
            else None
        )
        if target is None:
            target = await self._load_media(media_id)
        elif not self._has_loaded_enrichment_relationships(target):
            target = await self._load_media(media_id)
        if target is None:
            return LibraryClassificationResult(metadata={"reason": "media_not_found"})
        target_media_id = target.id
        missing_types = self._missing_entity_types(target)
        if not missing_types:
            return LibraryClassificationResult(
                metadata={"reason": "no_missing_entities"}
            )
        neighbors = []
        target_embedding = None
        try:
            await self._embeddings.ensure_for_media(target)
            if backfill_missing:
                await self._embeddings.backfill_library_embeddings(
                    exclude_media_id=target_media_id,
                    limit=settings.library_classification_backfill_limit,
                )
            target_embedding = await self._embedding_repo.get_by_media_id(
                target_media_id
            )
            if (
                target_embedding is not None
                and getattr(target_embedding, "model_version", EMBEDDING_MODEL_VERSION)
                == EMBEDDING_MODEL_VERSION
            ):
                neighbors = await self._embedding_repo.nearest_neighbors(
                    media_id=target_media_id,
                    embedding=target_embedding.embedding,
                    limit=settings.library_classification_neighbor_count,
                    model_version=EMBEDDING_MODEL_VERSION,
                )
            else:
                target_embedding = None
        except Exception as exc:
            logger.warning(
                "Library classification embedding lookup failed media_id=%s error=%s",
                target_media_id,
                exc,
            )
            target = await self._load_media(target_media_id)
            if target is None:
                return LibraryClassificationResult(
                    metadata={"reason": "media_not_found"}
                )
            missing_types = self._missing_entity_types(target)
            if not missing_types:
                return LibraryClassificationResult(
                    metadata={"reason": "no_missing_entities"}
                )
        exact_matches = await self._load_exact_matches(target)
        neighbor_media = await self._load_media_by_ids(
            [neighbor.media_id for neighbor in neighbors]
        )
        media_by_id = {media.id: media for media in neighbor_media}
        result = LibraryClassificationResult(
            suggestions={MediaEntityType.character: [], MediaEntityType.series: []},
            metadata={
                "neighbor_count": len(neighbors),
                "exact_match_count": len(exact_matches),
            },
        )
        entity_repo = MediaEntityRepository(self._db)
        remaining_missing_types = set(missing_types)
        accepted_character_names = self._entity_names(target, MediaEntityType.character)
        for entity_type in (MediaEntityType.character, MediaEntityType.series):
            if entity_type not in remaining_missing_types:
                continue
            exact = self._pick_exact_signature(exact_matches, entity_type)
            if exact is None:
                continue
            if apply:
                await entity_repo.add_media_entities(
                    target,
                    entity_type=entity_type,
                    names=exact,
                    source="library_match",
                    confidence=EXACT_MATCH_CONFIDENCE,
                    replace_existing_type=False,
                )
                await self._record_feedback(
                    media_id=target_media_id,
                    entity_type=entity_type,
                    names=exact,
                    action=LibraryClassificationFeedbackAction.auto_applied,
                    source="exact_phash",
                    similarity=EXACT_MATCH_CONFIDENCE,
                    explanation=f"Exact visual duplicate matched {', '.join(exact)}.",
                )
                result.applied[entity_type] = exact
            if entity_type == MediaEntityType.character:
                accepted_character_names = exact
            remaining_missing_types.remove(entity_type)
        if MediaEntityType.character in remaining_missing_types:
            histograms_by_media_id: dict[uuid.UUID, list[float]] = {}
            if media_by_id:
                histograms_by_media_id = await self._warm_color_histograms(
                    [target, *media_by_id.values()]
                )
            character_feedback_stats = await self._load_character_feedback_stats()
            prototype_decision = await self._score_character_prototypes(
                target=target,
                target_embedding=target_embedding.embedding
                if target_embedding is not None
                else None,
                feedback_stats=character_feedback_stats,
                histograms_by_media_id=histograms_by_media_id,
            )
            neighbor_decision = self._score_signatures(
                entity_type=MediaEntityType.character,
                neighbors=neighbors,
                media_by_id=media_by_id,
                target=target,
                auto_apply=True,
                feedback_stats=character_feedback_stats,
                histograms_by_media_id=histograms_by_media_id,
            )
            decision = self._merge_decisions(prototype_decision, neighbor_decision)
            result.suggestions[MediaEntityType.character] = decision["suggestions"]
            result.metadata[MediaEntityType.character.value] = decision["metadata"]
            auto_names = decision["auto_names"]
            if auto_names:
                accepted_character_names = auto_names
            if apply and auto_names:
                await entity_repo.add_media_entities(
                    target,
                    entity_type=MediaEntityType.character,
                    names=auto_names,
                    source="library_match",
                    confidence=decision["confidence"],
                    replace_existing_type=False,
                )
                await self._record_feedback(
                    media_id=target_media_id,
                    entity_type=MediaEntityType.character,
                    names=auto_names,
                    action=LibraryClassificationFeedbackAction.auto_applied,
                    source=decision["metadata"].get("reason"),
                    similarity=decision["confidence"],
                    explanation=decision["metadata"].get("explanation"),
                )
                result.applied[MediaEntityType.character] = auto_names
            remaining_missing_types.remove(MediaEntityType.character)
        if MediaEntityType.series in remaining_missing_types:
            character_decision = await self._infer_series_from_characters(
                target_media_id=target_media_id,
                character_names=accepted_character_names,
            )
            if character_decision["auto_names"]:
                result.suggestions[MediaEntityType.series] = character_decision[
                    "suggestions"
                ]
                result.metadata[MediaEntityType.series.value] = character_decision[
                    "metadata"
                ]
                auto_names = character_decision["auto_names"]
                if apply and auto_names:
                    await entity_repo.add_media_entities(
                        target,
                        entity_type=MediaEntityType.series,
                        names=auto_names,
                        source="library_match",
                        confidence=character_decision["confidence"],
                        replace_existing_type=False,
                    )
                    result.applied[MediaEntityType.series] = auto_names
            else:
                decision = self._score_signatures(
                    entity_type=MediaEntityType.series,
                    neighbors=neighbors,
                    media_by_id=media_by_id,
                    target=target,
                    auto_apply=False,
                )
                result.suggestions[MediaEntityType.series] = (
                    self._merge_suggestion_lists(
                        character_decision["suggestions"], decision["suggestions"]
                    )
                )
                if character_decision["suggestions"]:
                    metadata = dict(character_decision["metadata"])
                    metadata["fallback_neighbor_reason"] = decision["metadata"].get(
                        "reason"
                    )
                    result.metadata[MediaEntityType.series.value] = metadata
                else:
                    result.metadata[MediaEntityType.series.value] = decision["metadata"]
                auto_names = decision["auto_names"]
                if apply and auto_names:
                    await entity_repo.add_media_entities(
                        target,
                        entity_type=MediaEntityType.series,
                        names=auto_names,
                        source="library_match",
                        confidence=decision["confidence"],
                        replace_existing_type=False,
                    )
                    result.applied[MediaEntityType.series] = auto_names
        if apply and result.applied:
            await self._db.commit()
        return result

    async def enrich_media_batch(
        self,
        target_media: list[Media],
        *,
        apply: bool = False,
        compute_missing_embeddings: bool = False,
    ) -> dict[uuid.UUID, LibraryClassificationResult]:
        started_at = time.perf_counter()
        if not target_media:
            return {}
        if apply:
            return {
                media.id: await self.enrich_media(
                    media.id, apply=True, target_media=media
                )
                for media in target_media
            }
        targets_by_id: dict[uuid.UUID, Media] = {}
        reload_ids: list[uuid.UUID] = []
        for media in target_media:
            if not self._is_matching_media(media, media_id=media.id):
                continue
            if self._has_loaded_enrichment_relationships(media):
                targets_by_id[media.id] = media
            else:
                reload_ids.append(media.id)
        if reload_ids:
            for media in await self._load_media_by_ids_for_user(reload_ids):
                targets_by_id[media.id] = media
        logger.info(
            "Library classification batch started user_id=%s requested=%d eligible=%d reloaded=%d apply=%s compute_missing_embeddings=%s",
            None,
            len(target_media),
            len(targets_by_id),
            len(reload_ids),
            apply,
            compute_missing_embeddings,
        )
        if not targets_by_id:
            return {}
        missing_types_by_id = {
            media_id: self._missing_entity_types(media)
            for media_id, media in targets_by_id.items()
        }
        results = {
            media_id: LibraryClassificationResult(
                suggestions={MediaEntityType.character: [], MediaEntityType.series: []},
                metadata={},
            )
            for media_id in targets_by_id
        }
        for media_id, missing_types in missing_types_by_id.items():
            if not missing_types:
                results[media_id].metadata = {"reason": "no_missing_entities"}
        review_ids = [
            media_id
            for media_id, missing_types in missing_types_by_id.items()
            if missing_types
        ]
        if not review_ids:
            logger.info(
                "Library classification batch skipped user_id=%s eligible=%d reason=no_missing_entities elapsed_ms=%.1f",
                None,
                len(targets_by_id),
                elapsed_ms(started_at),
            )
            return results
        missing_character_count = sum(
            (
                1
                for media_id in review_ids
                if MediaEntityType.character in missing_types_by_id[media_id]
            )
        )
        missing_series_count = sum(
            (
                1
                for media_id in review_ids
                if MediaEntityType.series in missing_types_by_id[media_id]
            )
        )
        logger.info(
            "Library classification batch review targets user_id=%s reviewable=%d missing_character=%d missing_series=%d",
            None,
            len(review_ids),
            missing_character_count,
            missing_series_count,
        )
        if compute_missing_embeddings:
            embedding_started_at = time.perf_counter()
            for media_id in review_ids:
                await self._embeddings.ensure_for_media(targets_by_id[media_id])
            backfilled = await self._embeddings.backfill_library_embeddings(
                exclude_media_id=None,
                limit=settings.library_classification_backfill_limit,
            )
            logger.info(
                "Library classification batch inline embedding refresh finished user_id=%s targets=%d backfilled=%s elapsed_ms=%.1f",
                None,
                len(review_ids),
                backfilled,
                elapsed_ms(embedding_started_at),
            )
        context = await self._build_batch_context(
            targets_by_id={media_id: targets_by_id[media_id] for media_id in review_ids}
        )
        character_warm_items: list[Media] = []
        character_neighbor_ids: set[uuid.UUID] = set()
        for media_id in review_ids:
            if MediaEntityType.character not in missing_types_by_id[media_id]:
                continue
            target_neighbor_ids = [
                neighbor.media_id
                for neighbor in context.neighbors_by_media_id.get(media_id, [])
                if neighbor.media_id in context.neighbor_media_by_id
            ]
            has_prototype_candidates = bool(
                context.character_prototypes and media_id in context.target_embeddings
            )
            if target_neighbor_ids or has_prototype_candidates:
                character_warm_items.append(targets_by_id[media_id])
                character_neighbor_ids.update(target_neighbor_ids)
        for neighbor_id in sorted(character_neighbor_ids, key=str):
            character_warm_items.append(context.neighbor_media_by_id[neighbor_id])
        histograms_by_media_id: dict[uuid.UUID, list[float]] = {}
        if character_warm_items:
            histograms_by_media_id = await self._warm_color_histograms(
                character_warm_items
            )
        accepted_character_names_by_id: dict[uuid.UUID, list[str]] = {}
        remaining_missing_types_by_id: dict[uuid.UUID, set[MediaEntityType]] = {}
        for media_id in review_ids:
            target = targets_by_id[media_id]
            missing_types = set(missing_types_by_id[media_id])
            exact_matches = context.exact_matches_by_phash.get(
                str(target.phash or ""), []
            )
            result = results[media_id]
            result.metadata = {
                "neighbor_count": len(context.neighbors_by_media_id.get(media_id, [])),
                "exact_match_count": len(exact_matches),
            }
            accepted_character_names = self._entity_names(
                target, MediaEntityType.character
            )
            for entity_type in (MediaEntityType.character, MediaEntityType.series):
                if entity_type not in missing_types:
                    continue
                exact = self._pick_exact_signature(exact_matches, entity_type)
                if exact is None:
                    continue
                if entity_type == MediaEntityType.character:
                    accepted_character_names = exact
                missing_types.remove(entity_type)
            if MediaEntityType.character in missing_types:
                target_embedding = context.target_embeddings.get(media_id)
                prototype_decision = self._score_character_prototypes_from_context(
                    target=target,
                    target_embedding=target_embedding.embedding
                    if target_embedding is not None
                    else None,
                    feedback_stats=context.character_feedback_stats,
                    prototypes=context.character_prototypes,
                    rejected=context.rejected_character_keys_by_media_id.get(
                        media_id, set()
                    ),
                    histograms_by_media_id=histograms_by_media_id,
                )
                neighbor_decision = self._score_signatures(
                    entity_type=MediaEntityType.character,
                    neighbors=context.neighbors_by_media_id.get(media_id, []),
                    media_by_id=context.neighbor_media_by_id,
                    target=target,
                    auto_apply=True,
                    feedback_stats=context.character_feedback_stats,
                    histograms_by_media_id=histograms_by_media_id,
                )
                decision = self._merge_decisions(prototype_decision, neighbor_decision)
                result.suggestions[MediaEntityType.character] = decision["suggestions"]
                result.metadata[MediaEntityType.character.value] = decision["metadata"]
                if decision["auto_names"]:
                    accepted_character_names = decision["auto_names"]
                missing_types.remove(MediaEntityType.character)
            accepted_character_names_by_id[media_id] = accepted_character_names
            remaining_missing_types_by_id[media_id] = missing_types
        context.series_decisions_by_media_id = (
            await self._infer_series_from_character_contexts(
                target_character_names=accepted_character_names_by_id
            )
        )
        for media_id in review_ids:
            target = targets_by_id[media_id]
            if MediaEntityType.series not in remaining_missing_types_by_id.get(
                media_id, set()
            ):
                continue
            result = results[media_id]
            character_decision = context.series_decisions_by_media_id.get(
                media_id, self._empty_series_decision("no_character_context")
            )
            if character_decision["auto_names"]:
                result.suggestions[MediaEntityType.series] = character_decision[
                    "suggestions"
                ]
                result.metadata[MediaEntityType.series.value] = character_decision[
                    "metadata"
                ]
                continue
            decision = self._score_signatures(
                entity_type=MediaEntityType.series,
                neighbors=context.neighbors_by_media_id.get(media_id, []),
                media_by_id=context.neighbor_media_by_id,
                target=target,
                auto_apply=False,
            )
            result.suggestions[MediaEntityType.series] = self._merge_suggestion_lists(
                character_decision["suggestions"], decision["suggestions"]
            )
            if character_decision["suggestions"]:
                metadata = dict(character_decision["metadata"])
                metadata["fallback_neighbor_reason"] = decision["metadata"].get(
                    "reason"
                )
                result.metadata[MediaEntityType.series.value] = metadata
            else:
                result.metadata[MediaEntityType.series.value] = decision["metadata"]
        character_suggestion_count = sum(
            (
                len(result.suggestions.get(MediaEntityType.character, []))
                for result in results.values()
            )
        )
        series_suggestion_count = sum(
            (
                len(result.suggestions.get(MediaEntityType.series, []))
                for result in results.values()
            )
        )
        logger.info(
            "Library classification batch finished user_id=%s reviewable=%d character_suggestions=%d series_suggestions=%d elapsed_ms=%.1f",
            None,
            len(review_ids),
            character_suggestion_count,
            series_suggestion_count,
            elapsed_ms(started_at),
        )
        return results

    async def _build_batch_context(
        self, *, targets_by_id: dict[uuid.UUID, Media]
    ) -> BatchClassificationContext:
        started_at = time.perf_counter()
        target_ids = list(targets_by_id)
        target_embeddings = await self._embedding_repo.get_current_by_media_ids(
            media_ids=target_ids, model_version=EMBEDDING_MODEL_VERSION
        )
        neighbors_by_media_id = (
            await self._embedding_repo.nearest_neighbors_for_media_ids(
                media_ids=list(target_embeddings),
                limit=settings.library_classification_neighbor_count,
                model_version=EMBEDDING_MODEL_VERSION,
                exclude_media_ids=target_ids,
            )
        )
        neighbor_count = sum(
            (len(neighbors) for neighbors in neighbors_by_media_id.values())
        )
        neighbor_ids = sorted(
            {
                neighbor.media_id
                for neighbors in neighbors_by_media_id.values()
                for neighbor in neighbors
            },
            key=str,
        )
        neighbor_media_by_id = {
            media.id: media for media in await self._load_media_by_ids(neighbor_ids)
        }
        missing_character_ids = [
            media_id
            for media_id, target in targets_by_id.items()
            if MediaEntityType.character in self._missing_entity_types(target)
        ]
        character_feedback_stats = (
            await self._load_character_feedback_stats() if missing_character_ids else {}
        )
        character_prototypes = (
            await self._build_character_prototypes(exclude_media_ids=set(target_ids))
            if missing_character_ids and target_embeddings
            else []
        )
        rejected_character_keys_by_media_id = (
            await self._rejected_suggestion_keys_for_media(
                media_ids=missing_character_ids, entity_type=MediaEntityType.character
            )
            if missing_character_ids
            else {}
        )
        exact_matches_by_phash = await self._load_exact_matches_for_targets(
            list(targets_by_id.values())
        )
        logger.info(
            "Library classification batch context built user_id=%s targets=%d embeddings=%d neighbor_edges=%d neighbor_media=%d exact_phashes=%d character_feedback_signatures=%d character_prototypes=%d rejected_media=%d elapsed_ms=%.1f",
            None,
            len(target_ids),
            len(target_embeddings),
            neighbor_count,
            len(neighbor_media_by_id),
            len(exact_matches_by_phash),
            len(character_feedback_stats),
            len(character_prototypes),
            len(rejected_character_keys_by_media_id),
            elapsed_ms(started_at),
        )
        return BatchClassificationContext(
            target_embeddings=target_embeddings,
            neighbors_by_media_id=neighbors_by_media_id,
            neighbor_media_by_id=neighbor_media_by_id,
            exact_matches_by_phash=exact_matches_by_phash,
            character_feedback_stats=character_feedback_stats,
            character_prototypes=character_prototypes,
            rejected_character_keys_by_media_id=rejected_character_keys_by_media_id,
        )

    async def ensure_media_embedding(self, media_id: uuid.UUID) -> None:
        try:
            await self._embeddings.ensure_media_embedding(media_id)
            await self._db.commit()
        except Exception as exc:  # pragma: no cover - defensive logging for best-effort work
            await self._db.rollback()
            logger.warning("Media embedding refresh failed media_id=%s error=%s", media_id, exc)

    async def _load_media(self, media_id: uuid.UUID) -> Media | None:
        stmt = (
            select(Media)
            .options(
                selectinload(Media.entities),
                selectinload(Media.embedding),
                selectinload(Media.media_tags).selectinload(MediaTag.tag),
            )
            .where(Media.id == media_id, Media.deleted_at.is_(None))
        )
        result = await self._db.execute(stmt)
        media = self._extract_scalar(result)
        return media if isinstance(media, Media) else None

    async def _load_media_by_ids(self, media_ids: list[uuid.UUID]) -> list[Media]:
        if not media_ids:
            return []
        stmt = (
            select(Media)
            .options(
                selectinload(Media.entities),
                selectinload(Media.embedding),
                selectinload(Media.media_tags).selectinload(MediaTag.tag),
            )
            .where(
                Media.id.in_(media_ids),
                Media.deleted_at.is_(None),
                Media.tagging_status == TaggingStatus.DONE,
            )
        )
        return self._extract_media_list(await self._db.execute(stmt))

    async def _load_media_by_ids_for_user(
        self, media_ids: list[uuid.UUID]
    ) -> list[Media]:
        if not media_ids:
            return []
        stmt = (
            select(Media)
            .options(
                selectinload(Media.entities),
                selectinload(Media.embedding),
                selectinload(Media.media_tags).selectinload(MediaTag.tag),
            )
            .where(Media.id.in_(media_ids), Media.deleted_at.is_(None))
        )
        return self._extract_media_list(await self._db.execute(stmt))

    async def _load_exact_matches(self, target: Media) -> list[Media]:
        if not target.phash:
            return []
        stmt = (
            select(Media)
            .options(selectinload(Media.entities))
            .where(
                Media.deleted_at.is_(None),
                Media.tagging_status == TaggingStatus.DONE,
                Media.id != target.id,
                Media.phash == target.phash,
            )
        )
        return self._extract_media_list(await self._db.execute(stmt))

    async def _load_exact_matches_for_targets(
        self, targets: list[Media]
    ) -> dict[str, list[Media]]:
        phashes = sorted({str(target.phash) for target in targets if target.phash})
        if not phashes:
            return {}
        target_ids = {target.id for target in targets}
        stmt = (
            select(Media)
            .options(selectinload(Media.entities))
            .where(
                Media.deleted_at.is_(None),
                Media.tagging_status == TaggingStatus.DONE,
                Media.id.not_in(target_ids),
                Media.phash.in_(phashes),
            )
        )
        matches: dict[str, list[Media]] = {}
        for media in self._extract_media_list(await self._db.execute(stmt)):
            if media.phash:
                matches.setdefault(str(media.phash), []).append(media)
        return matches

    def _missing_entity_types(self, media: Media) -> list[MediaEntityType]:
        return missing_entity_types(media)

    def _is_matching_media(self, media: Media | None, *, media_id: uuid.UUID) -> bool:
        return bool(
            media is not None
            and media.id == media_id
            and media.deleted_at is None
        )

    def _extract_scalar(self, result: Any) -> Any:
        scalar_one_or_none = getattr(result, "scalar_one_or_none", None)
        if callable(scalar_one_or_none):
            return scalar_one_or_none()
        scalar_one = getattr(result, "scalar_one", None)
        if callable(scalar_one):
            return scalar_one()
        scalars = getattr(result, "scalars", None)
        if callable(scalars):
            scalar_result = scalars()
            all_rows = getattr(scalar_result, "all", None)
            if callable(all_rows):
                rows = all_rows()
                return rows[0] if rows else None
        all_rows = getattr(result, "all", None)
        if callable(all_rows):
            rows = all_rows()
            return rows[0] if rows else None
        return None

    def _extract_media_list(self, result: Any) -> list[Media]:
        scalars = getattr(result, "scalars", None)
        if callable(scalars):
            scalar_result = scalars()
            all_rows = getattr(scalar_result, "all", None)
            if callable(all_rows):
                return [row for row in all_rows() if isinstance(row, Media)]
        all_rows = getattr(result, "all", None)
        if callable(all_rows):
            return [row for row in all_rows() if isinstance(row, Media)]
        return []

    def _pick_exact_signature(
        self, candidates: list[Media], entity_type: MediaEntityType
    ) -> list[str] | None:
        return scoring_ops.pick_exact_signature(candidates, entity_type)

    def _score_signatures(
        self,
        *,
        entity_type: MediaEntityType,
        neighbors,
        media_by_id: dict[uuid.UUID, Media],
        target: Media,
        auto_apply: bool,
        feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None = None,
        histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
    ) -> dict[str, Any]:
        return scoring_ops.score_signatures(
            self._hybrid_similarity,
            entity_type=entity_type,
            neighbors=neighbors,
            media_by_id=media_by_id,
            target=target,
            auto_apply=auto_apply,
            feedback_stats=feedback_stats,
            histograms_by_media_id=histograms_by_media_id,
        )

    async def _score_character_prototypes(
        self,
        *,
        target: Media,
        target_embedding: list[float] | None,
        feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None = None,
        histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
    ) -> dict[str, Any]:
        if not target_embedding:
            return {
                "auto_names": [],
                "confidence": None,
                "suggestions": [],
                "metadata": {"reason": "no_target_embedding"},
            }
        rejected = await self._rejected_suggestion_keys(
            media_id=target.id, entity_type=MediaEntityType.character
        )
        prototypes = await self._build_character_prototypes(target_media_id=target.id)
        resolved_histograms = (
            dict(histograms_by_media_id)
            if isinstance(histograms_by_media_id, dict)
            else {}
        )
        if target.id not in resolved_histograms and any(
            prototype.normalized_signature not in rejected for prototype in prototypes
        ):
            warmed = await self._warm_color_histograms([target])
            if isinstance(warmed, dict):
                resolved_histograms.update(warmed)
        return self._score_character_prototypes_from_context(
            target=target,
            target_embedding=target_embedding,
            feedback_stats=feedback_stats,
            prototypes=prototypes,
            rejected=rejected,
            histograms_by_media_id=resolved_histograms,
        )

    def _score_character_prototypes_from_context(
        self,
        *,
        target: Media,
        target_embedding: list[float] | None,
        feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None = None,
        prototypes: list[CharacterPrototype] | None = None,
        rejected: set[tuple[str, ...]] | None = None,
        histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
    ) -> dict[str, Any]:
        return scoring_ops.score_character_prototypes_from_context(
            self._hybrid_similarity,
            target=target,
            target_embedding=target_embedding,
            feedback_stats=feedback_stats,
            prototypes=prototypes,
            rejected=rejected,
            histograms_by_media_id=histograms_by_media_id,
        )

    async def _build_character_prototypes(
        self,
        *,
        target_media_id: uuid.UUID | None = None,
        exclude_media_ids: set[uuid.UUID] | None = None,
    ) -> list[CharacterPrototype]:
        return await prototype_ops.build_character_prototypes(
            self._db,
            self._hybrid_similarity,
            target_media_id=target_media_id,
            exclude_media_ids=exclude_media_ids,
        )

    def _build_media_profile(
        self,
        media: Media,
        embedding: list[float],
        *,
        histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
    ) -> MediaSimilarityProfile:
        return prototype_ops.build_media_profile(
            self._hybrid_similarity,
            media,
            embedding,
            histograms_by_media_id=histograms_by_media_id,
        )

    async def _warm_color_histograms(
        self, items: Iterable[Media]
    ) -> dict[uuid.UUID, list[float]]:
        return await prototype_ops.warm_color_histograms(
            self._hybrid_similarity, items
        )

    def _merge_decisions(
        self, primary: dict[str, Any], secondary: dict[str, Any]
    ) -> dict[str, Any]:
        return scoring_ops.merge_decisions(primary, secondary)

    def _merge_suggestion_lists(
        self,
        primary: list[ImportBatchRecommendationSuggestionRead],
        secondary: list[ImportBatchRecommendationSuggestionRead],
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return scoring_ops.merge_suggestion_lists(primary, secondary)

    async def _infer_series_from_characters(
        self, *, target_media_id: uuid.UUID, character_names: list[str]
    ) -> dict[str, Any]:
        return await series_ops.infer_series_from_characters(
            self._db,
            target_media_id=target_media_id,
            character_names=character_names,
        )

    async def _infer_series_from_character_contexts(
        self, *, target_character_names: dict[uuid.UUID, list[str]]
    ) -> dict[uuid.UUID, dict[str, Any]]:
        return await series_ops.infer_series_from_character_contexts(
            self._db,
            target_character_names=target_character_names,
        )

    def _empty_series_decision(self, reason: str) -> dict[str, Any]:
        return series_ops.empty_series_decision(reason)

    def _series_decision_from_ranked(
        self,
        normalized_character_names: list[str],
        ranked: list[tuple[str, int]],
    ) -> dict[str, Any]:
        return series_ops.series_decision_from_ranked(
            normalized_character_names, ranked
        )

    def _build_suggestions(
        self, ranked: list[SignatureVote]
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return scoring_ops.build_suggestions(ranked)

    def _trusted_entity_names(
        self, media: Media, entity_type: MediaEntityType
    ) -> list[str]:
        return trusted_entity_names(media, entity_type)

    def _entity_names(self, media: Media, entity_type: MediaEntityType) -> list[str]:
        return entity_names(media, entity_type)

    def _unique_clean_names(self, names: list[str]) -> list[str]:
        return unique_clean_names(names)

    def _source_weight(self, media: Media, entity_type: MediaEntityType) -> float:
        return source_weight(media, entity_type)

    def _has_non_empty_entities(
        self, media: Media, entity_type: MediaEntityType
    ) -> bool:
        return has_non_empty_entities(media, entity_type)

    def _media_entities(self, media: Media):
        return media_entities(media)

    def _has_loaded_enrichment_relationships(self, media: Media) -> bool:
        try:
            state = inspect(media)
        except Exception:
            return True
        for relationship in ("entities", "media_tags"):
            try:
                if state.attrs[relationship].loaded_value is NO_VALUE:
                    return False
            except Exception:
                continue
        return True

    def _normalize_name(self, value: str | None) -> str:
        return normalize_entity_name(value)

    def _general_tag_names(self, media: Media) -> set[str]:
        return general_tag_names(media)

    def _tag_overlap_score(
        self, target_tags: set[str], candidate_tags: set[str]
    ) -> float:
        return scoring_ops.tag_overlap_score(target_tags, candidate_tags)

    def _character_evidence_score(
        self,
        score: float,
        breakdown: HybridScoreBreakdown,
        target_profile: MediaSimilarityProfile,
        candidate_profile: MediaSimilarityProfile,
    ) -> float:
        return scoring_ops.character_evidence_score(
            score, breakdown, target_profile, candidate_profile
        )

    async def _load_character_feedback_stats(
        self,
    ) -> dict[tuple[str, ...], CharacterFeedbackStats]:
        return await feedback_ops.load_character_feedback_stats(self._db)

    def _apply_character_feedback_adjustment(
        self,
        score: float,
        normalized_signature: tuple[str, ...],
        feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None,
    ) -> float:
        return feedback_ops.apply_character_feedback_adjustment(
            score, normalized_signature, feedback_stats
        )

    def _has_positive_auto_apply_history(
        self,
        normalized_signature: tuple[str, ...],
        feedback_stats: dict[tuple[str, ...], CharacterFeedbackStats] | None,
    ) -> bool:
        return feedback_ops.has_positive_auto_apply_history(
            normalized_signature, feedback_stats
        )

    async def _rejected_suggestion_keys(
        self, *, media_id: uuid.UUID, entity_type: MediaEntityType
    ) -> set[tuple[str, ...]]:
        return await feedback_ops.rejected_suggestion_keys(
            self._db, media_id=media_id, entity_type=entity_type
        )

    async def _rejected_suggestion_keys_for_media(
        self, *, media_ids: list[uuid.UUID], entity_type: MediaEntityType
    ) -> dict[uuid.UUID, set[tuple[str, ...]]]:
        return await feedback_ops.rejected_suggestion_keys_for_media(
            self._db, media_ids=media_ids, entity_type=entity_type
        )

    async def _record_feedback(
        self,
        *,
        media_id: uuid.UUID,
        entity_type: MediaEntityType,
        names: list[str],
        action: LibraryClassificationFeedbackAction,
        source: str | None,
        similarity: float | None,
        explanation: str | None,
    ) -> None:
        await feedback_ops.record_internal_feedback(
            self._db,
            media_id=media_id,
            entity_type=entity_type,
            names=names,
            action=action,
            source=source,
            similarity=similarity,
            explanation=explanation,
        )

    async def record_feedback(
        self, payload: LibraryClassificationFeedbackCreate
    ) -> LibraryClassificationFeedback | None:
        return await feedback_ops.record_feedback(self._db, payload)

    async def record_feedback_bulk(
        self, payloads: list[LibraryClassificationFeedbackCreate]
    ) -> BulkResult:
        return await feedback_ops.record_feedback_bulk(self._db, payloads)
