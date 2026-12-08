from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.app.models.media import Media
import enum
import uuid
from datetime import datetime
from sqlalchemy import (
    Computed,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship
from backend.app.database import Base


class MediaTagSource(str, enum.Enum):
    auto = "auto"
    manual = "manual"
    imported = "imported"


class Tag(Base):
    __table_args__ = (
        UniqueConstraint("name", name="uq_tags_name"),
        Index("ix_tags_normalized_name", "normalized_name"),
        Index(
            "ix_tags_normalized_name_trgm",
            "normalized_name",
            postgresql_using="gin",
            postgresql_ops={"normalized_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_tags_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    normalized_name: Mapped[str] = mapped_column(
        Text,
        Computed(
            "btrim(regexp_replace(lower(coalesce(name, '')), '[^a-z0-9]+', '_', 'g'), '_')",
            persisted=True,
        ),
        nullable=False,
    )
    category: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    media_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    media_tags: Mapped[list["MediaTag"]] = relationship(
        "MediaTag", back_populates="tag"
    )


class MediaTag(Base):
    __tablename__ = "media_tags"
    media_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("media.id", ondelete="CASCADE"), primary_key=True
    )
    tag_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    source: Mapped[MediaTagSource] = mapped_column(
        Enum(MediaTagSource, name="media_tag_source_enum"),
        nullable=False,
        default=MediaTagSource.auto,
        server_default="auto",
    )
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    media: Mapped["Media"] = relationship("Media", back_populates="media_tags")
    tag: Mapped["Tag"] = relationship("Tag", back_populates="media_tags")
