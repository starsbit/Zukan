from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.app.models.media import Media
import uuid
from datetime import datetime
from enum import Enum
from sqlalchemy import (
    Computed,
    DateTime,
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


class MediaEntityType(str, Enum):
    character = "character"
    series = "series"


class OwnedEntity(Base):
    __table_args__ = (
        UniqueConstraint(
            "entity_type", "normalized_name", name="uq_entities_type_normalized_name"
        ),
        Index(
            "ix_owned_entities_normalized_name_trgm",
            "normalized_name",
            postgresql_using="gin",
            postgresql_ops={"normalized_name": "gin_trgm_ops"},
        ),
        Index(
            "ix_owned_entities_name_trgm",
            "name",
            postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
        ),
    )
    __tablename__ = "owned_entities"
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    normalized_name: Mapped[str] = mapped_column(
        String(512), nullable=False, index=True
    )
    media_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    media_entities: Mapped[list["MediaEntity"]] = relationship(
        "MediaEntity", back_populates="owned_entity"
    )


class MediaEntity(Base):
    __tablename__ = "media_entities"
    __table_args__ = (
        Index("idx_media_entities_type_name_media_id", "entity_type", "name", "media_id"),
        Index("ix_media_entities_entity_id_media_id", "entity_id", "media_id"),
        Index(
            "ix_media_entities_type_normalized_name_media_id",
            "entity_type",
            "normalized_name",
            "media_id",
        ),
        Index(
            "ix_media_entities_normalized_name_trgm",
            "normalized_name",
            postgresql_using="gin",
            postgresql_ops={"normalized_name": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    media_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("media.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("owned_entities.id", ondelete="SET NULL"),
        nullable=True,
    )
    name: Mapped[str] = mapped_column(String(512), nullable=False)
    normalized_name: Mapped[str] = mapped_column(
        Text,
        Computed(
            "btrim(regexp_replace(lower(coalesce(name, '')), '[^a-z0-9]+', '_', 'g'), '_')",
            persisted=True,
        ),
        nullable=False,
    )
    role: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    media: Mapped["Media"] = relationship("Media", back_populates="entities") # type: ignore
    owned_entity: Mapped[OwnedEntity | None] = relationship("OwnedEntity", back_populates="media_entities")


class MediaExternalRef(Base):
    __tablename__ = "media_external_refs"
    __table_args__ = (UniqueConstraint("media_id", "provider", "external_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    media_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("media.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    url: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    media: Mapped["Media"] = relationship("Media", back_populates="external_refs") # type: ignore
