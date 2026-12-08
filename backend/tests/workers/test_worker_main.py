from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import uuid

import pytest

from backend.app.config import settings
from backend.app.main import lifespan
from backend.app.models.background_jobs import BackgroundJobType
from backend.app.workers import media_workers
from backend.app import worker_main


@pytest.mark.asyncio
async def test_api_lifespan_with_embedded_worker_false_skips_ml_and_storage_lease(
    monkeypatch,
):
    monkeypatch.setattr(settings, "demo_mode", False)
    monkeypatch.setattr(settings, "embedded_worker", False)

    acquire_lease = AsyncMock()
    start_runtime = AsyncMock()
    stop_runtime = AsyncMock()
    event_start = AsyncMock()
    event_stop = AsyncMock()

    with (
        patch("backend.app.services.owner_auth.validate_auth_configuration"),
        patch("backend.app.main.init_db", AsyncMock()),
        patch("backend.app.main.repair_database_after_migrations", AsyncMock()),
        patch("backend.app.main.apply_saved_runtime_config", AsyncMock()),
        patch("backend.app.main.initialize_authentication", AsyncMock()),
        patch("backend.app.main.initialize_library", AsyncMock()),
        patch("backend.app.main._sync_initial_migration_pause", AsyncMock()),
        patch("backend.app.main.acquire_storage_lease", acquire_lease),
        patch("backend.app.main.release_storage_lease", AsyncMock()),
        patch("backend.app.main.start_worker_runtime", start_runtime),
        patch("backend.app.main.stop_worker_runtime", stop_runtime),
        patch("backend.app.main.event_hub.start", event_start),
        patch("backend.app.main.event_hub.stop", event_stop),
    ):
        async with lifespan(SimpleNamespace()):
            pass

    acquire_lease.assert_not_awaited()
    start_runtime.assert_not_awaited()
    event_start.assert_awaited_once()
    event_stop.assert_awaited_once()
    stop_runtime.assert_awaited_once_with(None)


@pytest.mark.asyncio
async def test_worker_main_lifecycle_acquires_and_releases_lease(monkeypatch):
    monkeypatch.setattr(settings, "demo_mode", False)
    stop_signal = asyncio.Event()
    stop_signal.set()
    fake_lease = object()
    fake_runtime = object()

    init_db = AsyncMock()
    repair = AsyncMock()
    acquire = AsyncMock(return_value=fake_lease)
    release = AsyncMock()
    init_lib = AsyncMock()
    start_rt = AsyncMock(return_value=fake_runtime)
    stop_rt = AsyncMock()
    fake_engine = SimpleNamespace(dispose=AsyncMock())

    with (
        patch("backend.app.worker_main.init_db", init_db),
        patch("backend.app.worker_main.repair_database_after_migrations", repair),
        patch("backend.app.worker_main.acquire_storage_lease", acquire),
        patch("backend.app.worker_main.release_storage_lease", release),
        patch("backend.app.worker_main.initialize_library", init_lib),
        patch("backend.app.worker_main.start_worker_runtime", start_rt),
        patch("backend.app.worker_main.stop_worker_runtime", stop_rt),
        patch("backend.app.worker_main.engine", fake_engine),
    ):
        await worker_main.run_worker(stop_signal=stop_signal)

    init_db.assert_awaited_once()
    repair.assert_awaited_once()
    acquire.assert_awaited_once()
    init_lib.assert_awaited_once()
    start_rt.assert_awaited_once()
    stop_rt.assert_awaited_once_with(fake_runtime)
    release.assert_awaited_once_with(fake_lease)
    fake_engine.dispose.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_control_job_dispatches_expected_handlers():
    scan_mock = AsyncMock()
    ingest_mock = AsyncMock()
    migrate_mock = AsyncMock()
    migration_id = str(uuid.uuid4())

    with (
        patch.object(media_workers.library_storage, "scan_library", scan_mock),
        patch.object(media_workers.library_storage, "ingest_library", ingest_mock),
        patch.object(media_workers.library_storage, "run_migration", migrate_mock),
    ):
        await media_workers._execute_control_job(
            SimpleNamespace(job_type=BackgroundJobType.SCAN_LIBRARY, payload=None, entity_id=None)
        )
        await media_workers._execute_control_job(
            SimpleNamespace(job_type=BackgroundJobType.INGEST_LIBRARY, payload=None, entity_id=None)
        )
        await media_workers._execute_control_job(
            SimpleNamespace(
                job_type=BackgroundJobType.STORAGE_MIGRATION,
                payload={"migration_id": migration_id},
                entity_id=None,
            )
        )

    scan_mock.assert_awaited_once()
    ingest_mock.assert_awaited_once()
    migrate_mock.assert_awaited_once_with(migration_id)


