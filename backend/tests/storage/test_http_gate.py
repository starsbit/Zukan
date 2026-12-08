import asyncio
from types import SimpleNamespace
import httpx
import pytest

from backend.app.config import settings
from backend.app.services import storage_gate as module
from backend.app.storage.filesystem import StorageUnavailable, prepare_library_root


@pytest.mark.asyncio
async def test_disconnected_mount_keeps_metadata_accessible_but_blocks_assets_and_uploads(
    tmp_path, monkeypatch
):
    identity = prepare_library_root(tmp_path)
    (tmp_path / ".zukan-library-id").unlink()
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(settings, "library_root_identity", identity)
    monkeypatch.setattr(module, "storage_gate", module.StorageGate())

    async def app(scope, receive, send):
        from starlette.responses import JSONResponse

        await JSONResponse({"ok": True})(scope, receive, send)

    transport = httpx.ASGITransport(app=module.StorageMiddleware(app))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/api/v1/media")).status_code == 200
        assert (await client.get("/api/v1/me")).status_code == 200
        assert (await client.get("/api/v1/media/test/file")).status_code == 503
        assert (await client.get("/api/v1/media/test/preview")).status_code == 503
        assert (await client.post("/api/v1/media/upload")).status_code == 503
        assert (await client.get("/api/v1/albums/test/download")).status_code == 503
        assert (await client.get("/api/v1/admin/storage")).status_code == 200
        assert (await client.get("/api/v1/events")).status_code == 200


@pytest.mark.asyncio
async def test_read_availability_uses_ttl_cache_and_rechecks_after_expiry(
    tmp_path, monkeypatch
):
    calls = 0
    now = {"value": 100.0}
    filesystem = SimpleNamespace(
        root=tmp_path,
        identity="id-1",
        mount_path=None,
        available=lambda: _count_available(),
    )

    def _count_available():
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr(module, "current_filesystem", lambda: filesystem)
    monkeypatch.setattr(module.time, "monotonic", lambda: now["value"])
    gate = module.StorageGate()

    async with gate.operation(writer=False, require_available=True):
        pass
    async with gate.operation(writer=False, require_available=True):
        pass
    assert calls == 1

    # Writers always check live even within the read TTL window.
    async with gate.operation(writer=True):
        pass
    assert calls == 2

    # Advancing past the 2.0s TTL expires the read cache.
    now["value"] += 2.1
    async with gate.operation(writer=False, require_available=True):
        pass
    assert calls == 3


@pytest.mark.asyncio
async def test_read_availability_cache_invalidated_on_storage_unavailable_and_migration(
    tmp_path, monkeypatch
):
    calls = 0
    filesystem = SimpleNamespace(
        root=tmp_path,
        identity="id-1",
        mount_path=None,
        available=lambda: _count_available(),
    )

    def _count_available():
        nonlocal calls
        calls += 1
        return True

    monkeypatch.setattr(module, "current_filesystem", lambda: filesystem)
    monkeypatch.setattr(module.time, "monotonic", lambda: 50.0)
    gate = module.StorageGate()

    async with gate.operation(writer=False, require_available=True):
        pass
    assert calls == 1

    with pytest.raises(StorageUnavailable):
        async with gate.operation(writer=False, require_available=True):
            raise StorageUnavailable("mount dropped")

    async with gate.operation(writer=False, require_available=True):
        pass
    assert calls == 2

    async with gate.migration():
        pass

    async with gate.operation(writer=False, require_available=True):
        pass
    assert calls == 3


@pytest.mark.asyncio
async def test_in_flight_read_availability_invalidated_mid_flight_does_not_cache_stale_true(
    tmp_path, monkeypatch
):
    calls = 0
    filesystem = SimpleNamespace(
        root=tmp_path,
        identity="id-1",
        mount_path=None,
        available=lambda: True,
    )
    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _blocking_read_io(fn, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            in_flight.set()
            await release.wait()
        return fn(*args, **kwargs)

    monkeypatch.setattr(module, "current_filesystem", lambda: filesystem)
    monkeypatch.setattr(module, "run_storage_read_io", _blocking_read_io)
    monkeypatch.setattr(module.time, "monotonic", lambda: 100.0)
    gate = module.StorageGate()

    async def _run_reader():
        async with gate.operation(writer=False, require_available=True):
            pass

    reader_task = asyncio.create_task(_run_reader())
    await in_flight.wait()

    # Invalidate mid-flight via migration; the in-flight check must not repopulate cache.
    async with gate.migration():
        pass
    release.set()
    await reader_task

    assert gate._read_cache_key is None
    assert gate._read_cache_expires_at == 0.0

    # Subsequent reader must re-check live instead of hitting a stale cached True.
    async with gate.operation(writer=False, require_available=True):
        pass
    assert calls == 2


@pytest.mark.asyncio
async def test_in_flight_read_availability_does_not_overwrite_unavailable_flag(
    tmp_path, monkeypatch
):
    filesystem = SimpleNamespace(
        root=tmp_path,
        identity="id-1",
        mount_path=None,
        available=lambda: True,
    )
    in_flight = asyncio.Event()
    release = asyncio.Event()

    async def _blocking_read_io(fn, *args, **kwargs):
        in_flight.set()
        await release.wait()
        return fn(*args, **kwargs)

    monkeypatch.setattr(module, "current_filesystem", lambda: filesystem)
    monkeypatch.setattr(module, "run_storage_read_io", _blocking_read_io)
    gate = module.StorageGate()

    async def _run_reader():
        async with gate.operation(writer=False, require_available=True):
            pass

    reader_task = asyncio.create_task(_run_reader())
    await in_flight.wait()

    gate.invalidate_availability_cache()
    gate.available = False
    release.set()
    await reader_task

    assert gate.available is False
    assert gate._read_cache_key is None
    assert gate._read_cache_expires_at == 0.0
