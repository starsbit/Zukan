import asyncio
import logging
import time
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from backend.app.config import settings

logger = logging.getLogger("backend.app.database.bootstrap")
MIGRATION_ADVISORY_LOCK_ID = 1515544914


async def init_db():
    """Run schema migrations to the latest Alembic revision."""
    started_at = time.perf_counter()
    logger.info("Database migration bootstrap started")
    parsed_url = make_url(settings.database_url)
    if parsed_url.get_backend_name() == "postgresql":
        lock_engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            async with lock_engine.connect() as conn:
                await conn.execute(
                    text("SELECT pg_advisory_lock(:lock_id)"),
                    {"lock_id": MIGRATION_ADVISORY_LOCK_ID},
                )
                await conn.commit()
                try:
                    await asyncio.to_thread(_upgrade_to_head)
                finally:
                    await conn.execute(
                        text("SELECT pg_advisory_unlock(:lock_id)"),
                        {"lock_id": MIGRATION_ADVISORY_LOCK_ID},
                    )
                    await conn.commit()
        finally:
            await lock_engine.dispose()
    else:
        await asyncio.to_thread(_upgrade_to_head)
    logger.info(
        "Database migration bootstrap finished in %.2fs",
        time.perf_counter() - started_at,
    )


def _upgrade_to_head() -> None:
    backend_root = Path(__file__).resolve().parents[2]
    migrations_dir = backend_root / "migrations"
    alembic_ini = backend_root / "alembic.ini"

    if not migrations_dir.exists():
        raise RuntimeError(f"Alembic migrations directory not found: {migrations_dir}")

    config = Config(str(alembic_ini)) if alembic_ini.exists() else Config()
    config.set_main_option("script_location", str(migrations_dir))
    config.set_main_option("prepend_sys_path", str(backend_root))
    config.set_main_option("sqlalchemy.url", settings.database_url)
    try:
        parsed_url = make_url(settings.database_url)
        logger.info(
            "Running Alembic upgrade to head using driver=%s host=%s database=%s",
            parsed_url.drivername,
            parsed_url.host,
            parsed_url.database,
        )
    except Exception:
        logger.warning("Unable to parse DATABASE_URL for migration diagnostics")

    started_at = time.perf_counter()
    logger.info("Alembic upgrade starting")
    command.upgrade(config, "head")
    logger.info("Alembic upgrade completed in %.2fs", time.perf_counter() - started_at)