@pytest.mark.asyncio
async def test_execute_reload_tagger_updates_tagger_and_persists_status(monkeypatch):
    fake_candidate = SimpleNamespace(load=lambda: None, execution_provider="CPUExecutionProvider")
    fake_tagger = SimpleNamespace(
        _active=SimpleNamespace(execution_provider="CPUExecutionProvider"),
        active_name="wd_v3",
        status="ready",
        target=None,
        error=None,
        _loaded=True,
    )
    persist_mock = AsyncMock()
    media_workers.ml_startup_state.reset()
    media_workers.ml_startup_state.mark_ready()

    try:
        with (
            patch.object(media_workers, "create_tagger", return_value=fake_candidate),
            patch.object(media_workers, "_main_dep", side_effect=lambda _n, d: fake_tagger if _n == "tagger" else d),
            patch.object(media_workers, "_persist_tagger_status", persist_mock),
        ):
            await media_workers._execute_reload_tagger(
                SimpleNamespace(payload={"backend": "pixai_v1_336_int8"})
            )
    finally:
        media_workers.ml_startup_state.reset()

    assert fake_tagger.active_name == "pixai_v1_336_int8"
    assert fake_tagger.status == "ready"
    assert fake_tagger._active is fake_candidate
    persist_mock.assert_awaited_once()
    assert persist_mock.await_args.kwargs["persist_selected"] is True
    assert persist_mock.await_args.kwargs["status_value"] == "ready"


@pytest.mark.asyncio
async def test_ml_startup_state_wait_until_settled_resolves_after_failure():
    state = media_workers._MlStartupState()
    state.mark_failed(RuntimeError("boom"))
    await asyncio.wait_for(state.wait_until_settled(), timeout=1.0)


@pytest.mark.asyncio
async def test_initialize_ml_services_skips_stale_tagger_when_reload_tagger_active():
    calls: list[str] = []
    media_workers.ml_startup_state.reset()
    fake_tagger = SimpleNamespace(
        active_name="wd_v3",
        _active=SimpleNamespace(execution_provider="CPUExecutionProvider"),
        select=lambda b: calls.append(f"select:{b}"),
        load=lambda: calls.append("tagger.load"),
    )
    fake_ocr = SimpleNamespace(load=lambda: calls.append("ocr.load"))
    fake_embedding = SimpleNamespace(load=lambda: calls.append("embedding.load"))
    persist_mock = AsyncMock()
    load_saved_mock = AsyncMock(return_value="wd_v3")

    class _FakeCtx:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    deps = {
        "load_saved_tagger_backend": load_saved_mock,
        "ml_startup_state": media_workers.ml_startup_state,
        "tagger": fake_tagger,
        "ocr_backend": fake_ocr,
        "embedding_backend": fake_embedding,
        "AsyncSessionLocal": lambda: _FakeCtx(),
    }

    class _RepoStub:
        def __init__(self, _db):
            pass

        async def has_active_jobs(self, job_types):
            assert job_types == (BackgroundJobType.RELOAD_TAGGER,)
            return True

    try:
        with (
            patch.object(media_workers, "_main_dep", side_effect=lambda name, default: deps.get(name, default)),
            patch.object(media_workers, "BackgroundJobRepository", _RepoStub),
            patch.object(media_workers, "_persist_tagger_status", persist_mock),
        ):
            await media_workers._initialize_ml_services()
            await media_workers.ml_startup_state.wait_until_ready()
    finally:
        media_workers.ml_startup_state.reset()

    load_saved_mock.assert_not_awaited()
    persist_mock.assert_not_awaited()
    assert calls == ["ocr.load", "embedding.load"]


