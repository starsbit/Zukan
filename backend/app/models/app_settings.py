from datetime import datetime
from sqlalchemy import DateTime, Enum, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from backend.app.database import Base
from backend.app.utils.tagging import TaggerBackendName


class AppSettings(Base):
    __tablename__ = "app_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    tagger_backend: Mapped[TaggerBackendName | None] = mapped_column(
        Enum(TaggerBackendName, name="tagger_backend_enum"), nullable=True
    )
    tagger_active_backend: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tagger_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    tagger_target_backend: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tagger_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    tagger_execution_provider: Mapped[str | None] = mapped_column(
        String(128), nullable=True
    )
    tagger_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    runtime_config: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
