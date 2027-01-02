from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, field_validator

from backend.app.models.media import MediaType
from backend.app.schemas.media import MediaMetadataFilter
from backend.app.schemas.tags import NsfwFilter, SensitiveFilter, TagFilterMode


class SmartAlbumQuery(BaseModel):
    """A saved search: the same parameters as GET /media/search (minus paging)."""

    tag: list[str] = Field(default_factory=list)
    character_name: list[str] = Field(default_factory=list)
    series_name: list[str] = Field(default_factory=list)
    exclude_tag: list[str] = Field(default_factory=list)
    mode: TagFilterMode = TagFilterMode.AND
    character_mode: TagFilterMode = TagFilterMode.AND
    series_mode: TagFilterMode = TagFilterMode.AND
    nsfw: NsfwFilter = NsfwFilter.DEFAULT
    sensitive: SensitiveFilter = SensitiveFilter.DEFAULT
    status: str | None = None
    favorited: bool | None = None
    media_type: list[MediaType] = Field(default_factory=list)
    ocr_text: str | None = Field(default=None, max_length=500)
    sort_by: Literal["captured_at", "uploaded_at", "filename", "file_size"] = "captured_at"
    sort_order: Literal["asc", "desc"] = "desc"
    captured_year: int | None = None
    captured_month: int | None = Field(default=None, ge=1, le=12)
    captured_day: int | None = Field(default=None, ge=1, le=31)
    captured_after: datetime | None = None
    captured_before: datetime | None = None
    captured_before_year: int | None = None
    uploaded_year: int | None = None
    uploaded_month: int | None = Field(default=None, ge=1, le=12)
    uploaded_day: int | None = Field(default=None, ge=1, le=31)
    uploaded_after: datetime | None = None
    uploaded_before: datetime | None = None
    uploaded_before_year: int | None = None

    model_config = {"extra": "ignore"}

    @field_validator("tag", "character_name", "series_name", "exclude_tag", "media_type", mode="before")
    @classmethod
    def _as_list(cls, value):
        if value is None:
            return []
        if isinstance(value, (str, bytes)):
            return [value]
        return value

    @field_validator("tag", "character_name", "series_name", "exclude_tag")
    @classmethod
    def _clean(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(v.strip() for v in values if v and v.strip()))[:50]

    def has_filter(self) -> bool:
        data = self.model_dump(exclude={"sort_by", "sort_order"}, exclude_defaults=True)
        return bool(data)

    def metadata_filter(self) -> MediaMetadataFilter:
        return MediaMetadataFilter(
            **{name: getattr(self, name) for name in MediaMetadataFilter.model_fields}
        )

    def check(self) -> SmartAlbumQuery:
        """Raise ValueError when the search could not be run."""
        self.metadata_filter()
        return self

    def is_runnable(self) -> bool:
        try:
            self.check()
        except ValueError:
            return False
        return True

    def stored(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_defaults=True)


# Checked when it is saved, not when it is read back: an album saved with a
# broken search before this check existed has to stay listable and editable.
SavedSearch = Annotated[SmartAlbumQuery, AfterValidator(SmartAlbumQuery.check)]


class AlbumCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    is_nsfw: bool = False
    smart_query: SavedSearch | None = Field(
        default=None,
        description="Makes this a smart album: it always shows whatever matches this saved search.",
    )

    model_config = {
        "json_schema_extra": {
            "example": {
                "name": "Fate/stay night",
                "description": "Images related to Fate/stay night.",
            }
        }
    }


class AlbumUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    cover_media_id: uuid.UUID | None = None
    is_nsfw: bool | None = None
    smart_query: SavedSearch | None = Field(
        default=None,
        description="Replace the saved search of a smart album; null turns it back into a normal album.",
    )
    version: int | None = Field(default=None, description="Current version of the resource for optimistic locking.")

    model_config = {
        "json_schema_extra": {
            "example": {
                "name": "Fate/stay night",
                "description": "Images related to Fate/stay night.",
                "version": 4,
            }
        }
    }


class AlbumPreviewMedia(BaseModel):
    id: uuid.UUID


class AlbumRead(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None = None
    cover_media_id: uuid.UUID | None = None
    preview_media: list[AlbumPreviewMedia] = Field(default_factory=list)
    is_nsfw: bool = False
    smart_query: dict[str, Any] | None = Field(
        default=None,
        description="Saved search of a smart album (GET /media/search parameters); null for normal albums.",
    )
    media_count: int = 0
    version: int
    created_at: datetime
    updated_at: datetime
    model_config = {
        "from_attributes": True,
        "json_schema_extra": {
            "example": {
                "id": "05dc6c4d-a955-4f90-bf2d-7e6b5bc93574",
                "owner": {
                    "id": "fe1db6af-8f07-4b07-85cd-5676d7f7aa19",
                    "username": "Saber",
                },
                "name": "Fate/stay night",
                "description": "Images related to Fate/stay night.",
                "cover_media_id": "0f729258-8c26-4d04-aa95-d33f0bcfb6b8",
                "preview_media": [
                    {"id": "0f729258-8c26-4d04-aa95-d33f0bcfb6b8"},
                    {"id": "3387d261-c924-49d5-a6ca-b682482880d8"},
                ],
                "media_count": 42,
                "version": 4,
                "created_at": "2026-03-20T07:05:11Z",
                "updated_at": "2026-03-24T15:44:03Z",
            }
        },
    }


class AlbumListResponse(BaseModel):
    total: int = Field(description="Total number of albums matching the current filters.")
    next_cursor: str | None = Field(
        default=None,
        description="Opaque cursor for fetching the next page. Keep filters and sort parameters unchanged between requests.",
    )
    has_more: bool = Field(description="Whether there are additional items after this page.")
    page_size: int = Field(description="Number of albums returned per page.")
    items: list[AlbumRead]
