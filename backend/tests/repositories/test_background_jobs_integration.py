from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from backend.app.config import settings
from backend.app.models.background_jobs import BackgroundJobStatus, BackgroundJobType
from backend.app.repositories.background_jobs import BackgroundJobRepository
from backend.app.services.events import EVENT_MEDIA_UPDATED, EventHub, publish_event


@pytest.mark.asyncio
async def test_enqueue_dedupes_active_jobs_and_allows_reenqueue_after_finish(
    db_engine, db_session: AsyncSession
):
    repo = BackgroundJobRepository(db_session)
    media_id = uuid.uuid4()
    dedupe_key = f"tag_media:{media_id}"

    first = await repo.enqueue(
        BackgroundJobType.TAG_MEDIA,
        entity_id=media_id,
        dedupe_key=dedupe_key,
        priority=10,
    )
    assert first is not None
    await db_session.commit()

    # Duplicate while pending must return None.
    duplicate_pending = await repo.enqueue(
        BackgroundJobType.TAG_MEDIA,
        entity_id=media_id,
        dedupe_key=dedupe_key,
        priority=10,
    )
    assert duplicate_pending is None
    await db_session.commit()

    # Claim -> running; duplicate while running must still return None.
    claimed = await repo.claim_next([BackgroundJobType.TAG_MEDIA], "worker-1")
    assert claimed is not None
    assert claimed.id == first.id
    assert claimed.status == BackgroundJobStatus.running.value
    assert claimed.attempts == 1
    await db_session.commit()

    duplicate_running = await repo.enqueue(
        BackgroundJobType.TAG_MEDIA,
        entity_id=media_id,
        dedupe_key=dedupe_key,
        priority=10,
    )
    assert duplicate_running is None
    await db_session.commit()

    # Complete -> done; re-enqueuing with same dedupe_key now succeeds.
    await repo.complete(first.id)
    await db_session.commit()

    second = await repo.enqueue(
        BackgroundJobType.TAG_MEDIA,
        entity_id=media_id,
        dedupe_key=dedupe_key,
        priority=10,
    )
    assert second is not None
    assert second.id != first.id
    await db_session.commit()


@pytest.mark.asyncio
async def test_concurrent_claim_next_skip_locked_isolation(db_engine):
    maker = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    ids = [uuid.uuid4(), uuid.uuid4()]
    async with maker() as db:
        repo = BackgroundJobRepository(db)
        await repo.enqueue(
            BackgroundJobType.TAG_MEDIA,
            entity_id=ids[0],
            dedupe_key=f"tag_media:{ids[0]}",
            priority=5,
        )
        await repo.enqueue(
            BackgroundJobType.TAG_MEDIA,
            entity_id=ids[1],
            dedupe_key=f"tag_media:{ids[1]}",
            priority=10,
        )
        await db.commit()

    async def _claim(worker_id: str) -> uuid.UUID | None:
        async with maker() as db:
            job = await BackgroundJobRepository(db).claim_next(
                [BackgroundJobType.TAG_MEDIA], worker_id
            )
            await asyncio.sleep(0.05)
            await db.commit()
            return job.entity_id if job is not None else None

    claimed_a, claimed_b = await asyncio.gather(_claim("w-a"), _claim("w-b"))
    assert {claimed_a, claimed_b} == set(ids)