@pytest.mark.asyncio
async def test_reap_exhausted_reload_tagger_job_resets_app_settings_and_emits_event():
    from backend.app.models.background_jobs import BackgroundJobStatus

    failed_job = SimpleNamespace(
        id=uuid.uuid4(),
        job_type=BackgroundJobType.RELOAD_TAGGER,
        status=BackgroundJobStatus.failed.value,
        entity_id=None,
        last_error="Worker lease expired",
    )
    fake_row = SimpleNamespace(
        tagger_active_backend="wd_v3",
        tagger_backend=None,
        tagger_status="failed",
        tagger_target_backend=None,
        tagger_error="Worker timed out while switching tagger",
        tagger_execution_provider="CPUExecutionProvider",
    )
    fake_db = SimpleNamespace(commit=AsyncMock())

    class _FakeCtx:
        async def __aenter__(self):
            return fake_db

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _RepoStub:
        def __init__(self, _db):
            pass

        async def reclaim_stale_jobs_with_details(self, _timeout):
            return 1, [failed_job]

        async def prune_finished(self, _days):
            return 0

    update_mock = AsyncMock(return_value=fake_row)
    publish_mock = AsyncMock()
    listener = SimpleNamespace(wake=lambda _x: None)

    with (
        patch.object(media_workers, "_main_dep", side_effect=lambda name, default: (lambda: _FakeCtx()) if name == "AsyncSessionLocal" else default),
        patch.object(media_workers, "BackgroundJobRepository", _RepoStub),
        patch.object(media_workers, "update_tagger_runtime_status", update_mock),
        patch.object(media_workers, "publish_event", publish_mock),
    ):
        await media_workers._reap_stale_jobs_once(listener)

    update_mock.assert_awaited_once_with(
        fake_db,
        status="failed",
        target_backend=None,
        error="Worker timed out while switching tagger",
    )
    publish_mock.assert_awaited_once()
    assert publish_mock.await_args.args[1] == media_workers.EVENT_TAGGER_UPDATED
    assert publish_mock.await_args.args[2]["status"] == "failed"
    assert publish_mock.await_args.args[2]["target"] is None
    fake_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_reap_exhausted_tag_media_job_reconciles_media_and_batch_items():
    from backend.app.models.background_jobs import BackgroundJobStatus
    from backend.app.models.media import TaggingStatus
    from backend.app.models.processing import BatchStatus, ItemStatus, ProcessingStep

    media_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    failed_job = SimpleNamespace(
        id=uuid.uuid4(),
        job_type=BackgroundJobType.TAG_MEDIA,
        status=BackgroundJobStatus.failed.value,
        entity_id=media_id,
        last_error="Worker lease expired",
    )
    media = SimpleNamespace(
        id=media_id,
        tagging_status=TaggingStatus.PROCESSING,
        tagging_error=None,
        version=3,
    )
    batch_item = SimpleNamespace(
        batch_id=batch_id,
        media_id=media_id,
        status=ItemStatus.processing,
        step=ProcessingStep.ingest,
        progress_percent=10,
        error=None,
    )
    batch = SimpleNamespace(id=batch_id, status=BatchStatus.failed)

    class _ScalarList:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return self

        def all(self):
            return self._rows

    fake_db = SimpleNamespace(
        get=AsyncMock(return_value=media),
        execute=AsyncMock(return_value=_ScalarList([batch_item])),
        flush=AsyncMock(),
        commit=AsyncMock(),
    )

    class _FakeCtx:
        async def __aenter__(self):
            return fake_db

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _RepoStub:
        def __init__(self, _db):
            pass

        async def reclaim_stale_jobs_with_details(self, _timeout):
            return 1, [failed_job]

        async def prune_finished(self, _days):
            return 0

    publish_mock = AsyncMock()
    upload_instance = SimpleNamespace(_refresh_import_batch_status=AsyncMock(return_value=batch))

    with (
        patch.object(media_workers, "_main_dep", side_effect=lambda name, default: (lambda: _FakeCtx()) if name == "AsyncSessionLocal" else default),
        patch.object(media_workers, "BackgroundJobRepository", _RepoStub),
        patch.object(media_workers, "MediaUploadService", return_value=upload_instance),
        patch.object(media_workers, "publish_event", publish_mock),
    ):
        await media_workers._reap_stale_jobs_once()

    assert media.tagging_status == TaggingStatus.FAILED
    assert media.tagging_error == "Worker lease expired"
    assert batch_item.status == ItemStatus.failed
    assert batch_item.step == ProcessingStep.tag
    assert batch_item.progress_percent == 100
    assert [call.args[1] for call in publish_mock.await_args_list] == [
        media_workers.EVENT_MEDIA_UPDATED,
        media_workers.EVENT_BATCH_UPDATED,
    ]
    fake_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_job_pool_scan_library_storage_unavailable_defers_without_idle_event():
    from backend.app.storage.filesystem import StorageUnavailable

    job = SimpleNamespace(
        id=uuid.uuid4(),
        job_type=BackgroundJobType.SCAN_LIBRARY,
        payload=None,
        entity_id=None,
    )
    stop_event = asyncio.Event()
    events: list[str] = []
    defer_mock = AsyncMock()
    fail_mock = AsyncMock()
    idle_mock = AsyncMock()
    claim_calls = 0

    class _FakeDB:
        async def commit(self):
            events.append("commit")

    class _FakeCtx:
        async def __aenter__(self):
            return _FakeDB()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _RepoStub:
        def __init__(self, _db):
            pass

        async def claim_next(self, _types, _worker_id):
            nonlocal claim_calls
            claim_calls += 1
            if claim_calls == 1:
                return job
            stop_event.set()
            return None

        async def defer_for_storage(self, job_id, retry_delay_seconds=15.0):
            events.append("defer")
            stop_event.set()
            await defer_mock(job_id, retry_delay_seconds=retry_delay_seconds)

        async def fail(self, job_id, error):
            await fail_mock(job_id, error)

    async def _handler(_job):
        raise StorageUnavailable("NAS offline")

    listener = SimpleNamespace(
        register_pool=lambda _name, _types: asyncio.Event(),
        wait_for_pool=AsyncMock(),
    )

    with (
        patch.object(media_workers, "_main_dep", side_effect=lambda name, default: (lambda: _FakeCtx()) if name == "AsyncSessionLocal" else default),
        patch.object(media_workers, "BackgroundJobRepository", _RepoStub),
        patch.object(media_workers, "_publish_storage_idle_after_error", idle_mock),
    ):
        await media_workers._run_job_pool(
            pool_name="control",
            job_types=media_workers.CONTROL_JOB_TYPES,
            handler=_handler,
            listener=listener,
            stop_event=stop_event,
        )

    defer_mock.assert_awaited_once()
    fail_mock.assert_not_awaited()
    idle_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_run_job_pool_scan_library_terminal_fail_emits_idle_after_db_commit():
    from backend.app.models.background_jobs import BackgroundJobStatus

    job = SimpleNamespace(
        id=uuid.uuid4(),
        job_type=BackgroundJobType.SCAN_LIBRARY,
        status=BackgroundJobStatus.running.value,
        payload=None,
        entity_id=None,
    )
    stop_event = asyncio.Event()
    timeline: list[str] = []
    claim_calls = 0

    class _FakeDB:
        async def commit(self):
            timeline.append("commit")

    class _FakeCtx:
        async def __aenter__(self):
            return _FakeDB()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _RepoStub:
        def __init__(self, _db):
            pass

        async def claim_next(self, _types, _worker_id):
            nonlocal claim_calls
            claim_calls += 1
            if claim_calls == 1:
                return job
            return None

        async def fail(self, job_id, error):
            assert job_id == job.id
            job.status = BackgroundJobStatus.failed.value
            timeline.append("fail")
            stop_event.set()
            return job

    async def _handler(_job):
        raise RuntimeError("scan exploded")

    async def _idle():
        assert job.status == BackgroundJobStatus.failed.value
        timeline.append("publish_idle")

    listener = SimpleNamespace(
        register_pool=lambda _name, _types: asyncio.Event(),
        wait_for_pool=AsyncMock(),
    )

    with (
        patch.object(media_workers, "_main_dep", side_effect=lambda name, default: (lambda: _FakeCtx()) if name == "AsyncSessionLocal" else default),
        patch.object(media_workers, "BackgroundJobRepository", _RepoStub),
        patch.object(media_workers, "_publish_storage_idle_after_error", _idle),
    ):
        await media_workers._run_job_pool(
            pool_name="control",
            job_types=media_workers.CONTROL_JOB_TYPES,
            handler=_handler,
            listener=listener,
            stop_event=stop_event,
        )

    assert timeline == ["commit", "fail", "commit", "publish_idle"]


