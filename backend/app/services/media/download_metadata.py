"""Per-item metadata written into ZIP downloads as ``metadata.json``.

Everything is loaded up front with a few batched queries, because the ZIP is
built in a worker thread that cannot touch the async database session.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.albums import Album, AlbumMedia
from backend.app.models.media import Media
from backend.app.models.relations import MediaEntity, MediaEntityType, MediaExternalRef
from backend.app.models.tags import MediaTag, Tag
from backend.app.schemas import CATEGORY_NAMES
from backend.app.utils.media_classification import (
    effective_nsfw_value,
    effective_sensitive_value,
)

_BATCH = 1000


def _batches(ids: list[uuid.UUID]) -> Iterable[list[uuid.UUID]]:
    for start in range(0, len(ids), _BATCH):
        yield ids[start : start + _BATCH]


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _enum_value(value) -> Any:
    return getattr(value, "value", value)


async def build_download_metadata(
    db: AsyncSession, rows: list[Media]
) -> dict[uuid.UUID, dict[str, Any]]:
    ids = [row.id for row in rows]
    tags: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    entities: dict[uuid.UUID, list[MediaEntity]] = defaultdict(list)
    refs: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    albums: dict[uuid.UUID, list[str]] = defaultdict(list)
    nsfw_album_members: set[uuid.UUID] = set()

    for chunk in _batches(ids):
        for media_id, name, category, confidence in (
            await db.execute(
                select(MediaTag.media_id, Tag.name, Tag.category, MediaTag.confidence)
                .join(Tag, Tag.id == MediaTag.tag_id)
                .where(MediaTag.media_id.in_(chunk))
            )
        ).all():
            tags[media_id].append(
                {
                    "name": name,
                    "category": CATEGORY_NAMES.get(category, "unknown"),
                    "confidence": round(float(confidence), 4) if confidence is not None else None,
                }
            )
        for entity in (
            await db.execute(select(MediaEntity).where(MediaEntity.media_id.in_(chunk)))
        ).scalars():
            entities[entity.media_id].append(entity)
        for ref in (
            await db.execute(select(MediaExternalRef).where(MediaExternalRef.media_id.in_(chunk)))
        ).scalars():
            refs[ref.media_id].append(
                {"provider": ref.provider, "external_id": ref.external_id, "url": ref.url}
            )
        for media_id, album_name, album_nsfw in (
            await db.execute(
                select(AlbumMedia.media_id, Album.name, Album.is_nsfw)
                .join(Album, Album.id == AlbumMedia.album_id)
                .where(AlbumMedia.media_id.in_(chunk))
                .order_by(Album.name)
            )
        ).all():
            albums[media_id].append(album_name)
            if album_nsfw:
                nsfw_album_members.add(media_id)

    result: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        row_entities = entities.get(row.id, [])

        def names(kind: str) -> list[str]:
            return sorted(
                {e.name for e in row_entities if _enum_value(e.entity_type) == kind}
            )

        row_tags = sorted(tags.get(row.id, []), key=lambda t: -(t["confidence"] or 0))
        result[row.id] = {
            "id": str(row.id),
            "original_filename": row.original_filename,
            "media_type": _enum_value(row.media_type),
            "mime_type": row.mime_type,
            "width": row.width,
            "height": row.height,
            "file_size": row.file_size,
            "duration_seconds": row.duration_seconds,
            "captured_at": _iso(row.captured_at),
            "uploaded_at": _iso(row.uploaded_at),
            "is_nsfw": effective_nsfw_value(row) or row.id in nsfw_album_members,
            "is_sensitive": effective_sensitive_value(row),
            "characters": names(MediaEntityType.character.value),
            "series": names(MediaEntityType.series.value),
            "tags": [t["name"] for t in row_tags],
            "tag_details": row_tags,
            "albums": albums.get(row.id, []),
            "external_refs": refs.get(row.id, []),
            "ocr_text": row.ocr_text_override or row.ocr_text,
        }
    return result
