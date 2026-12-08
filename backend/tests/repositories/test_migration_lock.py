from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from backend.app.database.bootstrap import MIGRATION_ADVISORY_LOCK_ID, _acquire_migration_lock


@pytest.mark.asyncio
async def test_waiting_for_migration_lock_does_not_block_concurrent_index(postgres_async_url):
    """A process waiting for the migration lock must not stall CREATE INDEX CONCURRENTLY
    run by the process that holds it (api/worker startup deadlock)."""
    engine = create_async_engine(postgres_async_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as holder, engine.connect() as ddl, engine.connect() as waiter:
            assert await holder.scalar(
                text("SELECT pg_try_advisory_lock(:id)"), {"id": MIGRATION_ADVISORY_LOCK_ID}
            )
            await ddl.execute(text("CREATE TABLE IF NOT EXISTS migration_lock_probe (v int)"))

            wait_task = asyncio.create_task(_acquire_migration_lock(waiter, poll_interval=0.05))
            await asyncio.sleep(0.3)
            assert not wait_task.done()

            await asyncio.wait_for(
                ddl.execute(
                    text("CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_migration_lock_probe ON migration_lock_probe (v)")
                ),
                timeout=10,
            )

            await holder.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_ADVISORY_LOCK_ID})
            await asyncio.wait_for(wait_task, timeout=5)
            await waiter.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_ADVISORY_LOCK_ID})
            await ddl.execute(text("DROP TABLE migration_lock_probe"))
    finally:
        await engine.dispose()
