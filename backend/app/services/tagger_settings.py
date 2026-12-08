from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import RUNTIME_CONFIG_FIELDS, settings, update_runtime_config
from backend.app.database import AsyncSessionLocal
from backend.app.ml.tagger import TAGGER_OPTIONS
from backend.app.models.app_settings import AppSettings
from backend.app.utils.tagging import TaggerBackendName

APP_SETTINGS_ID = 1
_UNSET = object()


async def get_app_settings_row(
    db: AsyncSession, *, for_update: bool = False
) -> AppSettings | None:
    stmt = select(AppSettings).where(AppSettings.id == APP_SETTINGS_ID)
    if for_update:
        stmt = stmt.with_for_update()
    result = await db.execute(stmt)
    row = result.scalar_one_or_none()
    return row if isinstance(row, AppSettings) else None


async def get_or_create_app_settings(
    db: AsyncSession, *, for_update: bool = False
) -> AppSettings:
    if isinstance(db, AsyncSession):
        await db.execute(
            pg_insert(AppSettings)
            .values(id=APP_SETTINGS_ID)
            .on_conflict_do_nothing(index_elements=["id"])
        )
        row = await get_app_settings_row(db, for_update=for_update)
        if row is not None:
            return row
    row = AppSettings(id=APP_SETTINGS_ID)
    if hasattr(db, "add"):
        db.add(row)
    return row


def build_tagger_status_payload(row: AppSettings | None) -> dict[str, Any]:
    active = (
        (row.tagger_active_backend if row else None)
        or (row.tagger_backend.value if row and row.tagger_backend else None)
        or settings.tagger_backend
    )
    status_value = (row.tagger_status if row else None) or "loading"
    return {
        "active": active,
        "status": status_value,
        "target": row.tagger_target_backend if row else None,
        "error": row.tagger_error if row else None,
        "execution_provider": row.tagger_execution_provider if row else None,
        "options": [
            {"id": name, **option} for name, option in TAGGER_OPTIONS.items()
        ],
    }


def tagger_event_payload(row: AppSettings | None) -> dict[str, Any]:
    payload = build_tagger_status_payload(row)
    return {
        key: payload[key]
        for key in ("active", "status", "target", "error", "execution_provider")
    }


async def load_saved_tagger_backend() -> str | None:
    async with AsyncSessionLocal() as db:
        row = await db.get(AppSettings, APP_SETTINGS_ID)
        if row is None or row.tagger_backend is None:
            return None
        return row.tagger_backend.value


async def save_tagger_backend(backend: str) -> None:
    async with AsyncSessionLocal() as db:
        row = await get_or_create_app_settings(db, for_update=True)
        row.tagger_backend = TaggerBackendName(backend)
        await db.commit()


async def update_tagger_runtime_status(
    db: AsyncSession,
    *,
    active_backend: str | None | object = _UNSET,
    status: str | None | object = _UNSET,
    target_backend: str | None | object = _UNSET,
    error: str | None | object = _UNSET,
    execution_provider: str | None | object = _UNSET,
    persist_selected: bool = False,
) -> AppSettings:
    row = await get_or_create_app_settings(db, for_update=True)
    if active_backend is not _UNSET:
        row.tagger_active_backend = active_backend  # type: ignore[assignment]
        if persist_selected and active_backend is not None:
            row.tagger_backend = TaggerBackendName(str(active_backend))
    if status is not _UNSET:
        row.tagger_status = status  # type: ignore[assignment]
    if target_backend is not _UNSET:
        row.tagger_target_backend = target_backend  # type: ignore[assignment]
    if error is not _UNSET:
        row.tagger_error = error  # type: ignore[assignment]
    if execution_provider is not _UNSET:
        row.tagger_execution_provider = execution_provider  # type: ignore[assignment]
    row.tagger_updated_at = datetime.now(timezone.utc)
    return row


async def save_runtime_config_overrides(
    db: AsyncSession, changes: dict[str, Any]
) -> dict[str, Any]:
    filtered = {k: v for k, v in changes.items() if k in RUNTIME_CONFIG_FIELDS}
    row = await get_or_create_app_settings(db, for_update=True)
    merged = dict(row.runtime_config or {})
    merged.update(filtered)
    row.runtime_config = merged
    return update_runtime_config(filtered)


async def apply_saved_runtime_config(db: AsyncSession | None = None) -> dict[str, Any]:
    if db is not None:
        row = await get_app_settings_row(db)
        overrides = dict(row.runtime_config or {}) if row and row.runtime_config else {}
        return update_runtime_config(overrides)
    async with AsyncSessionLocal() as session:
        row = await get_app_settings_row(session)
        overrides = dict(row.runtime_config or {}) if row and row.runtime_config else {}
        return update_runtime_config(overrides)
