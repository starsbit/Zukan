from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

from sqlalchemy import String, and_, any_, case, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import ARRAY, insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.expression import bindparam

from backend.app.models.background_jobs import BackgroundJob, BackgroundJobStatus


class BackgroundJobRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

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
        values: dict = {
            "id": uuid.uuid4(),
            "job_type": job_type,
            "entity_id": entity_id,
            "payload": payload,
            "dedupe_key": dedupe_key,
            "status": BackgroundJobStatus.pending.value,
            "priority": priority,
            "max_attempts": max_attempts,
        }
        if run_after is not None:
            values["run_after"] = run_after

        stmt = pg_insert(BackgroundJob).values(**values)
        if dedupe_key is not None:
            stmt = stmt.on_conflict_do_nothing(
                index_elements=["dedupe_key"],
                index_where=text("status IN ('pending', 'running')"),
            )
        stmt = stmt.returning(BackgroundJob)
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def notify_channel(self, channel: str, payload: str = "") -> None:
        await self._db.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": channel, "payload": payload},
        )

    async def claim_next(
        self, job_types: Sequence[str], worker_id: str
    ) -> BackgroundJob | None:
        types_list = list(job_types)
        if not types_list:
            return None

        next_job = (
            select(BackgroundJob.id)
            .where(
                BackgroundJob.status == BackgroundJobStatus.pending.value,
                BackgroundJob.run_after <= func.now(),
                BackgroundJob.job_type
                == any_(bindparam("types", types_list, type_=ARRAY(String(64)))),
            )
            .order_by(
                BackgroundJob.priority.desc(),
                BackgroundJob.run_after.asc(),
                BackgroundJob.created_at.asc(),
            )
            .with_for_update(skip_locked=True)
            .limit(1)
            .cte("next_job")
        )
        stmt = (
            update(BackgroundJob)
            .where(BackgroundJob.id == next_job.c.id)
            .values(
                status=BackgroundJobStatus.running.value,
                locked_by=worker_id,
                locked_at=func.now(),
                heartbeat_at=func.now(),
                attempts=BackgroundJob.attempts + 1,
                updated_at=func.now(),
            )
            .returning(BackgroundJob)
        )
        result = await self._db.execute(stmt)
        return result.scalar_one_or_none()

    async def complete(self, job_id: uuid.UUID) -> None:
        await self._db.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id)
            .values(
                status=BackgroundJobStatus.done.value,
                locked_by=None,
                locked_at=None,
                heartbeat_at=None,
                last_error=None,
                updated_at=func.now(),
            )
        )

    async def fail(
        self,
        job_id: uuid.UUID,
        error: str,
        retry_delay_seconds: float | None = None,
    ) -> BackgroundJob | None:
        job = await self._db.get(BackgroundJob, job_id)
        if job is None:
            return None
        now = datetime.now(timezone.utc)
        job.last_error = str(error)[:4000]
        job.locked_by = None
        job.locked_at = None
        job.heartbeat_at = None
        job.updated_at = now
        if job.attempts < job.max_attempts:
            delay = (
                float(retry_delay_seconds)
                if retry_delay_seconds is not None
                else min(300.0, float(2 ** max(0, job.attempts - 1)))
            )
            job.status = BackgroundJobStatus.pending.value
            job.run_after = now + timedelta(seconds=max(0.0, delay))
        else:
            job.status = BackgroundJobStatus.failed.value
        await self._db.flush()
        return job

    async def defer_for_storage(
        self, job_id: uuid.UUID, retry_delay_seconds: float = 15.0
    ) -> None:
        run_after = datetime.now(timezone.utc) + timedelta(
            seconds=max(0.0, retry_delay_seconds)
        )
        await self._db.execute(
            update(BackgroundJob)
            .where(BackgroundJob.id == job_id)
            .values(
                status=BackgroundJobStatus.pending.value,
                run_after=run_after,
                locked_by=None,
                locked_at=None,
                heartbeat_at=None,
                attempts=func.greatest(0, BackgroundJob.attempts - 1),
                updated_at=func.now(),
            )
        )

    async def heartbeat(self, job_id: uuid.UUID) -> None:
        await self._db.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == BackgroundJobStatus.running.value,
            )
            .values(heartbeat_at=func.now(), updated_at=func.now())
        )

    async def reclaim_stale_jobs_with_details(
        self, lease_timeout_seconds: int = 300
    ) -> tuple[int, list[BackgroundJob]]:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=lease_timeout_seconds)
        stmt = (
            update(BackgroundJob)
            .where(
                BackgroundJob.status == BackgroundJobStatus.running.value,
                or_(
                    BackgroundJob.heartbeat_at < cutoff,
                    and_(
                        BackgroundJob.heartbeat_at.is_(None),
                        BackgroundJob.locked_at < cutoff,
                    ),
                ),
            )
            .values(
                status=case(
                    (
                        BackgroundJob.attempts < BackgroundJob.max_attempts,
                        BackgroundJobStatus.pending.value,
                    ),
                    else_=BackgroundJobStatus.failed.value,
                ),
                locked_by=None,
                locked_at=None,
                heartbeat_at=None,
                run_after=case(
                    (
                        BackgroundJob.attempts < BackgroundJob.max_attempts,
                        func.now(),
                    ),
                    else_=BackgroundJob.run_after,
                ),
                last_error=case(
                    (
                        BackgroundJob.attempts >= BackgroundJob.max_attempts,
                        func.coalesce(BackgroundJob.last_error, "Worker lease expired"),
                    ),
                    else_=BackgroundJob.last_error,
                ),
                updated_at=func.now(),
            )
            .returning(BackgroundJob)
            .execution_options(populate_existing=True)
        )
        jobs = list((await self._db.execute(stmt)).scalars().all())
        failed_jobs = [
            job for job in jobs if job.status == BackgroundJobStatus.failed.value
        ]
        return len(jobs), failed_jobs

    async def reclaim_stale_jobs(self, lease_timeout_seconds: int = 300) -> int:
        reclaimed_count, _failed_jobs = await self.reclaim_stale_jobs_with_details(
            lease_timeout_seconds=lease_timeout_seconds
        )
        return reclaimed_count

    async def reset_running_jobs_with_details(
        self,
    ) -> tuple[int, list[BackgroundJob]]:
        stmt = (
            update(BackgroundJob)
            .where(BackgroundJob.status == BackgroundJobStatus.running.value)
            .values(
                status=case(
                    (
                        BackgroundJob.attempts < BackgroundJob.max_attempts,
                        BackgroundJobStatus.pending.value,
                    ),
                    else_=BackgroundJobStatus.failed.value,
                ),
                locked_by=None,
                locked_at=None,
                heartbeat_at=None,
                run_after=case(
                    (
                        BackgroundJob.attempts < BackgroundJob.max_attempts,
                        func.now(),
                    ),
                    else_=BackgroundJob.run_after,
                ),
                last_error=case(
                    (
                        BackgroundJob.attempts >= BackgroundJob.max_attempts,
                        func.coalesce(
                            BackgroundJob.last_error, "Worker restarted while running"
                        ),
                    ),
                    else_=BackgroundJob.last_error,
                ),
                updated_at=func.now(),
            )
            .returning(BackgroundJob)
            .execution_options(populate_existing=True)
        )
        jobs = list((await self._db.execute(stmt)).scalars().all())
        failed_jobs = [
            job for job in jobs if job.status == BackgroundJobStatus.failed.value
        ]
        return len(jobs), failed_jobs

    async def reset_running_jobs(self) -> int:
        reset_count, _failed_jobs = await self.reset_running_jobs_with_details()
        return reset_count

    async def has_active_jobs(self, job_types: Sequence[str]) -> bool:
        types_list = list(job_types)
        if not types_list:
            return False
        stmt = (
            select(BackgroundJob.id)
            .where(
                BackgroundJob.job_type.in_(types_list),
                BackgroundJob.status.in_(
                    [
                        BackgroundJobStatus.pending.value,
                        BackgroundJobStatus.running.value,
                    ]
                ),
            )
            .limit(1)
        )
        result = (await self._db.execute(stmt)).scalar_one_or_none()
        return isinstance(result, uuid.UUID)

    async def prune_finished(self, older_than_days: int = 7) -> int:
        cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
        stmt = delete(BackgroundJob).where(
            BackgroundJob.status.in_(
                [BackgroundJobStatus.done.value, BackgroundJobStatus.failed.value]
            ),
            BackgroundJob.updated_at < cutoff,
        )
        result = await self._db.execute(stmt)
        return int(result.rowcount or 0)
