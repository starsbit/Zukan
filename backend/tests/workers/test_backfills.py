from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from backend.app.ml.ocr import OCR_VERSION
from backend.app.models.media import MediaType
from backend.app.workers import backfills


class _Result:
    def __init__(self, values):
        self._values = values

    def scalars(self):
        return self

    def all(self):
        return self._values

    def scalar_one_or_none(self):
        return self._values[0] if self._values else None


class _FakeDB:
    def __init__(self, results, records=None):
        self._results = list(results)
        self._records = records or {}
        self.commit = AsyncMock()

    async def execute(self, _stmt):
        return _Result(self._results.pop(0) if self._results else [])

    async def get(self, _model, media_id):
        return self._records.get(media_id)


def _sessions(db):
    @asynccontextmanager
    async def _ctx():
        yield db

    return _ctx


@asynccontextmanager
async def _noop_gate(**_kwargs):
    yield


@pytest.fixture(autouse=True)
def _no_storage_gate(monkeypatch):
    monkeypatch.setattr(backfills.storage_gate, "operation", lambda **kw: _noop_gate())


@pytest.mark.asyncio
async def test_fingerprint_batch_sets_phash_and_remembers_failures(monkeypatch):
    good = SimpleNamespace(id=uuid.uuid4(), phash=None)
    bad = SimpleNamespace(id=uuid.uuid4(), phash=None)
    db = _FakeDB([[good, bad]])
    monkeypatch.setattr(
        backfills, "compute_media_phash", lambda media: "00ff00ff00ff00ff" if media is good else None
    )
    failed: set[uuid.UUID] = set()
    fetched, processed = await backfills.run_fingerprint_backfill_batch(
        failed, batch_size=5, session_local=_sessions(db)
    )
    assert (fetched, processed) == (2, 1)
    assert good.phash == "00ff00ff00ff00ff"
    assert failed == {bad.id}
    db.commit.assert_awaited_once()


def test_compute_media_phash_prefers_preview(monkeypatch, tmp_path):
    preview = tmp_path / "preview.webp"
    Image.new("RGB", (64, 64), "red").save(preview)
    monkeypatch.setattr(backfills, "resolve_media_path", lambda value: tmp_path / value)
    media = SimpleNamespace(
        preview_path="preview.webp",
        poster_path=None,
        filepath="missing.png",
        media_type=MediaType.IMAGE,
    )
    assert len(backfills.compute_media_phash(media)) == 16
    media.preview_path = None
    assert backfills.compute_media_phash(media) is None


@pytest.mark.asyncio
async def test_ocr_refresh_item_rereads_and_stamps_version():
    media = SimpleNamespace(
        id=uuid.uuid4(), filepath="a.png", media_type=MediaType.IMAGE, ocr_text="noise", ocr_version=None
    )
    db = _FakeDB([[media.id]], {media.id: media})
    model = SimpleNamespace(extract_text=AsyncMock(return_value=None))
    assert await backfills.run_ocr_refresh_item(set(), ocr_model=model, session_local=_sessions(db))
    assert media.ocr_text is None
    assert media.ocr_version == OCR_VERSION
    db.commit.assert_awaited_once()

    empty = _FakeDB([[]])
    assert not await backfills.run_ocr_refresh_item(set(), ocr_model=model, session_local=_sessions(empty))


@pytest.mark.asyncio
async def test_ocr_refresh_item_skips_failures():
    media = SimpleNamespace(id=uuid.uuid4(), filepath="a.png", media_type=MediaType.IMAGE, ocr_text="x", ocr_version=None)
    db = _FakeDB([[media.id]], {media.id: media})
    model = SimpleNamespace(extract_text=AsyncMock(side_effect=RuntimeError("boom")))
    failed: set[uuid.UUID] = set()
    assert await backfills.run_ocr_refresh_item(failed, ocr_model=model, session_local=_sessions(db))
    assert failed == {media.id}
    assert media.ocr_version is None
