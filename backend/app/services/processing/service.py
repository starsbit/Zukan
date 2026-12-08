from __future__ import annotations

from collections import Counter
from collections.abc import Coroutine
from datetime import datetime, timezone
import logging
import time
import uuid
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.media import Media
from backend.app.models.processing import BatchStatus, BatchType, ImportBatch, ImportBatchItem
from backend.app.models.relations import MediaEntityType
from backend.app.repositories.processing import (
    ImportBatchItemRepository,
    ImportBatchRepository,
)
from backend.app.schemas import (
    ImportBatchItemListResponse,
    ImportBatchListResponse,
    ImportBatchMergedReviewResponse,
    ImportBatchRecommendationGroupRead,
    ImportBatchRecommendationSignalRead,
    ImportBatchRecommendationSuggestionRead,
    ImportBatchReviewItemRead,
    ImportBatchReviewListResponse,
    ImportBatchReviewSummaryResponse,
)
from backend.app.services.library_classification import MediaLibraryEnrichmentService
from backend.app.services.library_matching import MediaSimilarityMatcher

from . import batches as batch_ops
from . import recommendations as rec_ops

logger = logging.getLogger(__name__)
SuggestionSource = Coroutine[Any, Any, list[ImportBatchRecommendationSuggestionRead]]


class ProcessingService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._library_enrichment = MediaLibraryEnrichmentService(db)
        self._similarity = MediaSimilarityMatcher()

    async def list_batches(
        self, *, after: str | None = None, page_size: int = 20
    ) -> ImportBatchListResponse:
        return await batch_ops.list_batches(self._db, after=after, page_size=page_size)

    async def get_batch_for_user(self, batch_id: uuid.UUID) -> ImportBatch:
        return await batch_ops.get_batch_for_user(self._db, batch_id)

    async def list_batch_items(
        self, batch_id: uuid.UUID, *, after: str | None = None, page_size: int = 50
    ) -> ImportBatchItemListResponse:
        await self.get_batch_for_user(batch_id)
        return await batch_ops.list_batch_items(
            self._db, batch_id, after=after, page_size=page_size
        )

    async def list_all_review_items(
        self, *, include_recommendations: bool = False
    ) -> ImportBatchReviewListResponse:
        started_at = time.perf_counter()
        candidates = await batch_ops.ImportBatchItemRepository(
            self._db
        ).list_all_review_candidates_for_user(batch_types=[BatchType.upload])
        items, review_candidates = await self._build_review_items_from_candidates(
            candidates, include_suggestions=include_recommendations
        )
        recommendation_groups: list[ImportBatchRecommendationGroupRead] = []
        if include_recommendations:
            logger.info(
                "Building cross-batch recommendations user_id=%s review_item_count=%d",
                None,
                len(items),
            )
            groups_started_at = time.perf_counter()
            recommendation_groups = await self._build_recommendation_groups(
                items, review_candidates
            )
            logger.info(
                "Built cross-batch recommendations user_id=%s review_item_count=%d group_count=%d elapsed_ms=%.1f",
                None,
                len(items),
                len(recommendation_groups),
                batch_ops.elapsed_ms(groups_started_at),
            )
        logger.info(
            "Listed all review items user_id=%s raw_candidates=%d review_items=%d include_recommendations=%s recommendation_groups=%d elapsed_ms=%.1f",
            None,
            len(candidates),
            len(items),
            include_recommendations,
            len(recommendation_groups),
            batch_ops.elapsed_ms(started_at),
        )
        return ImportBatchReviewListResponse(
            total=len(items), items=items, recommendation_groups=recommendation_groups
        )

    async def merge_review_batches(
        self, *, include_recommendations: bool = False, force_refresh: bool = False
    ) -> ImportBatchMergedReviewResponse:
        batch_repo = batch_ops.ImportBatchRepository(self._db)
        merged_batch = await batch_repo.get_latest_for_user_by_type(
            BatchType.review_merge
        )
        if merged_batch is None:
            merged_batch = ImportBatch(
                type=BatchType.review_merge,
                status=BatchStatus.done,
                total_items=0,
                queued_items=0,
                processing_items=0,
                done_items=0,
                failed_items=0,
            )
            self._db.add(merged_batch)
            await self._db.flush()
            force_refresh = True
        if not force_refresh and await self._merged_review_batch_needs_refresh(
            merged_batch
        ):
            force_refresh = True
        if force_refresh:
            await self._refresh_merged_review_batch(merged_batch)
        review = await self.list_batch_review_items(
            merged_batch.id,
            include_recommendations=include_recommendations,
            force_refresh=force_refresh,
        )
        return ImportBatchMergedReviewResponse(
            merged_batch_id=merged_batch.id, **review.model_dump()
        )

    async def get_review_summary(self) -> ImportBatchReviewSummaryResponse:
        return await batch_ops.get_review_summary(self._db)

    async def list_batch_review_items(
        self,
        batch_id: uuid.UUID,
        *,
        include_recommendations: bool = False,
        force_refresh: bool = False,
    ) -> ImportBatchReviewListResponse:
        started_at = time.perf_counter()
        batch = await self.get_batch_for_user(batch_id)
        candidates = await batch_ops.ImportBatchItemRepository(
            self._db
        ).list_review_candidates_for_batch(batch_id)
        items, review_candidates = await self._build_review_items_from_candidates(
            candidates, include_suggestions=include_recommendations
        )
        recommendation_groups: list[ImportBatchRecommendationGroupRead] = []
        if include_recommendations:
            if force_refresh:
                logger.info(
                    "Building recommendations batch_id=%s review_item_count=%d force_refresh=%s",
                    batch_id,
                    len(items),
                    force_refresh,
                )
                groups_started_at = time.perf_counter()
                recommendation_groups = await self._build_recommendation_groups(
                    items, review_candidates
                )
                serialized = [g.model_dump(mode="json") for g in recommendation_groups]
                await self._db.execute(
                    update(ImportBatch)
                    .where(ImportBatch.id == batch_id)
                    .values(
                        recommendation_groups=serialized,
                        recommendations_computed_at=datetime.now(timezone.utc),
                    )
                )
                await self._db.commit()
                logger.info(
                    "Built recommendations batch_id=%s review_item_count=%d group_count=%d force_refresh=%s elapsed_ms=%.1f",
                    batch_id,
                    len(items),
                    len(recommendation_groups),
                    force_refresh,
                    batch_ops.elapsed_ms(groups_started_at),
                )
            elif isinstance(batch.recommendation_groups, list):
                logger.info(
                    "Recommendations served from cache batch_id=%s group_count=%d",
                    batch_id,
                    len(batch.recommendation_groups),
                )
                recommendation_groups = [
                    ImportBatchRecommendationGroupRead.model_validate(g)
                    for g in batch.recommendation_groups
                ]
            else:
                logger.info(
                    "Recommendations cache miss batch_id=%s review_item_count=%d force_refresh=%s",
                    batch_id,
                    len(items),
                    force_refresh,
                )
        logger.info(
            "Listed batch review items batch_id=%s user_id=%s raw_candidates=%d review_items=%d include_recommendations=%s force_refresh=%s recommendation_groups=%d elapsed_ms=%.1f",
            batch_id,
            None,
            len(candidates),
            len(items),
            include_recommendations,
            force_refresh,
            len(recommendation_groups),
            batch_ops.elapsed_ms(started_at),
        )
        return ImportBatchReviewListResponse(
            total=len(items), items=items, recommendation_groups=recommendation_groups
        )

    async def _build_review_items_from_candidates(
        self, candidates: list[ImportBatchItem], *, include_suggestions: bool = False
    ) -> tuple[list[ImportBatchReviewItemRead], list[ImportBatchItem]]:
        return await batch_ops.build_review_items_from_candidates(
            self._db, candidates, include_suggestions=include_suggestions
        )

    async def precompute_review_suggestions_for_media(
        self, media_id: uuid.UUID
    ) -> bool:
        media = await self._load_review_media(media_id)
        if media is None:
            return False
        if not self._media_needs_missing_name_review(media):
            return False
        if not await self._is_library_classification_enabled():
            return False
        result = await self._library_enrichment.enrich_media(media.id, apply=True)
        refreshed_media = await self._load_review_media(media.id) or media
        self._store_review_suggestions_from_result(refreshed_media, result)
        await self._invalidate_recommendation_groups_for_media(refreshed_media.id)
        await self._db.commit()
        return True

    async def _is_library_classification_enabled(self) -> bool:
        return await batch_ops.is_library_classification_enabled(self._db)

    async def _load_review_media(self, media_id: uuid.UUID) -> Media | None:
        return await batch_ops.load_review_media(self._db, media_id)

    def _store_review_suggestions_from_result(self, media: Media, result: Any) -> None:
        batch_ops.store_review_suggestions_from_result(media, result)

    def _media_needs_missing_name_review(self, media: Media) -> bool:
        return batch_ops.media_needs_missing_name_review(media)

    def _cached_review_suggestions(
        self, raw: object
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return batch_ops.cached_review_suggestions(raw)

    async def _invalidate_recommendation_groups_for_media(
        self, media_id: uuid.UUID
    ) -> None:
        await batch_ops.invalidate_recommendation_groups_for_media(self._db, media_id)

    async def _load_deduped_review_candidates_for_user(
        self,
    ) -> list[ImportBatchItem]:
        candidates = await ImportBatchItemRepository(
            self._db
        ).list_all_review_candidates_for_user(batch_types=[BatchType.upload])
        _, review_candidates = await self._build_review_items_from_candidates(
            candidates
        )
        deduped_candidates: list[ImportBatchItem] = []
        seen_media_ids: set[uuid.UUID] = set()
        for candidate in review_candidates:
            media = candidate.media
            if media is None or media.id in seen_media_ids:
                continue
            seen_media_ids.add(media.id)
            deduped_candidates.append(candidate)
        return deduped_candidates

    async def _merged_review_batch_needs_refresh(
        self, merged_batch: ImportBatch
    ) -> bool:
        deduped_candidates = await self._load_deduped_review_candidates_for_user()
        return await batch_ops.merged_review_batch_needs_refresh(
            self._db, merged_batch, deduped_candidates
        )

    async def _refresh_merged_review_batch(self, merged_batch: ImportBatch) -> None:
        deduped_candidates = await self._load_deduped_review_candidates_for_user()
        await batch_ops.refresh_merged_review_batch(
            self._db, merged_batch, deduped_candidates
        )

    async def _build_recommendation_groups(
        self,
        review_items: list[ImportBatchReviewItemRead],
        candidates: list[ImportBatchItem],
    ) -> list[ImportBatchRecommendationGroupRead]:
        return await rec_ops.build_recommendation_groups(
            self._db, self._similarity, review_items, candidates
        )

    async def _build_entity_name_groups(
        self,
        candidates: list[ImportBatchItem],
        review_item_by_media_id: dict[uuid.UUID, ImportBatchReviewItemRead],
        group_index_start: int,
    ) -> tuple[list[ImportBatchRecommendationGroupRead], set[uuid.UUID]]:
        return await rec_ops.build_entity_name_groups(
            self._db,
            self._similarity,
            candidates,
            review_item_by_media_id,
            group_index_start,
        )

    async def _build_similarity_groups(
        self,
        candidates: list[ImportBatchItem],
        review_item_by_media_id: dict[uuid.UUID, ImportBatchReviewItemRead],
        group_index_start: int,
    ) -> list[ImportBatchRecommendationGroupRead]:
        return await rec_ops.build_similarity_groups(
            self._db,
            self._similarity,
            candidates,
            review_item_by_media_id,
            group_index_start,
        )

    def _candidate_pairs_from_shared_signals(
        self,
        candidates: list[ImportBatchItem],
        batch_tag_counts: Counter[str],
    ) -> list[tuple[ImportBatchItem, ImportBatchItem]]:
        return rec_ops.candidate_pairs_from_shared_signals(
            self._similarity, candidates, batch_tag_counts
        )

    async def _build_recommendation_group(
        self,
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
        return await rec_ops.build_recommendation_group(
            self._db,
            self._similarity,
            candidates,
            review_item_by_media_id,
            pair_scores,
            group_index,
            extra_character_suggestions=extra_character_suggestions,
            extra_series_suggestions=extra_series_suggestions,
            confidence_override=confidence_override,
        )

    async def _collect_suggestions(
        self,
        sources: list[SuggestionSource],
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return await rec_ops.collect_suggestions(sources)

    async def _infer_entity_suggestions_from_library(
        self, candidates: list[ImportBatchItem], entity_type: MediaEntityType
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return await rec_ops.infer_entity_suggestions_from_library(
            self._db, self._similarity, candidates, entity_type
        )

    async def _infer_series_suggestions_from_characters(
        self, character_names: list[str]
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return await rec_ops.infer_series_suggestions_from_characters(
            self._db, character_names
        )

    async def _build_name_suggestions(
        self,
        candidates: list[ImportBatchItem],
        entity_type: MediaEntityType,
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return await rec_ops.build_name_suggestions(
            self._similarity, candidates, entity_type
        )

    def _merge_suggestions(
        self,
        primary: list[ImportBatchRecommendationSuggestionRead],
        secondary: list[ImportBatchRecommendationSuggestionRead],
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return rec_ops.merge_suggestions(primary, secondary)

    def _build_named_suggestions(
        self,
        names: list[str],
    ) -> list[ImportBatchRecommendationSuggestionRead]:
        return rec_ops.build_named_suggestions(names)

    def _best_suggested_entity_name(
        self,
        suggestions: list[ImportBatchRecommendationSuggestionRead],
        *,
        min_confidence: float = 0.5,
    ) -> str | None:
        return rec_ops.best_suggested_entity_name(
            suggestions, min_confidence=min_confidence
        )

    def _build_shared_signals(
        self, candidates: list[ImportBatchItem]
    ) -> list[ImportBatchRecommendationSignalRead]:
        return rec_ops.build_shared_signals(self._similarity, candidates)

    def _pair_similarity(
        self,
        left: ImportBatchItem,
        right: ImportBatchItem,
        batch_tag_counts: Counter[str],
        batch_size: int,
    ) -> float:
        return self._similarity.pair_similarity(
            left, right, batch_tag_counts, batch_size
        )

    def _iter_groupable_tags(
        self,
        candidate: ImportBatchItem,
        *,
        include_common: bool = False,
    ) -> list[tuple[str, object, float]]:
        return self._similarity.iter_groupable_tags(
            candidate, include_common=include_common
        )

    def _tag_weight_map(
        self,
        candidate: ImportBatchItem,
        batch_tag_counts: Counter[str],
        batch_size: int,
    ) -> dict[str, float]:
        return self._similarity.tag_weight_map(candidate, batch_tag_counts, batch_size)

    def _shared_tag_weights(
        self, candidates: list[ImportBatchItem]
    ) -> dict[int, float]:
        return self._similarity.shared_tag_weights(candidates)

    def _entity_tokens(self, media) -> set[str]:
        return self._similarity.entity_tokens(media)

    def _ocr_tokens(self, text: str | None) -> set[str]:
        return self._similarity.ocr_tokens(text)

    def _result_rows(self, result: Any) -> list[Any]:
        return rec_ops.result_rows(result)


__all__ = [
    "ImportBatchItemRepository",
    "ImportBatchRepository",
    "ProcessingService",
]
