from __future__ import annotations
import uuid
from backend.app.models.media import Media
from backend.app.schemas import MediaMetadata, MediaRead
from backend.app.utils.media_classification import (
    effective_nsfw_value,
    effective_sensitive_value,
)


def build_media_metadata(media: Media) -> MediaMetadata:
    return MediaMetadata(
        file_size=media.file_size,
        width=media.width,
        height=media.height,
        duration_seconds=media.duration_seconds,
        frame_count=media.frame_count,
        mime_type=media.mime_type,
        captured_at=media.captured_at or media.uploaded_at,
    )


def build_media_read(
    media: Media,
    is_favorited: bool,
    tag_names: list[str] | None = None,
    stack_count: int = 0,
) -> MediaRead:
    return MediaRead(
        id=media.id,
        stack_id=getattr(media, "stack_id", None),
        stack_count=stack_count,
        filename=media.filename,
        file_status=getattr(media, "file_status", None) or "available",
        original_filename=media.original_filename,
        media_type=media.media_type,
        metadata=build_media_metadata(media),
        version=media.version,
        tags=tag_names
        if tag_names is not None
        else sorted((mt.tag.name for mt in media.media_tags)),
        ocr_text=media.ocr_text,
        ocr_text_override=media.ocr_text_override,
        metadata_review_dismissed=bool(media.metadata_review_dismissed),
        is_nsfw=effective_nsfw_value(media),
        is_sensitive=effective_sensitive_value(media),
        is_nsfw_override=getattr(media, "is_nsfw_override", None),
        is_sensitive_override=getattr(media, "is_sensitive_override", None),
        tagging_status=media.tagging_status,
        tagging_error=media.tagging_error,
        thumbnail_status=media.thumbnail_status,
        poster_status=media.poster_status,
        uploaded_at=media.uploaded_at,
        deleted_at=media.deleted_at,
        is_favorited=is_favorited,
        preview_width=getattr(media, "preview_width", None),
        preview_height=getattr(media, "preview_height", None),
        dominant_color=getattr(media, "dominant_color", None),
        has_preview=bool(getattr(media, "preview_path", None)),
    )


def enrich_media(
    rows: list[Media],
    favorited: set[uuid.UUID],
    tag_names_map: dict[uuid.UUID, list[str]] | None = None,
    stack_counts: dict[uuid.UUID, int] | None = None,
) -> list[MediaRead]:
    return [
        build_media_read(
            row,
            row.id in favorited,
            tag_names_map.get(row.id, []) if tag_names_map is not None else None,
            (stack_counts or {}).get(row.id, 0),
        )
        for row in rows
    ]
