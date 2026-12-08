from __future__ import annotations

from collections.abc import Iterable
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.app.config import settings
from backend.app.ml.embedding import EMBEDDING_MODEL_VERSION
from backend.app.models.embeddings import MediaEmbedding
from backend.app.models.media import Media, MediaTag, TaggingStatus
from backend.app.models.relations import MediaEntity, MediaEntityType
from backend.app.services.hybrid_similarity import (
    HybridSimilarityScorer,
    MediaSimilarityProfile,
)
from backend.app.storage.io import run_storage_read_io

from .models import (
    CharacterPrototype,
    cosine_similarity,
    normalize_entity_name,
    normalized,
    profile_from_character_prototype,
)


async def build_character_prototypes(
    db: AsyncSession,
    hybrid_similarity: HybridSimilarityScorer,
    *,
    target_media_id: uuid.UUID | None = None,
    exclude_media_ids: set[uuid.UUID] | None = None,
) -> list[CharacterPrototype]:
    excluded_media_ids = set(exclude_media_ids or set())
    if target_media_id is not None:
        excluded_media_ids.add(target_media_id)
    stmt = (
        select(
            MediaEntity.name, MediaEntity.entity_id, Media, MediaEmbedding.embedding
        )
        .join(Media, Media.id == MediaEntity.media_id)
        .join(MediaEmbedding, MediaEmbedding.media_id == Media.id)
        .options(
            selectinload(Media.media_tags).selectinload(MediaTag.tag),
            selectinload(Media.entities),
        )
        .where(
            Media.deleted_at.is_(None),
            Media.tagging_status == TaggingStatus.DONE,
            MediaEmbedding.model_version == EMBEDDING_MODEL_VERSION,
            MediaEntity.entity_type == MediaEntityType.character,
            MediaEntity.source == "manual",
            MediaEntity.name != "",
        )
        .order_by(Media.uploaded_at.desc(), Media.id.desc())
    )
    if excluded_media_ids:
        stmt = stmt.where(Media.id.not_in(excluded_media_ids))
    rows = (await db.execute(stmt)).all()
    prototypes_by_signature: dict[tuple[str, ...], list[CharacterPrototype]] = {}
    used_support_keys: dict[tuple[str, ...], set[str]] = {}
    histograms_by_media_id: dict[uuid.UUID, list[float]] = {}
    for row in rows:
        name = str(row.name or "").strip()
        signature = (normalize_entity_name(name),)
        embedding = getattr(row, "embedding", None)
        if not signature[0] or not embedding:
            continue
        media = row.Media if hasattr(row, "Media") else row[2]
        support_key = str(media.phash or media.id)
        seen_keys = used_support_keys.setdefault(signature, set())
        if support_key in seen_keys:
            continue
        seen_keys.add(support_key)
        vector = normalized(embedding)
        if not vector:
            continue
        prototypes = prototypes_by_signature.setdefault(signature, [])
        best = max(
            prototypes,
            key=lambda prototype: cosine_similarity(vector, prototype.centroid),
            default=None,
        )
        merge_target = (
            best
            if best is not None
            and cosine_similarity(vector, best.centroid)
            >= settings.library_classification_prototype_cluster_similarity
            else None
        )
        if (
            merge_target is None
            and len(prototypes)
            >= settings.library_classification_prototype_max_per_entity
        ):
            continue
        media_id = getattr(media, "id", None)
        if media_id is not None and media_id in histograms_by_media_id:
            color_histogram = histograms_by_media_id[media_id]
        else:
            color_histogram = await run_storage_read_io(
                hybrid_similarity.color_histogram_for_media, media
            )
            if media_id is not None:
                histograms_by_media_id[media_id] = color_histogram
        media_profile = hybrid_similarity.media_profile(
            media, vector, color_histogram=color_histogram
        )
        if merge_target is not None:
            merge_target.centroid = normalized(
                [
                    (
                        merge_target.centroid[index] * len(merge_target.support_keys)
                        + vector[index]
                    )
                    / (len(merge_target.support_keys) + 1)
                    for index in range(min(len(merge_target.centroid), len(vector)))
                ]
            )
            merge_target.support_keys.add(support_key)
            best_profile = profile_from_character_prototype(merge_target)
            merged_profile = hybrid_similarity.prototype_profile(
                [best_profile, media_profile]
            )
            merge_target.tags = merged_profile.tags
            merge_target.color_histogram = merged_profile.color_histogram
            merge_target.series_names = merged_profile.series_names
            continue
        prototypes.append(
            CharacterPrototype(
                names=[name],
                normalized_signature=signature,
                centroid=vector,
                support_keys={support_key},
                entity_id=row.entity_id,
                tags=set(media_profile.tags),
                color_histogram=list(media_profile.color_histogram),
                series_names=set(media_profile.series_names),
            )
        )
    return [
        prototype
        for prototypes in prototypes_by_signature.values()
        for prototype in prototypes
    ]


def build_media_profile(
    hybrid_similarity: HybridSimilarityScorer,
    media: Media,
    embedding: list[float],
    *,
    histograms_by_media_id: dict[uuid.UUID, list[float]] | None = None,
) -> MediaSimilarityProfile:
    if isinstance(histograms_by_media_id, dict):
        media_id = getattr(media, "id", None)
        return hybrid_similarity.media_profile(
            media,
            embedding,
            color_histogram=histograms_by_media_id.get(media_id, []),
        )
    return hybrid_similarity.media_profile(media, embedding)


async def warm_color_histograms(
    hybrid_similarity: HybridSimilarityScorer,
    items: Iterable[Media],
) -> dict[uuid.UUID, list[float]]:
    histograms_by_media_id: dict[uuid.UUID, list[float]] = {}
    for item in items:
        item_id = getattr(item, "id", None)
        if item_id is not None and item_id in histograms_by_media_id:
            continue
        histogram = await run_storage_read_io(
            hybrid_similarity.color_histogram_for_media, item
        )
        if item_id is not None:
            histograms_by_media_id[item_id] = histogram
    return histograms_by_media_id
