import uuid
from datetime import datetime
from pydantic import BaseModel, Field, model_validator


class MediaBatchUpdate(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    deleted: bool | None = None
    favorited: bool | None = None
    metadata_review_dismissed: bool | None = None

    @model_validator(mode="after")
    def validate_non_empty(self):
        if (
            self.deleted is None
            and self.favorited is None
            and self.metadata_review_dismissed is None
        ):
            raise ValueError("At least one mutation must be provided")
        return self


class BulkResult(BaseModel):
    processed: int
    skipped: int


class MediaIdsRequest(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)


# Downloads stream straight from disk, so they can cover far larger selections
# than the bulk mutation endpoints.
MAX_DOWNLOAD_ITEMS = 20000


class MediaDownloadRequest(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_DOWNLOAD_ITEMS)


class DownloadLinkResponse(BaseModel):
    url: str = Field(description="Relative URL that streams the ZIP archive without an Authorization header.")
    expires_at: datetime


class TaggingJobQueuedResponse(BaseModel):
    queued: int


class MediaEntityBatchUpdate(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    character_names: list[str] | None = None
    series_names: list[str] | None = None

    @model_validator(mode="after")
    def validate_non_empty(self):
        if self.character_names is None and self.series_names is None:
            raise ValueError("At least one entity field must be provided")
        return self


class MediaAnnotationBatchUpdate(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    add_tags: list[str] = Field(default_factory=list)
    remove_tags: list[str] = Field(default_factory=list)
    add_character_names: list[str] = Field(default_factory=list)
    remove_character_names: list[str] = Field(default_factory=list)
    add_series_names: list[str] = Field(default_factory=list)
    remove_series_names: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_non_empty(self):
        if not any(
            (
                self.add_tags,
                self.remove_tags,
                self.add_character_names,
                self.remove_character_names,
                self.add_series_names,
                self.remove_series_names,
            )
        ):
            raise ValueError("At least one annotation mutation must be provided")
        return self
