from __future__ import annotations
import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import pytest
from backend.app.main import _mark_tagging_job_failed, _recover_pending_media_jobs, _retry_failed_media_jobs, lifespan
from backend.app.models.processing import BatchStatus, ItemStatus, ProcessingStep

class _ScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return self._rows

class _Session:
    def __init__(self, media_rows, batch_item_rows):
        self._media_rows = media_rows
        self._batch_item_rows = batch_item_rows
        self.commit = AsyncMock()

    async def execute(self, stmt):
        text = str(stmt)
        if "FROM media" in text:
            return _ScalarResult(self._media_rows)
        if "FROM import_batch_items" in text:
            return _ScalarResult(self._batch_item_rows)
        raise AssertionError(f"Unexpected query: {text}")

class _SessionContext:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, exc_type, exc, tb):
        return False

@pytest.mark.asyncio
async def test_recover_pending_media_jobs_requeues_unfinished_work():
    media_1 = SimpleNamespace(id=uuid.uuid4(), tagging_status="processing")
    media_2 = SimpleNamespace(id=uuid.uuid4(), tagging_status="pending")
    # Duplicate media id across sources should only be enqueued once.
    batch_item_1 = SimpleNamespace(media_id=media_1.id, status=ItemStatus.processing)
    batch_item_2 = SimpleNamespace(media_id=uuid.uuid4(), status=ItemStatus.pending)

    session = _Session(media_rows=[media_1, media_2], batch_item_rows=[batch_item_1, batch_item_2])
    queue = AsyncMock()

    with patch("backend.app.main.AsyncSessionLocal", return_value=_SessionContext(session)):
        resumed = await _recover_pending_media_jobs(queue)

    assert resumed == 3
    assert media_1.tagging_status == "pending"
    assert batch_item_1.status == ItemStatus.pending
    session.commit.assert_awaited_once()
    enqueued_ids = [call.args[0] for call in queue.put.await_args_list]
    assert enqueued_ids == [media_1.id, media_2.id, batch_item_2.media_id]

class _RetrySession:
    def __init__(self, media_rows, batch_item_rows, batch_rows):
        self._results = [
            _ScalarResult(media_rows),
            _ScalarResult(batch_item_rows),
            _ScalarResult(batch_rows),
        ]
        self.commit = AsyncMock()

    async def execute(self, stmt):
        if not self._results:
            raise AssertionError(f"Unexpected query: {stmt}")
        return self._results.pop(0)

@pytest.mark.asyncio
async def test_retry_failed_media_jobs_requeues_failed_media_and_resets_upload_items():
    batch_id = uuid.uuid4()
    media_1 = SimpleNamespace(
        id=uuid.uuid4(),
        tagging_status="failed",
        tagging_error="bad",
        tagging_started_at=object(),
        tagging_finished_at=object(),
        retry_count=2,
    )
    media_2 = SimpleNamespace(
        id=uuid.uuid4(),
        tagging_status="failed",
        tagging_error="worse",
        tagging_started_at=object(),
        tagging_finished_at=object(),
        retry_count=0,
    )
    batch_item = SimpleNamespace(
        batch_id=batch_id,
        media_id=media_1.id,
        status=ItemStatus.failed,
        step=None,
        progress_percent=100,
        error="bad",
    )
    batch = SimpleNamespace(
        id=batch_id,
        queued_items=0,
        failed_items=1,
        status=BatchStatus.failed,
        finished_at=object(),
        last_heartbeat_at=None,
    )
    session = _RetrySession(media_rows=[media_1, media_2], batch_item_rows=[batch_item], batch_rows=[batch])
    queue = AsyncMock()

    with patch("backend.app.main.AsyncSessionLocal", return_value=_SessionContext(session)):
        retried = await _retry_failed_media_jobs(queue)

    assert retried == 2
    assert media_1.tagging_status == "pending"
    assert media_1.tagging_error is None
    assert media_1.tagging_started_at is None
    assert media_1.tagging_finished_at is None
    assert media_1.retry_count == 3
    assert media_2.retry_count == 1
    assert batch_item.status == ItemStatus.pending
    assert batch_item.step == ProcessingStep.tag
    assert batch_item.progress_percent == 0
    assert batch_item.error is None
    assert batch.queued_items == 1
    assert batch.failed_items == 0
    assert batch.status == BatchStatus.running
    assert batch.finished_at is None
    assert batch.last_heartbeat_at is not None
    session.commit.assert_awaited_once()
    assert [call.args[0] for call in queue.put.await_args_list] == [media_1.id, media_2.id]

@pytest.mark.asyncio
async def test_mark_tagging_job_failed_swallows_failure_bookkeeping_errors():
    with (
        patch("backend.app.main.MediaProcessingService") as processing_cls,
        patch("backend.app.main.MediaUploadService") as upload_cls,
        patch("backend.app.main.AsyncSessionLocal", return_value=_SessionContext(SimpleNamespace())),
    ):
        processing_cls.return_value.mark_tagging_failure = AsyncMock()
        upload_cls.return_value.mark_upload_batch_item_failed = AsyncMock(side_effect=RuntimeError("batch update failed"))

        await _mark_tagging_job_failed(uuid.uuid4(), RuntimeError("tagging failed"))

    processing_cls.return_value.mark_tagging_failure.assert_awaited_once()
    upload_cls.return_value.mark_upload_batch_item_failed.assert_awaited_once()

class _CancelledTask:
    def cancel(self):
        return None

    def __await__(self):
        async def _cancelled():
            raise asyncio.CancelledError

        return _cancelled().__await__()

@pytest.mark.asyncio
async def test_lifespan_runs_database_repair_before_background_workers(monkeypatch):
    from backend.app.config import settings

    monkeypatch.setattr(settings, "demo_mode", False)
    monkeypatch.setattr(settings, "embedded_worker", True)
    calls: list[str] = []

    async def _record(name: str, result=0):
        calls.append(name)
        return result

    async def _init_db():
        return await _record("init_db", None)

    async def _repair():
        return await _record("repair", None)

    async def _ensure_admin():
        return await _record("ensure_admin", None)

    async def _start_worker():
        return await _record("start_worker_runtime", SimpleNamespace())

    with (
        patch("backend.app.services.owner_auth.validate_auth_configuration"),
        patch("backend.app.main.init_db", AsyncMock(side_effect=_init_db)),
        patch(
            "backend.app.main.repair_database_after_migrations",
            AsyncMock(side_effect=_repair),
        ),
        patch("backend.app.main.apply_saved_runtime_config", AsyncMock()),
        patch(
            "backend.app.main.initialize_authentication",
            AsyncMock(side_effect=_ensure_admin),
        ),
        patch("backend.app.main.initialize_library", AsyncMock()),
        patch("backend.app.main._sync_initial_migration_pause", AsyncMock()),
        patch("backend.app.main.event_hub.start", AsyncMock()),
        patch("backend.app.main.event_hub.stop", AsyncMock()),
        patch("backend.app.main.acquire_storage_lease", AsyncMock(return_value=None)),
        patch("backend.app.main.release_storage_lease", AsyncMock()),
        patch(
            "backend.app.main.start_worker_runtime",
            AsyncMock(side_effect=_start_worker),
        ),
        patch("backend.app.main.stop_worker_runtime", AsyncMock()),
    ):
        async with lifespan(SimpleNamespace()):
            calls.append("yielded")
    assert calls.index("init_db") < calls.index("repair") < calls.index("ensure_admin")
    assert calls.index("repair") < calls.index("start_worker_runtime")