@pytest.mark.asyncio
async def test_execute_tag_media_rolls_back_after_precompute_failure(monkeypatch):
    media_id = uuid.uuid4()
    media_item = SimpleNamespace(id=media_id, file_status="available", tagging_status="pending")
    fake_db = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: media_item)),
        rollback=AsyncMock(),
        commit=AsyncMock(),
    )

    class _FakeCtx:
        async def __aenter__(self):
            return fake_db

        async def __aexit__(self, exc_type, exc, tb):
            return False

    fake_startup = SimpleNamespace(wait_until_ready=AsyncMock())
    upload_service = SimpleNamespace(mark_upload_batch_item_done=AsyncMock())
    tag_service = SimpleNamespace(tag_media=AsyncMock())
    processing_service = SimpleNamespace(
        precompute_review_suggestions_for_media=AsyncMock(side_effect=RuntimeError("db fail"))
    )
    enqueue_mock = AsyncMock()
    monkeypatch.setattr(media_workers.settings, "post_tag_worker_count", 1)

    deps = {
        "AsyncSessionLocal": lambda: _FakeCtx(),
        "ml_startup_state": fake_startup,
        "MediaProcessingService": lambda db, q: SimpleNamespace(),
        "MediaUploadService": lambda db, p, q: upload_service,
    }

    @asynccontextmanager
    async def _noop_storage_gate(*args, **kwargs):
        yield

    with (
        patch.object(media_workers.storage_gate, "operation", _noop_storage_gate),
        patch.object(media_workers, "_main_dep", side_effect=lambda name, default: deps.get(name, default)),
        patch.object(media_workers, "TagService", return_value=tag_service),
        patch.object(media_workers, "ProcessingService", return_value=processing_service),
        patch.object(media_workers, "enqueue_job", enqueue_mock),
    ):
        await media_workers._execute_tag_media(media_id)

    fake_db.rollback.assert_awaited_once()
    enqueue_mock.assert_awaited_once()
    fake_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_execute_reload_tagger_recovers_after_failed_initial_startup():
    media_workers.ml_startup_state.reset()
    media_workers.ml_startup_state.mark_failed(RuntimeError("initial download failed"))

    fake_candidate = SimpleNamespace(load=lambda: None, execution_provider="CPUExecutionProvider")
    fake_tagger = SimpleNamespace(
        _active=SimpleNamespace(execution_provider="CPUExecutionProvider"),
        active_name="wd_v3",
        status="failed",
        target=None,
        error="initial download failed",
        _loaded=False,
    )
    ocr_load = SimpleNamespace(load=lambda: None)
    emb_load = SimpleNamespace(load=lambda: None)
    persist_mock = AsyncMock()

    deps = {
        "tagger": fake_tagger,
        "ocr_backend": ocr_load,
        "embedding_backend": emb_load,
        "ml_startup_state": media_workers.ml_startup_state,
    }

    try:
        with (
            patch.object(media_workers, "create_tagger", return_value=fake_candidate),
            patch.object(media_workers, "_main_dep", side_effect=lambda name, default: deps.get(name, default)),
            patch.object(media_workers, "_persist_tagger_status", persist_mock),
        ):
            await media_workers._execute_reload_tagger(
                SimpleNamespace(payload={"backend": "pixai_v1_336_int8"})
            )
            await media_workers.ml_startup_state.wait_until_ready()
    finally:
        media_workers.ml_startup_state.reset()

    assert fake_tagger.status == "ready"
    assert fake_tagger.active_name == "pixai_v1_336_int8"


