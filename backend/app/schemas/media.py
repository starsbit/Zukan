import uuid
from datetime import MAXYEAR, MINYEAR, datetime, timezone
from enum import Enum
from pydantic import BaseModel, Field, model_validator
from backend.app.models.media import MediaType, ProcessingStatus, TaggingStatus
from backend.app.schemas.relations import (
    EntityCreate,
    EntityRead,
    ExternalRefCreate,
    ExternalRefRead,
)
from backend.app.schemas.tags import TagWithConfidence


class MediaMetadata(BaseModel):
    file_size: int | None = Field(default=None, description="Original file size in bytes.")
    width: int | None = Field(default=None, description="Display width in pixels.")
    height: int | None = Field(default=None, description="Display height in pixels.")
    duration_seconds: float | None = Field(default=None, description="Duration in seconds for animated media.")
    frame_count: int | None = Field(default=None, description="Frame count for animated media when known.")
    mime_type: str | None = Field(default=None, description="Detected MIME type for the media.")
    captured_at: datetime = Field(description="Best-known timestamp for when the media was captured or created.")


class MediaMetadataUpdate(BaseModel):
    captured_at: datetime | None = Field(
        default=None,
        description="Manual capture timestamp override. Send null to reset it to the upload timestamp.",
    )


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)


class MediaMetadataFilter(BaseModel):
    captured_year: int | None = Field(default=None, description="Filter media by the captured year metadata.")
    captured_month: int | None = Field(default=None, ge=1, le=12, description="Filter media by captured month metadata.")
    captured_day: int | None = Field(default=None, ge=1, le=31, description="Filter media by captured day metadata.")
    captured_after: datetime | None = Field(default=None, description="Filter media captured on or after this timestamp.")
    captured_before: datetime | None = Field(default=None, description="Filter media captured on or before this timestamp.")
    captured_before_year: int | None = Field(
        default=None,
        description="Filter media captured before the given year. Useful for on-this-day style lookups.",
    )
    uploaded_year: int | None = Field(default=None, description="Filter media by the upload year.")
    uploaded_month: int | None = Field(default=None, ge=1, le=12, description="Filter media by upload month.")
    uploaded_day: int | None = Field(default=None, ge=1, le=31, description="Filter media by upload day.")
    uploaded_after: datetime | None = Field(default=None, description="Filter media uploaded on or after this timestamp.")
    uploaded_before: datetime | None = Field(default=None, description="Filter media uploaded on or before this timestamp.")
    uploaded_before_year: int | None = Field(
        default=None,
        description="Filter media uploaded before the given year.",
    )

    @model_validator(mode="after")
    def validate_date_filters(self):
        for name, last_year in (
            # These two also need the first day of the following year.
            ("captured_year", MAXYEAR - 1),
            ("uploaded_year", MAXYEAR - 1),
            ("captured_before_year", MAXYEAR),
            ("uploaded_before_year", MAXYEAR),
        ):
            year = getattr(self, name)
            if year is not None and not MINYEAR <= year <= last_year:
                raise ValueError(f"{name} is out of range")
        if self.captured_month is not None and self.captured_day is not None:
            try:
                datetime(self.captured_year or 2000, self.captured_month, self.captured_day)
            except ValueError as exc:
                raise ValueError("Invalid captured month/day combination") from exc
        if self.captured_after is not None and self.captured_before is not None and _as_utc(self.captured_after) > _as_utc(self.captured_before):
            raise ValueError("captured_after must be before or equal to captured_before")
        if self.uploaded_month is not None and self.uploaded_day is not None:
            try:
                datetime(self.uploaded_year or 2000, self.uploaded_month, self.uploaded_day)
            except ValueError as exc:
                raise ValueError("Invalid uploaded month/day combination") from exc
        if self.uploaded_after is not None and self.uploaded_before is not None and _as_utc(self.uploaded_after) > _as_utc(self.uploaded_before):
            raise ValueError("uploaded_after must be before or equal to uploaded_before")
        return self


