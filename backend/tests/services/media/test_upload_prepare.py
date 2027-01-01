import asyncio
import hashlib
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest
from fastapi import UploadFile

from backend.app.config import settings
from backend.app.models.media import MediaType
from backend.app.services.media import upload


def _saved(tmp_path, name):
    path = tmp_path / f"{uuid.uuid4().hex}.png"
    path.write_bytes(name.encode())
    return SimpleNamespace(
        path=path, sha256=name, file_size=1, media_type=MediaType.IMAGE, mime_type="image/png"
    )


@pytest.fixture
def prepared_env(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)
    monkeypatch.setattr(
        upload,
        "extract_media_metadata",
        lambda *a: SimpleNamespace(
            width=1, height=1, duration_seconds=None, frame_count=1, captured_at=None
        ),
    )
    thumb = tmp_path / "thumb.webp"

    def assets(*args):
        thumb.write_bytes(b"x")
        return SimpleNamespace(
            thumbnail_path=str(thumb), poster_path=None, preview_path=None,
            preview_width=None, preview_height=None, dominant_color=None,
        )

    monkeypatch.setattr(upload, "generate_media_assets", assets)
    return thumb


@pytest.mark.asyncio
async def test_files_are_prepared_concurrently_but_bounded_and_in_order(
    monkeypatch, tmp_path, prepared_env
):
    running = peak = 0

    async def save(file):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return None if file.filename == "bad" else _saved(tmp_path, file.filename)

    monkeypatch.setattr(upload, "save_upload", save)
    names = ["a", "bad", "c", "d", "e", "f"]
    result = await upload.prepare_uploads([SimpleNamespace(filename=n) for n in names])
    assert peak == upload.PREPARE_CONCURRENCY
    assert [r and r.saved.sha256 for r in result] == ["a", None, "c", "d", "e", "f"]


@pytest.mark.asyncio
async def test_error_is_raised_after_the_other_files_finished(monkeypatch, tmp_path, prepared_env):
    finished = []

    async def save(file):
        if file.filename == "boom":
            raise OSError("disk")
        await asyncio.sleep(0.01)
        finished.append(file.filename)
        return _saved(tmp_path, file.filename)

    monkeypatch.setattr(upload, "save_upload", save)
    with pytest.raises(OSError):
        await upload.prepare_uploads([SimpleNamespace(filename=n) for n in ("boom", "b", "c")])
    assert sorted(finished) == ["b", "c"]


@pytest.mark.asyncio
async def test_duplicate_removes_its_file_and_thumbnail(
    monkeypatch, tmp_path, prepared_env, fake_db, stub_query, user
):
    # the first copy is only recognised late (its thumbnail exists), the second one early
    late, early = _saved(tmp_path, "late"), _saved(tmp_path, "early")
    monkeypatch.setattr(upload, "save_upload", AsyncMock(side_effect=[late, early]))
    stub_query.get_media_by_sha256.return_value = SimpleNamespace(id=uuid.uuid4(), deleted_at=None)
    workflow = upload.MediaUploadWorkflow(
        db=fake_db, query=stub_query, tags_repo=AsyncMock(), post_processor=AsyncMock()
    )
    monkeypatch.setattr(workflow, "_enqueue_background_jobs", AsyncMock())
    known = hashlib.sha256(b"known").hexdigest()
    stub_query.get_existing_sha256.return_value = {known}
    files = [
        UploadFile(filename="new.png", file=io.BytesIO(b"new")),
        UploadFile(filename="known.png", file=io.BytesIO(b"known")),
    ]
    assert await workflow._probable_duplicates([*files, files[0]]) == {1, 2}
    stub_query.get_existing_sha256.return_value = {known}
    response = await workflow.run(user=user, files=files, album_id=None, tags=None)
    assert response.duplicates == 2
    assert not late.path.exists() and not early.path.exists()
    assert not prepared_env.exists()


@pytest.mark.asyncio
async def test_failed_batch_leaves_no_files_behind(monkeypatch, tmp_path, prepared_env):
    async def save(file):
        if file.filename == "boom":
            raise OSError("disk")
        return _saved(tmp_path, file.filename)

    real_metadata = upload.extract_media_metadata

    def metadata(path, media_type):
        from pathlib import Path

        if Path(path).read_bytes() == b"unreadable":
            raise ValueError("metadata")
        return real_metadata(path, media_type)

    monkeypatch.setattr(upload, "save_upload", save)
    monkeypatch.setattr(upload, "extract_media_metadata", metadata)
    with pytest.raises((OSError, ValueError)):
        await upload.prepare_uploads(
            [SimpleNamespace(filename=n) for n in ("ok", "boom", "unreadable")]
        )
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == []


@pytest.mark.asyncio
async def test_unknown_album_is_refused_before_anything_is_stored(
    monkeypatch, fake_db, stub_query, user
):
    from backend.app.errors.error import AppError
    from backend.app.repositories.albums import AlbumRepository

    prepare = AsyncMock()
    monkeypatch.setattr(upload, "prepare_uploads", prepare)
    monkeypatch.setattr(AlbumRepository, "get_by_id", AsyncMock(return_value=None))
    service = upload.MediaUploadService(fake_db, SimpleNamespace(), stub_query)
    with pytest.raises(AppError) as refused:
        await service.upload_files(user, [SimpleNamespace(filename="a")], album_id=uuid.uuid4())
    assert refused.value.status_code == 404
    prepare.assert_not_awaited()
    fake_db.commit.assert_not_awaited()

@pytest.mark.asyncio
async def test_partial_thumbnail_is_removed_on_preview_failure(monkeypatch, tmp_path, prepared_env):
    from backend.app.utils.storage import thumbnail_path

    saved = _saved(tmp_path, "image")
    monkeypatch.setattr(upload, "save_upload", AsyncMock(return_value=saved))

    def fail_after_thumbnail(path, media_type, file_id):
        thumb = thumbnail_path(file_id)
        thumb.parent.mkdir(parents=True, exist_ok=True)
        thumb.write_bytes(b"thumbnail")
        raise OSError("preview write failed")

    monkeypatch.setattr(upload, "generate_media_assets", fail_after_thumbnail)
    with pytest.raises(OSError, match="preview write failed"):
        await upload.prepare_upload(SimpleNamespace())
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


@pytest.mark.asyncio
@pytest.mark.parametrize("from_url", [False, True])
async def test_smart_album_refused_before_upload(monkeypatch, fake_db, stub_query, user, from_url):
    from backend.app.errors.error import AppError
    from backend.app.repositories.albums import AlbumRepository

    album = SimpleNamespace(smart_query={"tag": ["cat"]})
    monkeypatch.setattr(AlbumRepository, "get_by_id", AsyncMock(return_value=album))
    service = upload.MediaUploadService(fake_db, SimpleNamespace(), stub_query)
    with pytest.raises(AppError) as refused:
        if from_url:
            await service.ingest_url(user, "https://example.com/image", album_id=uuid.uuid4())
        else:
            await service.upload_files(user, [SimpleNamespace(filename="a")], album_id=uuid.uuid4())
    assert refused.value.status_code == 422
    assert fake_db.added == []
    fake_db.commit.assert_not_awaited()
