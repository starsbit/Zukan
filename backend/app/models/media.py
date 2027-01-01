import enum
import uuid
from datetime import datetime
from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from backend.app.database import Base
from backend.app.models.tags import MediaTag
from backend.app.models.relations import MediaEntity, MediaExternalRef
from backend.app.models.lookalikes import MediaLookalikeIgnore  # noqa: F401  (registers the table)


class MediaType(str, enum.Enum):
    IMAGE = "image"
    GIF = "gif"
    VIDEO = "video"


class TaggingStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


class ProcessingStatus(str, enum.Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"
    NOT_APPLICABLE = "not_applicable"


class Media(Base):
    __tablename__ = "media"
    __table_args__ = (
        Index(
            "ix_media_ocr_searchable_trgm",
            "ocr_searchable",
            postgresql_using="gin",
            postgresql_ops={"ocr_searchable": "gin_trgm_ops"},
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(512), nullable=True)
    filepath: Mapped[str] = mapped_column(String(1024), nullable=False, unique=True)
    file_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="available", server_default="available"
    )
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=True)
    source_mtime_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=True, index=True)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=True)
    media_type: Mapped[MediaType] = mapped_column(
        Enum(MediaType, name="media_type"), nullable=False, index=True
    )
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    frame_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_nsfw: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    is_sensitive: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, index=True
    )
    is_nsfw_override: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    is_sensitive_override: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    tagging_status: Mapped[TaggingStatus] = mapped_column(
        Enum(TaggingStatus, name="tagging_status_enum"),
        nullable=False,
        default=TaggingStatus.PENDING,
        index=True,
    )
    tagging_error: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    thumbnail_status: Mapped[ProcessingStatus] = mapped_column(
        Enum(ProcessingStatus, name="processing_status_enum"),
        nullable=False,
        default=ProcessingStatus.PENDING,
    )
    poster_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    poster_status: Mapped[ProcessingStatus] = mapped_column(
        Enum(ProcessingStatus, name="processing_status_enum"),
        nullable=False,
        default=ProcessingStatus.PENDING,
    )
    preview_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    preview_width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    preview_height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dominant_color: Mapped[str | None] = mapped_column(String(7), nullable=True)
    ocr_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    ocr_text_override: Mapped[str | None] = mapped_column(Text, nullable=True)
    ocr_searchable: Mapped[str] = mapped_column(
        Text,
        Computed(
            "lower(coalesce(nullif(ocr_text_override, ''), ocr_text, ''))",
            persisted=True,
        ),
        nullable=False,
    )
    metadata_review_dismissed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", index=True
    )
    review_suggested_characters: Mapped[list | None] = mapped_column(
        JSONB, nullable=True
    )
    review_suggested_series: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    review_suggestions_computed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    phash: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    # Look-alike stacks: a stacked variant points at the stack's cover and is
    # hidden from browsing while the cover is active. Covers have no stack_id.
    stack_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("media.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # OCR pipeline revision that produced ocr_text (NULL = never run or legacy).
    ocr_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tagging_model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tagging_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    tagging_finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    media_tags: Mapped[list[MediaTag]] = relationship(
        MediaTag, back_populates="media", cascade="all, delete-orphan"
    )
    entities: Mapped[list[MediaEntity]] = relationship(
        MediaEntity, back_populates="media", cascade="all, delete-orphan"
    )
    external_refs: Mapped[list[MediaExternalRef]] = relationship(
        MediaExternalRef, back_populates="media", cascade="all, delete-orphan"
    )
    embedding = relationship(
        "MediaEmbedding",
        back_populates="media",
        cascade="all, delete-orphan",
        uselist=False,
    )