class MediaRead(BaseModel):
    id: uuid.UUID
    file_status: str = "available"
    stack_id: uuid.UUID | None = Field(
        default=None,
        description="Cover of the look-alike stack this media is stacked under, if any.",
    )
    stack_count: int = Field(
        default=0,
        description="Number of active variants stacked under this media (0 when it is no stack cover).",
    )
    filename: str
    original_filename: str | None = None
    media_type: MediaType = MediaType.IMAGE
    metadata: MediaMetadata
    version: int
    uploaded_at: datetime
    deleted_at: datetime | None = None
    tags: list[str] = Field(description="All tags currently stored for the media.")
    ocr_text_override: str | None = Field(
        default=None,
        description="User-supplied transcript or OCR correction. Takes precedence over system-derived ocr_text.",
    )
    metadata_review_dismissed: bool = Field(
        default=False,
        description="Whether this media has been explicitly dismissed from missing metadata review flows.",
    )
    is_nsfw: bool = Field(
        description="Effective NSFW classification for this media after applying any manual override."
    )
    is_sensitive: bool = Field(
        default=False,
        description="Effective sensitive classification for this media after applying any manual override.",
    )
    is_nsfw_override: bool | None = Field(
        default=None,
        description="Manual NSFW override. Null means automatic classification is in effect.",
    )
    is_sensitive_override: bool | None = Field(
        default=None,
        description="Manual sensitive override. Null means automatic classification is in effect.",
    )
    tagging_status: TaggingStatus = Field(
        description="Current AI tagging lifecycle state. One of: pending, processing, done, failed."
    )
    tagging_error: str | None = Field(
        default=None, description="Last tagging failure message, if any."
    )
    thumbnail_status: ProcessingStatus = Field(
        description="Current thumbnail generation lifecycle state. One of: pending, processing, done, failed, not_applicable."
    )
    poster_status: ProcessingStatus = Field(
        default=ProcessingStatus.PENDING,
        description="Current poster generation lifecycle state for animated media.",
    )
    ocr_text: str | None = Field(
        default=None,
        description="System-derived OCR text. Read-only; set by the OCR pipeline.",
    )
    is_favorited: bool = Field(
        default=False,
        description="Whether the current user has favorited this media item.",
    )
    preview_width: int | None = Field(
        default=None,
        description="Width in pixels of the generated display preview, when available.",
    )
    preview_height: int | None = Field(
        default=None,
        description="Height in pixels of the generated display preview, when available.",
    )
    dominant_color: str | None = Field(
        default=None,
        description="Dominant hex color (#rrggbb) extracted from the media.",
    )
    has_preview: bool = Field(
        default=False,
        description="Whether a dedicated display preview image has been generated.",
    )


class RelatedMediaRead(MediaRead):
    similarity: float = Field(ge=0.0, le=1.0, description="Cosine similarity score relative to the inspected media.")


class SimilarMediaPage(BaseModel):
    next_cursor: str | None = Field(
        default=None,
        description="Opaque cursor for fetching the next page of similar media.",
    )
    has_more: bool = Field(description="Whether there are additional items after this page.")
    page_size: int = Field(description="Number of items requested per page.")
    items: list[RelatedMediaRead] = Field(
        description="Accessible media ordered from most to least similar."
    )


class MediaDetail(MediaRead):
    tag_details: list[TagWithConfidence] = Field(
        default_factory=list,
        description="Detailed tag payload including category metadata and confidence scores.",
    )
    external_refs: list[ExternalRefRead] = Field(
        default_factory=list,
        description="External references linking this media to known providers.",
    )
    entities: list[EntityRead] = Field(
        default_factory=list,
        description="Entity annotations for this media (e.g. identified characters).",
    )
    related_posts: list[RelatedMediaRead] = Field(
        default_factory=list,
        description="Accessible media items related to this item by persisted embedding similarity.",
    )
    model_config = {
        "json_schema_extra": {
            "example": {
                "id": "0f729258-8c26-4d04-aa95-d33f0bcfb6b8",
                "filename": "2026-03-24_15-07-11.webp",
                "original_filename": "saberalterburger.webp",
                "media_type": "image",
                "metadata": {
                    "file_size": 253114,
                    "width": 1920,
                    "height": 1080,
                    "duration_seconds": None,
                    "frame_count": None,
                    "mime_type": "image/webp",
                    "captured_at": "2026-03-24T15:07:11Z",
                },
                "version": 5,
                "uploaded_at": "2026-03-24T15:07:13Z",
                "deleted_at": None,
                "tags": ["Saber", "white hair", "cat", "burger"],
                "ocr_text_override": None,
                "is_nsfw": False,
                "is_sensitive": False,
                "is_nsfw_override": None,
                "is_sensitive_override": None,
                "tagging_status": "done",
                "tagging_error": None,
                "thumbnail_status": "done",
                "poster_status": "not_applicable",
                "ocr_text": "Some text in the image here",
                "is_favorited": False,
                "tag_details": [
                    {
                        "name": "street",
                        "category": 0,
                        "category_name": "general",
                        "category_key": "general",
                        "confidence": 0.96,
                    }
                ],
                "external_refs": [
                    {
                        "provider": "pixiv",
                        "external_id": "987654",
                        "url": "https://www.pixiv.net/en/artworks/75453892",
                    }
                ],
                "entities": [
                    {
                        "entity_type": "character",
                        "entity_id": None,
                        "name": "Saber (Alter)",
                        "role": "primary",
                        "source": "manual",
                        "confidence": 0.93,
                    }
                ],
                "related_posts": [],
            }
        }
    }


