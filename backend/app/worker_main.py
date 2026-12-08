from __future__ import annotations

import asyncio
import logging
import signal

from backend.app.config import settings
from backend.app.database import engine, init_db
from backend.app.logging_config import configure_logging
from backend.app.services.database_repair import repair_database_after_migrations
from backend.app.services.library_storage import (
    acquire_storage_lease,
    initialize_library,
    release_storage_lease,
)
from backend.app.workers.media_workers import (
    WorkerRuntime,
    start_worker_runtime,
    stop_worker_runtime,
)

configure_logging(settings.log_level)
logger = logging.getLogger("backend.app.worker")


async def run_worker(stop_signal: asyncio.Event | None = None) -> None:
    if settings.demo_mode:
        logger.info("Demo mode enabled; standalone worker is exiting")
        return

    shutdown_event = stop_signal or asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_signals: list[signal.Signals] = []
    if stop_signal is None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, shutdown_event.set)
                installed_signals.append(sig)
            except (NotImplementedError, RuntimeError):
                pass

    storage_lease = None
    runtime: WorkerRuntime | None = None
    try:
        logger.info("Worker startup: running database migrations")
        await init_db()
        logger.info("Worker startup: running database auto repair")
        await repair_database_after_migrations()
        storage_lease = await acquire_storage_lease()
        await initialize_library()
        runtime = await start_worker_runtime()
        logger.info("Standalone worker ready and processing background jobs")
        await shutdown_event.wait()
    finally:
        for sig in installed_signals:
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError):
                pass
        await stop_worker_runtime(runtime)
        await release_storage_lease(storage_lease)
        await engine.dispose()
        logger.info("Standalone worker shutdown complete")


if __name__ == "__main__":
    asyncio.run(run_worker())
