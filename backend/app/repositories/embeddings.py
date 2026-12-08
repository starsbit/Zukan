from __future__ import annotations
from dataclasses import dataclass
import uuid
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.models.auth import User
from backend.app.models.embeddings import MediaEmbedding
from backend.app.database.vector import _vector_literal
from backend.app.utils.media_classification import hides_nsfw, hides_sensitive


@dataclass(frozen=True)
class MediaNeighbor:
    media_id: uuid.UUID
    similarity: float
    distance: float = 0.0


ACCESSIBLE_NEIGHBOR_PAGE_SQL = """
WITH target AS (
    SELECT embedding
    FROM media_embeddings
    WHERE media_id = :media_id
      AND model_version = :model_version
),
ranked AS (
    SELECT
        neighbors.media_id AS media_id,
        neighbors.embedding <=> target.embedding AS distance
    FROM target
    JOIN media_embeddings AS neighbors
      ON neighbors.model_version = :model_version
     AND neighbors.media_id != :media_id
    JOIN media AS candidate
      ON candidate.id = neighbors.media_id
    WHERE candidate.deleted_at IS NULL
      AND (
        CAST(:max_distance AS double precision) IS NULL
        OR (neighbors.embedding <=> target.embedding) <= CAST(:max_distance AS double precision)
      )
      AND (
        :show_nsfw
        OR (
          COALESCE(candidate.is_nsfw_override, candidate.is_nsfw) IS FALSE
          AND NOT EXISTS (
            SELECT 1
            FROM album_media AS nsfw_am
            JOIN albums AS nsfw_album ON nsfw_album.id = nsfw_am.album_id
            WHERE nsfw_am.media_id = candidate.id AND nsfw_album.is_nsfw
          )
        )
      )
      AND (
        :show_sensitive
        OR COALESCE(candidate.is_sensitive_override, candidate.is_sensitive) IS FALSE
      )
)
SELECT media_id, distance
FROM ranked
WHERE CAST(:after_distance AS double precision) IS NULL
   OR (distance, media_id) > (CAST(:after_distance AS double precision), CAST(:after_id AS uuid))
ORDER BY distance, media_id
LIMIT :limit
"""


TWO_STAGE_ACCESSIBLE_NEIGHBOR_PAGE_SQL = """
WITH candidates AS MATERIALIZED (
    SELECT
        media_id,
        model_version,
        (embedding <=> CAST(:target_embedding AS vector)) AS distance
    FROM media_embeddings
    ORDER BY embedding <=> CAST(:target_embedding AS vector)
    LIMIT :candidate_k
),
stats AS (
    SELECT
        COUNT(*)::bigint AS fetched_count,
        MAX(distance) AS max_stage1_distance
    FROM candidates
)
SELECT
    stats.fetched_count AS fetched_count,
    stats.max_stage1_distance AS max_stage1_distance,
    filtered.media_id AS media_id,
    filtered.distance AS distance
FROM stats
LEFT JOIN LATERAL (
    SELECT
        c.media_id AS media_id,
        c.distance AS distance
    FROM candidates AS c
    JOIN media AS candidate
      ON candidate.id = c.media_id
    WHERE c.model_version = :model_version
      AND c.media_id != :media_id
      AND candidate.deleted_at IS NULL
      AND (
        CAST(:max_distance AS double precision) IS NULL
        OR c.distance <= CAST(:max_distance AS double precision)
      )
      AND (
        :show_nsfw
        OR (
          COALESCE(candidate.is_nsfw_override, candidate.is_nsfw) IS FALSE
          AND NOT EXISTS (
            SELECT 1
            FROM album_media AS nsfw_am
            JOIN albums AS nsfw_album ON nsfw_album.id = nsfw_am.album_id
            WHERE nsfw_am.media_id = candidate.id AND nsfw_album.is_nsfw
          )
        )
      )
      AND (
        :show_sensitive
        OR COALESCE(candidate.is_sensitive_override, candidate.is_sensitive) IS FALSE
      )
      AND (
        CAST(:after_distance AS double precision) IS NULL
        OR (c.distance, c.media_id) > (CAST(:after_distance AS double precision), CAST(:after_id AS uuid))
      )
    ORDER BY c.distance ASC, c.media_id ASC
    LIMIT :limit
) AS filtered ON TRUE
ORDER BY filtered.distance ASC NULLS LAST, filtered.media_id ASC NULLS LAST
"""


class MediaEmbeddingRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_by_media_id(self, media_id: uuid.UUID) -> MediaEmbedding | None:
        return await self._db.get(MediaEmbedding, media_id)

    async def get_current_by_media_ids(
        self, *, media_ids: list[uuid.UUID], model_version: str
    ) -> dict[uuid.UUID, MediaEmbedding]:
        if not media_ids:
            return {}
        rows = (
            (
                await self._db.execute(
                    select(MediaEmbedding).where(
                        MediaEmbedding.media_id.in_(media_ids),
                        MediaEmbedding.model_version == model_version,
                    )
                )
            )
            .scalars()
            .all()
        )
        return {row.media_id: row for row in rows}

    async def upsert(
        self, *, media_id: uuid.UUID, embedding: list[float], model_version: str
    ) -> None:
        await self._db.execute(
            text(
                "\n                INSERT INTO media_embeddings (media_id, embedding, model_version)\n                VALUES (:media_id, CAST(:embedding AS vector), :model_version)\n                ON CONFLICT (media_id) DO UPDATE SET\n                    embedding = EXCLUDED.embedding,\n                    model_version = EXCLUDED.model_version,\n                    updated_at = now()\n                "
            ),
            {
                "media_id": media_id,
                "embedding": _vector_literal(embedding),
                "model_version": model_version,
            },
        )

    async def nearest_neighbors(
        self,
        *,
        media_id: uuid.UUID,
        embedding: list[float],
        limit: int,
        model_version: str | None = None,
    ) -> list[MediaNeighbor]:
        model_filter = (
            "AND model_version = :model_version" if model_version is not None else ""
        )
        rows = (
            (
                await self._db.execute(
                    text(
                        f"\n                    SELECT media_id, 1 - (embedding <=> CAST(:embedding AS vector)) AS similarity\n                    FROM media_embeddings\n                    WHERE media_id != :media_id\n                      {model_filter}\n                    ORDER BY embedding <=> CAST(:embedding AS vector)\n                    LIMIT :limit\n                    "
                    ),
                    {
                        "media_id": media_id,
                        "embedding": _vector_literal(embedding),
                        "limit": limit,
                        "model_version": model_version,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [
            MediaNeighbor(
                media_id=row["media_id"], similarity=float(row["similarity"] or 0.0)
            )
            for row in rows
        ]

    async def nearest_neighbors_for_media_ids(
        self,
        *,
        media_ids: list[uuid.UUID],
        limit: int,
        model_version: str,
        exclude_media_ids: list[uuid.UUID] | None = None,
    ) -> dict[uuid.UUID, list[MediaNeighbor]]:
        if not media_ids:
            return {}
        excluded = exclude_media_ids or media_ids
        rows = (
            (
                await self._db.execute(
                    text(
                        "\n                    WITH targets AS (\n                        SELECT media_id AS target_media_id, embedding\n                        FROM media_embeddings\n                        WHERE model_version = :model_version\n                          AND media_id = ANY(CAST(:media_ids AS uuid[]))\n                    )\n                    SELECT\n                        targets.target_media_id AS target_media_id,\n                        neighbors.media_id AS media_id,\n                        1 - (neighbors.embedding <=> targets.embedding) AS similarity\n                    FROM targets\n                    CROSS JOIN LATERAL (\n                        SELECT media_id, embedding\n                        FROM media_embeddings\n                        WHERE model_version = :model_version\n                          AND media_id != ALL(CAST(:excluded_media_ids AS uuid[]))\n                        ORDER BY embedding <=> targets.embedding\n                        LIMIT :limit\n                    ) AS neighbors\n                    "
                    ),
                    {
                        "media_ids": media_ids,
                        "limit": limit,
                        "model_version": model_version,
                        "excluded_media_ids": excluded,
                    },
                )
            )
            .mappings()
            .all()
        )
        grouped: dict[uuid.UUID, list[MediaNeighbor]] = {
            media_id: [] for media_id in media_ids
        }
        for row in rows:
            target_media_id = row["target_media_id"]
            grouped.setdefault(target_media_id, []).append(
                MediaNeighbor(
                    media_id=row["media_id"], similarity=float(row["similarity"] or 0.0)
                )
            )
        return grouped

    async def nearest_accessible_neighbors(
        self,
        *,
        media_id: uuid.UUID,
        user: User,
        limit: int,
        model_version: str,
        min_similarity: float | None = None,
    ) -> list[MediaNeighbor]:
        return await self.accessible_neighbor_page(
            media_id=media_id,
            user=user,
            limit=limit,
            model_version=model_version,
            min_similarity=min_similarity,
        )

    async def accessible_neighbor_page(
        self,
        *,
        media_id: uuid.UUID,
        user: User,
        limit: int,
        model_version: str,
        after: tuple[float, uuid.UUID] | None = None,
        min_similarity: float | None = None,
    ) -> list[MediaNeighbor]:
        if limit <= 0:
            return []

        target_embedding = (
            await self._db.execute(
                text(
                    """
                    SELECT embedding::text
                    FROM media_embeddings
                    WHERE media_id = :media_id
                      AND model_version = :model_version
                    """
                ),
                {"media_id": media_id, "model_version": model_version},
            )
        ).scalar_one_or_none()
        if target_embedding is None:
            return []

        show_nsfw = not hides_nsfw(user)
        show_sensitive = not hides_sensitive(user)
        max_distance = 1.0 - min_similarity if min_similarity is not None else None
        after_distance = after[0] if after else None
        after_id = after[1] if after else None

        first_k = max(limit * 8, 128)
        ladder = [first_k] + [k for k in (512, 2048) if k > first_k]
        bind = self._db.get_bind() if hasattr(self._db, "get_bind") else None
        is_postgres = getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"

        for candidate_k in ladder:
            effective_k = candidate_k
            if is_postgres:
                ef_search = int(min(max(candidate_k, 64), 1000))
                effective_k = min(candidate_k, ef_search)
                await self._db.execute(text(f"SET LOCAL hnsw.ef_search = {ef_search}"))

            result_rows = (
                (
                    await self._db.execute(
                        text(TWO_STAGE_ACCESSIBLE_NEIGHBOR_PAGE_SQL),
                        {
                            "target_embedding": target_embedding,
                            "candidate_k": candidate_k,
                            "media_id": media_id,
                            "model_version": model_version,
                            "max_distance": max_distance,
                            "show_nsfw": show_nsfw,
                            "show_sensitive": show_sensitive,
                            "after_distance": after_distance,
                            "after_id": after_id,
                            "limit": limit,
                        },
                    )
                )
                .mappings()
                .all()
            )
            if not result_rows:
                fetched_count = 0
                max_stage1_distance = None
                rows: list[MediaNeighbor] = []
            else:
                fetched_count = int(result_rows[0]["fetched_count"] or 0)
                raw_max_dist = result_rows[0]["max_stage1_distance"]
                max_stage1_distance = (
                    float(raw_max_dist) if raw_max_dist is not None else None
                )
                rows = [
                    MediaNeighbor(
                        media_id=row["media_id"],
                        similarity=1.0 - float(row["distance"] or 0.0),
                        distance=float(row["distance"] or 0.0),
                    )
                    for row in result_rows
                    if row["media_id"] is not None
                ]

            if (
                fetched_count < effective_k
                or (
                    max_distance is not None
                    and max_stage1_distance is not None
                    and max_stage1_distance > max_distance
                )
                or (
                    len(rows) >= limit
                    and max_stage1_distance is not None
                    and rows[-1].distance < max_stage1_distance
                )
            ):
                return rows[:limit]

        rows = (
            (
                await self._db.execute(
                    text(ACCESSIBLE_NEIGHBOR_PAGE_SQL),
                    {
                        "media_id": media_id,
                        "show_nsfw": show_nsfw,
                        "show_sensitive": show_sensitive,
                        "max_distance": max_distance,
                        "limit": limit,
                        "model_version": model_version,
                        "after_distance": after_distance,
                        "after_id": after_id,
                    },
                )
            )
            .mappings()
            .all()
        )
        return [
            MediaNeighbor(
                media_id=row["media_id"],
                similarity=1.0 - float(row["distance"] or 0.0),
                distance=float(row["distance"] or 0.0),
            )
            for row in rows
        ]