@pytest.mark.asyncio
async def test_fail_backoff_to_failed_and_reclaim_and_prune(db_session: AsyncSession):
    repo = BackgroundJobRepository(db_session)
    job = await repo.enqueue(
        BackgroundJobType.TAG_MEDIA,
        entity_id=uuid.uuid4(),
        max_attempts=2,
    )
    assert job is not None
    await db_session.commit()

    # Attempt 1 -> fails and requeues with future run_after.
    claimed_1 = await repo.claim_next([BackgroundJobType.TAG_MEDIA], "w-1")
    assert claimed_1 is not None
    failed_1 = await repo.fail(claimed_1.id, "transient error", retry_delay_seconds=60.0)
    assert failed_1 is not None
    assert failed_1.status == BackgroundJobStatus.pending.value
    assert failed_1.run_after > datetime.now(timezone.utc)
    await db_session.commit()

    # Not claimable before run_after.
    assert await repo.claim_next([BackgroundJobType.TAG_MEDIA], "w-1") is None

    # Make due and claim attempt 2 -> fails permanently.
    await db_session.execute(
        text("UPDATE background_jobs SET run_after = now() - interval '1 second' WHERE id = :id"),
        {"id": job.id},
    )
    await db_session.commit()

    claimed_2 = await repo.claim_next([BackgroundJobType.TAG_MEDIA], "w-1")
    assert claimed_2 is not None
    assert claimed_2.attempts == 2
    failed_2 = await repo.fail(claimed_2.id, "permanent error")
    assert failed_2 is not None
    assert failed_2.status == BackgroundJobStatus.failed.value
    await db_session.commit()

    # Stale running job reclamation.
    stale_requeue = await repo.enqueue(BackgroundJobType.SCAN_LIBRARY, max_attempts=3)
    stale_fail = await repo.enqueue(BackgroundJobType.INGEST_LIBRARY, max_attempts=1)
    assert stale_requeue is not None and stale_fail is not None
    await db_session.commit()
    await repo.claim_next([BackgroundJobType.SCAN_LIBRARY], "dead-worker")
    await repo.claim_next([BackgroundJobType.INGEST_LIBRARY], "dead-worker")
    await db_session.execute(
        text(
            "UPDATE background_jobs SET heartbeat_at = now() - interval '10 minutes' WHERE id = ANY(:ids)"
        ),
        {"ids": [stale_requeue.id, stale_fail.id]},
    )
    await db_session.commit()

    reclaimed, failed_jobs = await repo.reclaim_stale_jobs_with_details(
        lease_timeout_seconds=300
    )
    await db_session.commit()
    assert reclaimed == 2
    assert [job.id for job in failed_jobs] == [stale_fail.id]
    await db_session.refresh(stale_requeue)
    await db_session.refresh(stale_fail)
    assert stale_requeue.status == BackgroundJobStatus.pending.value
    assert stale_fail.status == BackgroundJobStatus.failed.value

    # Active check and prune_finished.
    assert await repo.has_active_jobs([BackgroundJobType.SCAN_LIBRARY]) is True
    assert await repo.has_active_jobs([BackgroundJobType.INGEST_LIBRARY]) is False

    await db_session.execute(
        text(
            "UPDATE background_jobs SET updated_at = now() - interval '10 days' WHERE id = :id"
        ),
        {"id": job.id},
    )
    await db_session.commit()
    pruned = await repo.prune_finished(older_than_days=7)
    await db_session.commit()
    assert pruned == 1


@pytest.mark.asyncio
async def test_asyncpg_listen_notify_event_hub_roundtrip(
    postgres_async_url: str, db_session: AsyncSession, monkeypatch
):
    monkeypatch.setattr(settings, "database_url", postgres_async_url)
    connected_event = asyncio.Event()

    async def _on_connect():
        connected_event.set()

    hub = EventHub(on_connect=_on_connect)
    queue = hub.subscribe()
    await hub.start()
    try:
        # Allow LISTEN connection to establish.
        await asyncio.wait_for(connected_event.wait(), timeout=3.0)
        media_id = uuid.uuid4()
        await publish_event(
            db_session,
            EVENT_MEDIA_UPDATED,
            {"media_id": str(media_id), "tagging_status": "done", "version": 2},
        )
        await db_session.commit()
        event_type, data = await asyncio.wait_for(queue.get(), timeout=3.0)
        assert event_type == EVENT_MEDIA_UPDATED
        assert data == {
            "media_id": str(media_id),
            "tagging_status": "done",
            "version": 2,
        }
    finally:
        hub.unsubscribe(queue)
        await hub.stop()
