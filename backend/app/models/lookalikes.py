import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class MediaLookalikeIgnore(Base):
    """A pair of look-alike media the owner marked as "not duplicates".

    Stored once per pair with media_a_id < media_b_id.
    """

    __tablename__ = "media_lookalike_ignores"
    __table_args__ = (
        CheckConstraint("media_a_id < media_b_id", name="ck_lookalike_ignore_order"),
    )

    media_a_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("media.id", ondelete="CASCADE"), primary_key=True
    )
    media_b_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("media.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
