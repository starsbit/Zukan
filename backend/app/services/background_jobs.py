from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.background_jobs import BackgroundJob
from backend.app.repositories.background_jobs import BackgroundJobRepository

JOBS_CHANNEL = "zukan_jobs"


class BackgroundJobService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._repo = BackgroundJobRepository(db)

    async def enqueue(
        self,
        job_type: str,
        entity_id: uuid.UUID | None = None,
        payload: dict | None = None,
        dedupe_key: str | None = None,
        priority: int = 0,
        max_attempts: int = 3,
        run_after: datetime | None = None,
    ) -> BackgroundJob | None:
        job = await self._repo.enqueue(
            job_type,
            entity_id=entity_id,
            payload=payload,
            dedupe_key=dedupe_key,
            priority=priority,
            max_attempts=max_attempts,
            run_after=run_after,
        )
        if job is not None:
            await self._repo.notify_channel(JOBS_CHANNEL, job_type)
        return job

    async def notify(self, payload: str = "") -> None:
        await self._repo.notify_channel(JOBS_CHANNEL, payload)

    async def claim_next(
        self, job_types: Sequence[str], worker_id: str
    ) -> BackgroundJob | None:
        return await self._repo.claim_next(job_types, worker_id)

    async def complete(self, job_id: uuid.UUID) -> None:
        await self._repo.complete(job_id)

    async def fail(
        self,
        job_id: uuid.UUID,
        error: str,
        retry_delay_seconds: float | None = None,
    ) -> BackgroundJob | None:
        return await self._repo.fail(
            job_id, error, retry_delay_seconds=retry_delay_seconds
        )

    async def defer_for_storage(
        self, job_id: uuid.UUID, retry_delay_seconds: float = 15.0
    ) -> None:
        await self._repo.defer_for_storage(
            job_id, retry_delay_seconds=retry_delay_seconds
        )

    async def heartbeat(self, job_id: uuid.UUID) -> None:
        await self._repo.heartbeat(job_id)

    async def reclaim_stale_jobs_with_details(
        self, lease_timeout_seconds: int = 300
    ) -> tuple[int, list[BackgroundJob]]:
        return await self._repo.reclaim_stale_jobs_with_details(
            lease_timeout_seconds=lease_timeout_seconds
        )

    async def reclaim_stale_jobs(self, lease_timeout_seconds: int = 300) -> int:
        return await self._repo.reclaim_stale_jobs(
            lease_timeout_seconds=lease_timeout_seconds
        )

    async def reset_running_jobs_with_details(
        self,
    ) -> tuple[int, list[BackgroundJob]]:
        return await self._repo.reset_running_jobs_with_details()

    async def reset_running_jobs(self) -> int:
        return await self._repo.reset_running_jobs()

    async def has_active_jobs(self, job_types: Sequence[str]) -> bool:
        return await self._repo.has_active_jobs(job_types)

    async def prune_finished(self, older_than_days: int = 7) -> int:
        return await self._repo.prune_finished(older_than_days=older_than_days)


async def enqueue_job(
    db: AsyncSession,
    job_type: str,
    entity_id: uuid.UUID | None = None,
    payload: dict | None = None,
    dedupe_key: str | None = None,
    priority: int = 0,
    max_attempts: int = 3,
    run_after: datetime | None = None,
) -> BackgroundJob | None:
    """Enqueue a background job and emit a transactional pg_notify wakeup."""
    return await BackgroundJobService(db).enqueue(
        job_type,
        entity_id=entity_id,
        payload=payload,
        dedupe_key=dedupe_key,
        priority=priority,
        max_attempts=max_attempts,
        run_after=run_after,
    )
