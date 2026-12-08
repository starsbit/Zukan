from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

from PIL import Image
import pytest

from backend.app.config import settings
from backend.app.models.media import MediaType, ProcessingStatus
from backend.app.storage.filesystem import StorageUnavailable
from backend.app.workers import media_workers


class _ExecResult:
    def __init__(self, ids):
        self._ids = ids

    def scalars(self):
        return self

    def all(self):
        return self._ids


class _FakeDB:
    def __init__(self, records: dict[uuid.UUID, object], candidate_ids: list[uuid.UUID]):
        self._records = records
        self._candidate_ids = candidate_ids
        self.commit = AsyncMock()

    async def execute(self, _stmt):
        return _ExecResult(self._candidate_ids)

    async def get(self, _model, media_id: uuid.UUID):
        return self._records.get(media_id)


def _session_factory(fake_db: _FakeDB):
    @asynccontextmanager
    async def _ctx():
        yield fake_db

    return _ctx


def _patch_backfill_deps(monkeypatch: pytest.MonkeyPatch, fake_db: _FakeDB) -> None:
    session_factory = _session_factory(fake_db)
    monkeypatch.setattr(media_workers, "AsyncSessionLocal", session_factory)
    if (main_mod := sys.modules.get("backend.app.main")) is not None:
        monkeypatch.setattr(main_mod, "AsyncSessionLocal", session_factory, raising=False)
    monkeypatch.setattr(
        media_workers.storage_gate,
        "operation",
        lambda **kwargs: _async_noop_ctx(),
    )


@pytest.mark.anyio
async def test_preview_backfill_batch_updates_image_and_skips_failures(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)

    ok_id = uuid.uuid4()
    bad_id = uuid.uuid4()
    img_path = tmp_path / f"{ok_id.hex}.png"
    Image.new("RGB", (60, 40), (32, 64, 96)).save(img_path)

    ok_media = SimpleNamespace(
        id=ok_id,
        media_type=MediaType.IMAGE,
        filepath=str(img_path),
        poster_path=None,
        preview_path=None,
        preview_width=None,
        preview_height=None,
        dominant_color=None,
        deleted_at=None,
        file_status="available",
        poster_status=ProcessingStatus.NOT_APPLICABLE,
    )
    bad_media = SimpleNamespace(
        id=bad_id,
        media_type=MediaType.IMAGE,
        filepath=str(tmp_path / "missing.png"),
        poster_path=None,
        preview_path=None,
        preview_width=None,
        preview_height=None,
        dominant_color=None,
        deleted_at=None,
        file_status="available",
        poster_status=ProcessingStatus.NOT_APPLICABLE,
    )

    records = {ok_id: ok_media, bad_id: bad_media}
    fake_db = _FakeDB(records, [ok_id, bad_id])
    _patch_backfill_deps(monkeypatch, fake_db)

    failed_ids: set[uuid.UUID] = set()
    fetched, processed = await media_workers._run_preview_backfill_batch(
        failed_ids, batch_size=5, item_delay_seconds=0.0
    )

    assert fetched == 2
    assert processed == 1
    assert ok_media.preview_path is not None
    assert (ok_media.preview_width, ok_media.preview_height) == (60, 40)
    assert ok_media.dominant_color == "#204060"
    assert bad_id in failed_ids
    fake_db.commit.assert_awaited_once()


@pytest.mark.anyio
async def test_preview_backfill_prefers_existing_poster_for_video_avoiding_ffmpeg(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)

    vid_id = uuid.uuid4()
    poster_file = tmp_path / "poster.webp"
    Image.new("RGB", (80, 45), (17, 34, 51)).save(poster_file, "WEBP", lossless=True)

    media = SimpleNamespace(
        id=vid_id,
        media_type=MediaType.VIDEO,
        filepath=str(tmp_path / "clip.mp4"),
        poster_path=str(poster_file),
        preview_path=None,
        preview_width=None,
        preview_height=None,
        dominant_color=None,
        deleted_at=None,
        file_status="available",
        poster_status=ProcessingStatus.DONE,
    )

    fake_db = _FakeDB({vid_id: media}, [vid_id])
    _patch_backfill_deps(monkeypatch, fake_db)

    def _forbid_ffmpeg(*args, **kwargs):
        raise AssertionError("ffmpeg should not be called when poster_path exists")

    monkeypatch.setattr(media_workers, "_extract_video_poster", _forbid_ffmpeg)

    failed_ids: set[uuid.UUID] = set()
    fetched, processed = await media_workers._run_preview_backfill_batch(
        failed_ids, batch_size=5, item_delay_seconds=0.0
    )

    assert (fetched, processed) == (1, 1)
    assert media.preview_path is not None
    assert (media.preview_width, media.preview_height) == (80, 45)
    assert media.dominant_color == "#112233"


@pytest.mark.anyio
async def test_preview_backfill_worker_backs_off_15s_on_storage_unavailable(monkeypatch):
    sleeps: list[float] = []

    async def _raise_unavailable(*args, **kwargs):
        raise StorageUnavailable("disconnected")

    async def _fake_sleep(seconds: float):
        sleeps.append(seconds)
        raise asyncio.CancelledError

    monkeypatch.setattr(
        media_workers, "_run_preview_backfill_batch", _raise_unavailable
    )
    monkeypatch.setattr(media_workers.asyncio, "sleep", _fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await media_workers.preview_backfill_worker()

    assert sleeps == [15.0]


@asynccontextmanager
async def _async_noop_ctx():
    yield
