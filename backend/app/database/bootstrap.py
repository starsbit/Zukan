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
MIGRATION_LOCK_POLL_SECONDS = 1.0
MIGRATION_LOCK_LOG_SECONDS = 30.0


async def init_db():
    """Run schema migrations to the latest Alembic revision."""
    started_at = time.perf_counter()
    logger.info("Database migration bootstrap started")
    parsed_url = make_url(settings.database_url)
    if parsed_url.get_backend_name() == "postgresql":
        lock_engine = create_async_engine(
            settings.database_url, poolclass=NullPool, isolation_level="AUTOCOMMIT"
        )
        try:
            async with lock_engine.connect() as conn:
                await _acquire_migration_lock(conn)
                try:
                    await asyncio.to_thread(_upgrade_to_head)
                finally:
                    await conn.execute(
                        text("SELECT pg_advisory_unlock(:lock_id)"),
                        {"lock_id": MIGRATION_ADVISORY_LOCK_ID},
                    )
        finally:
            await lock_engine.dispose()
    else:
        await asyncio.to_thread(_upgrade_to_head)
    logger.info(
        "Database migration bootstrap finished in %.2fs",
        time.perf_counter() - started_at,
    )


async def _acquire_migration_lock(
    conn,
    *,
    poll_interval: float = MIGRATION_LOCK_POLL_SECONDS,
    log_interval: float = MIGRATION_LOCK_LOG_SECONDS,
) -> None:
    """Take the migration advisory lock without holding a snapshot while waiting.

    A blocking ``pg_advisory_lock`` keeps its statement (and snapshot) open for the
    whole wait. When another process (api vs. worker) holds the lock and runs a
    ``CREATE INDEX CONCURRENTLY`` migration, that index build waits for every older
    snapshot to finish, including ours, so both processes wait on each other forever.
    Polling ``pg_try_advisory_lock`` on an autocommit connection returns at once and
    leaves the session idle between attempts.
    """
    started_at = time.perf_counter()
    last_log = started_at
    while True:
        locked = await conn.scalar(
            text("SELECT pg_try_advisory_lock(:lock_id)"),
            {"lock_id": MIGRATION_ADVISORY_LOCK_ID},
        )
        if locked:
            return
        now = time.perf_counter()
        if now - last_log >= log_interval:
            logger.info(
                "Waiting for another process to finish database migrations (%.0fs)",
                now - started_at,
            )
            last_log = now
        await asyncio.sleep(poll_interval)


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
