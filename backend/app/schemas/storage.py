import uuid
from pydantic import BaseModel, ConfigDict, Field


class StorageSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    generated_dir: str | None = Field(default=None, min_length=1, max_length=512)
    ingest_dir: str | None = Field(default=None, min_length=1, max_length=512)
    ingest_interval_seconds: int | None = Field(default=None, ge=0)


class Destination(BaseModel):
    model_config = ConfigDict(extra="forbid")
    root: str = Field(min_length=1, max_length=1024)


class MaintenanceCleanup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    media_ids: list[uuid.UUID] = Field(min_length=1, max_length=10000)
    root: str
    root_identity: str | None
    confirm_permanent_deletion: bool