@pytest.mark.asyncio
async def test_reconcile_stuck_tagger_loading_state_clears_orphaned_loading():
    stuck_row = SimpleNamespace(
        tagger_active_backend="wd_v3",
        tagger_backend=None,
        tagger_status="loading",
        tagger_target_backend="pixai_v1_336_int8",
        tagger_error=None,
        tagger_execution_provider="CPUExecutionProvider",
    )
    updated_row = SimpleNamespace(
        tagger_active_backend="wd_v3",
        tagger_backend=None,
        tagger_status="failed",
        tagger_target_backend=None,
        tagger_error="Worker restarted while switching tagger",
        tagger_execution_provider="CPUExecutionProvider",
    )
    repo = SimpleNamespace(has_active_jobs=AsyncMock(return_value=False))
    db = SimpleNamespace()
    update_mock = AsyncMock(return_value=updated_row)
    publish_mock = AsyncMock()

    with (
        patch.object(media_workers, "get_app_settings_row", AsyncMock(return_value=stuck_row)),
        patch.object(media_workers, "update_tagger_runtime_status", update_mock),
        patch.object(media_workers, "publish_event", publish_mock),
    ):
        await media_workers._reconcile_stuck_tagger_loading_state(db, repo)

    update_mock.assert_awaited_once_with(
        db,
        status="failed",
        target_backend=None,
        error="Worker restarted while switching tagger",
    )
    publish_mock.assert_awaited_once()
    assert publish_mock.await_args.args[1] == media_workers.EVENT_TAGGER_UPDATED