class MediaListState(str, Enum):
    ACTIVE = "active"
    TRASHED = "trashed"


class TagPredictionImport(BaseModel):
    name: str = Field(min_length=1, max_length=512)
    category: int
    confidence: float = Field(ge=0.0, le=1.0)


class TaggingResultImport(BaseModel):
    predictions: list[TagPredictionImport] = Field(
        description="Raw tagger predictions. The server applies the owner's confidence threshold; rating predictions (category 9) are always kept."
    )
    is_nsfw: bool
    is_sensitive: bool = False


class MediaUpdate(BaseModel):
    tags: list[str] | None = Field(
        default=None,
        description="Complete replacement tag list. Omit field to keep unchanged; send empty array to clear all tags; send populated array to replace all tags.",
    )
    entities: list[EntityCreate] | None = Field(
        default=None,
        description="Complete replacement entity list. Omit field to keep unchanged; send empty array to clear all entities; send populated array to replace all entities.",
    )
    metadata: MediaMetadataUpdate | None = None
    deleted: bool | None = Field(
        default=None,
        description="Whether the media should be in the trash. Omit to keep deletion state unchanged.",
    )
    favorited: bool | None = Field(
        default=None,
        description="Whether the media should be favorited for the current user. Omit to keep favorite state unchanged.",
    )
    ocr_text_override: str | None = Field(
        default=None,
        description="User-supplied transcript or OCR correction. Send null to clear. Omit to keep unchanged.",
    )
    metadata_review_dismissed: bool | None = Field(
        default=None,
        description="Whether this media should be excluded from missing metadata review flows.",
    )
    external_refs: list[ExternalRefCreate] | None = Field(
        default=None,
        description="Complete replacement list of external references. Omit field to keep unchanged; send empty array to clear all refs; send populated array to replace all refs.",
    )
    is_nsfw_override: bool | None = Field(
        default=None,
        description="Manual NSFW override. Send true/false to force a value, or null to clear the override.",
    )
    is_sensitive_override: bool | None = Field(
        default=None,
        description="Manual sensitive override. Send true/false to force a value, or null to clear the override.",
    )
    version: int | None = Field(
        default=None,
        description="Current version of the resource for optimistic locking.",
    )
    model_config = {
        "json_schema_extra": {
            "example": {
                "tags": ["Saber", "Sakura", "Rin"],
                "entities": [
                    {
                        "entity_type": "character",
                        "entity_id": None,
                        "name": "Saber",
                        "role": "primary",
                        "confidence": 0.98,
                    }
                ],
                "external_refs": [
                    {
                        "provider": "pixiv",
                        "external_id": "75453892",
                        "url": "https://www.pixiv.net/en/artworks/75453892",
                    }
                ],
                "metadata": {"captured_at": "2026-03-24T15:07:11Z"},
                "favorited": True,
                "ocr_text_override": "Other text because I did not like the one in the image",
                "is_nsfw_override": True,
                "is_sensitive_override": None,
                "version": 5,
            }
        }
    }

    @model_validator(mode="after")
    def validate_non_empty(self):
        mutable_fields = set(self.model_fields_set)
        if "metadata" in mutable_fields and self.metadata is not None and not self.metadata.model_fields_set:
            raise ValueError("metadata must include at least one mutable field")
        if not mutable_fields:
            raise ValueError("At least one mutable field must be provided")
        return self


class MediaCursorPage(BaseModel):
    total: int | None = Field(
        default=None,
        description="Total number of media items matching the current filters. Null when include_total=false.",
    )
    next_cursor: str | None = Field(
        default=None,
        description="Opaque cursor for fetching the next page. Keep filters and sort parameters unchanged between requests.",
    )
    has_more: bool = Field(description="Whether there are additional items after this page.")
    page_size: int = Field(description="Number of items returned per page.")
    items: list[MediaRead] = Field(description="Media returned for the current page.")


class TimelineBucket(BaseModel):
    year: int = Field(description="Year component of the bucket.")
    month: int = Field(description="Month component of the bucket (1–12).")
    count: int = Field(description="Number of media items captured in this year/month.")


class MediaTimeline(BaseModel):
    buckets: list[TimelineBucket] = Field(
        description="Year/month buckets sorted newest-first. Use these to render the sidebar without loading media.",
    )
