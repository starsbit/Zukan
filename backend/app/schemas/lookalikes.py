from __future__ import annotations

import uuid

from pydantic import BaseModel, Field, model_validator

from .media import MediaRead

MAX_GROUP_ACTION_ITEMS = 500


class LookalikeGroup(BaseModel):
    key: str = Field(description="Stable id of the group: the smallest member id.")
    items: list[MediaRead]
    suggested_keep_id: uuid.UUID = Field(
        description="Best copy to keep: favorited first, then most pixels, then largest file, then oldest."
    )
    same_dimensions: bool = Field(
        description="All members have the same width and height (variants or re-encodes of one picture)."
    )
    max_distance: int = Field(description="Largest pHash distance between linked members (0-64).")


class LookalikeGroupPage(BaseModel):
    total_groups: int
    total_items: int
    pending_fingerprints: int = Field(
        description="Active media that still have no fingerprint; they join groups once the background backfill reaches them."
    )
    offset: int
    limit: int
    groups: list[LookalikeGroup]


class LookalikeKeepRequest(BaseModel):
    keep_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_GROUP_ACTION_ITEMS)
    trash_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_GROUP_ACTION_ITEMS)

    @model_validator(mode="after")
    def _disjoint(self) -> "LookalikeKeepRequest":
        if set(self.keep_ids) & set(self.trash_ids):
            raise ValueError("keep_ids and trash_ids must not overlap")
        return self


class LookalikeKeepResult(BaseModel):
    kept_id: uuid.UUID = Field(description="The kept media that received albums, favorite and sources of the trashed copies.")
    trashed: int
    albums_merged: int
    sources_merged: int
    favorite_merged: bool


class LookalikeIgnoreRequest(BaseModel):
    media_ids: list[uuid.UUID] = Field(min_length=2, max_length=MAX_GROUP_ACTION_ITEMS)


class StackCreateRequest(BaseModel):
    cover_id: uuid.UUID
    media_ids: list[uuid.UUID] = Field(
        min_length=1,
        max_length=MAX_GROUP_ACTION_ITEMS,
        description="Media to stack under the cover. The cover may be included; it is skipped.",
    )


class StackRead(BaseModel):
    cover_id: uuid.UUID
    items: list[MediaRead] = Field(description="Cover first, then the stacked variants (oldest first).")