@pytest.mark.asyncio
async def test_library_worker_enqueues_ingest_library_job_instead_of_direct_ingest(
    monkeypatch,
):
    from backend.app.services import library_storage

    class _StopLoop(BaseException):
        pass

    fake_db = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(ingest_interval_seconds=60)),
        commit=AsyncMock(),
    )

    class _FakeCtx:
        async def __aenter__(self):
            return fake_db

        async def __aexit__(self, exc_type, exc, tb):
            return False

    enqueue_mock = AsyncMock(return_value=SimpleNamespace(id=uuid.uuid4()))
    publish_mock = AsyncMock()
    ingest_mock = AsyncMock()

    monkeypatch.setattr(library_storage.settings, "demo_mode", False)
    monkeypatch.setattr(library_storage.storage_gate, "available", True)
    monkeypatch.setattr(library_storage.storage_gate, "paused", False)

    with (
        patch.object(library_storage, "AsyncSessionLocal", lambda: _FakeCtx()),
        patch.object(library_storage, "run_storage_io", AsyncMock(return_value=True)),
        patch.object(library_storage, "has_active_storage_jobs", AsyncMock(return_value=False)),
        patch.object(library_storage, "_latest_migration_status", AsyncMock(return_value=None)),
        patch.object(library_storage, "enqueue_job", enqueue_mock),
        patch.object(library_storage, "publish_storage_updated", publish_mock),
        patch.object(library_storage, "ingest_library", ingest_mock),
        patch.object(library_storage.asyncio, "sleep", AsyncMock(side_effect=_StopLoop())),
    ):
        with pytest.raises(_StopLoop):
            await library_storage.library_worker()

    ingest_mock.assert_not_awaited()
    enqueue_mock.assert_awaited_once_with(
        fake_db,
        BackgroundJobType.INGEST_LIBRARY,
        dedupe_key="ingest_library",
        priority=15,
        max_attempts=1,
    )
    publish_mock.assert_awaited_once()
    assert publish_mock.await_args.kwargs["scanning"] is True
    fake_db.commit.assert_awaited_once()
