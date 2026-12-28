from __future__ import annotations

import io
import uuid
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from fastapi import UploadFile
from starlette.datastructures import Headers

from backend.app.config import settings
from backend.app.models.media import MediaType
from backend.app.utils.storage import (
    delete_file,
    delete_media_files,
    ffmpeg_available,
    poster_path,
    preview_path,
    save_bytes,
    save_upload,
    shard_path,
    thumbnail_path,
    zip_media,
)


@pytest.fixture(autouse=True)
def _reset_relative_library_paths(monkeypatch):
    monkeypatch.setattr(settings, "library_paths_relative", False)


def test_shard_thumbnail_poster_paths_have_expected_suffixes():
    fid = uuid.uuid4()
    assert shard_path(fid, ".jpg").name.endswith(".jpg")
    assert thumbnail_path(fid).name.endswith("_thumb.webp")
    assert poster_path(fid).name.endswith("_poster.webp")
    assert preview_path(fid).name.endswith("_preview.webp")


@pytest.mark.asyncio
async def test_save_upload_valid_and_invalid(tmp_path):
    from backend.app import config as config_module
    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        upload = UploadFile(filename="x.webp", file=io.BytesIO(b"abc"), headers=Headers({"content-type": "image/webp"}))
        saved = await save_upload(upload)
        assert saved is not None
        assert saved.path.exists()

        bad = UploadFile(filename="x.bin", file=io.BytesIO(b"abc"), headers=Headers({"content-type": "application/octet-stream"}))
        assert await save_upload(bad) is None
    finally:
        config_module.settings.storage_dir = old


@pytest.mark.asyncio
async def test_save_upload_prefers_magika_detection_over_declared_mime(tmp_path):
    from backend.app import config as config_module

    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        upload = UploadFile(
            filename="x.jpg",
            file=io.BytesIO(b"GIF89a\x01\x00\x01\x00"),
            headers=Headers({"content-type": "image/jpeg"}),
        )

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("backend.app.utils.media_detection._detect_magika_mime_type", lambda content: "image/gif")
            saved = await save_upload(upload)

        assert saved is not None
        assert saved.path.suffix == ".gif"
        assert saved.mime_type == "image/gif"
        assert saved.media_type == MediaType.GIF
    finally:
        config_module.settings.storage_dir = old


@pytest.mark.asyncio
async def test_save_bytes_falls_back_to_declared_supported_mime(tmp_path):
    from backend.app import config as config_module

    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("backend.app.utils.media_detection._detect_magika_mime_type", lambda content: "application/octet-stream")
            saved = await save_bytes(b"bitmap-ish", declared_mime_type="image/bmp", source_name="x.bin")

        assert saved is not None
        assert saved.path.suffix == ".bmp"
        assert saved.mime_type == "image/bmp"
        assert saved.media_type == MediaType.IMAGE
    finally:
        config_module.settings.storage_dir = old


@pytest.mark.asyncio
async def test_save_bytes_supports_avif_mime_and_extension(tmp_path):
    from backend.app import config as config_module

    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("backend.app.utils.media_detection._detect_magika_mime_type", lambda content: None)
            saved = await save_bytes(b"avif-ish", declared_mime_type="image/avif", source_name="cover.avif")

        assert saved is not None
        assert saved.path.suffix == ".avif"
        assert saved.mime_type == "image/avif"
        assert saved.media_type == MediaType.IMAGE
    finally:
        config_module.settings.storage_dir = old


@pytest.mark.asyncio
async def test_save_bytes_normalizes_supported_aliases_to_canonical_mime(tmp_path):
    from backend.app import config as config_module

    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("backend.app.utils.media_detection._detect_magika_mime_type", lambda content: None)
            saved = await save_bytes(
                b"video-ish",
                declared_mime_type="application/x-matroska",
                source_name="clip.bin",
            )

        assert saved is not None
        assert saved.path.suffix == ".mkv"
        assert saved.mime_type == "video/x-matroska"
        assert saved.media_type == MediaType.VIDEO
    finally:
        config_module.settings.storage_dir = old


@pytest.mark.asyncio
async def test_save_bytes_falls_back_to_source_extension_when_needed(tmp_path):
    from backend.app import config as config_module

    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("backend.app.utils.media_detection._detect_magika_mime_type", lambda content: None)
            saved = await save_bytes(
                b"video-ish",
                declared_mime_type="application/octet-stream",
                source_name="https://example.test/media/clip.mkv?download=1",
            )

        assert saved is not None
        assert saved.path.suffix == ".mkv"
        assert saved.mime_type == "video/x-matroska"
        assert saved.media_type == MediaType.VIDEO
    finally:
        config_module.settings.storage_dir = old


@pytest.mark.asyncio
async def test_save_bytes_rejects_unsupported_when_detection_fails(tmp_path):
    from backend.app import config as config_module

    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("backend.app.utils.media_detection._detect_magika_mime_type", lambda content: None)
            saved = await save_bytes(
                b"plain-text",
                declared_mime_type="application/octet-stream",
                source_name="notes.txt",
            )

        assert saved is None
    finally:
        config_module.settings.storage_dir = old


def test_delete_media_files_and_delete_file(tmp_path, monkeypatch):
    f = tmp_path / "abc.txt"
    f.write_text("x")
    delete_media_files(str(f))
    assert not f.exists()
    tmp_path.mkdir(parents=True, exist_ok=True)

    uid = uuid.uuid4()
    media = tmp_path / f"{uid}.jpg"
    media.write_text("x")
    thumb = tmp_path / f"{uid}_thumb.webp"
    thumb.write_text("x")
    post = tmp_path / f"{uid}_poster.webp"
    post.write_text("x")
    legacy_post = tmp_path / f"{uid}_poster.png"
    legacy_post.write_text("x")
    prev = tmp_path / f"{uid}_preview.webp"
    prev.write_text("x")

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)
    delete_file(str(media))
    assert not media.exists()
    assert not thumb.exists()
    assert not post.exists()
    assert not legacy_post.exists()
    assert not prev.exists()


@pytest.mark.parametrize("relative_mode", [False, True])
def test_delete_file_removes_sharded_assets_and_legacy_png_poster(
    tmp_path, monkeypatch, relative_mode
):
    from backend.app.utils.library_paths import stored_path

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", relative_mode)

    uid = uuid.uuid4()
    media = shard_path(uid, ".mp4")
    thumb = thumbnail_path(uid)
    post_webp = poster_path(uid)
    post_png = post_webp.with_suffix(".png")
    prev = preview_path(uid)

    for path in (media, thumb, post_webp, post_png, prev):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")

    delete_file(stored_path(media))
    for path in (media, thumb, post_webp, post_png, prev):
        assert not path.exists()


def test_zip_media_handles_duplicates_and_missing_files(tmp_path):
    f1 = tmp_path / "a.jpg"
    f2 = tmp_path / "b.jpg"
    f1.write_text("1")
    f2.write_text("2")
    rows = [
        SimpleNamespace(filepath=str(f1), filename="dup.jpg", original_filename="extensionless-original"),
        SimpleNamespace(filepath=str(f2), filename="dup.jpg", original_filename="also-extensionless"),
        SimpleNamespace(filepath=str(tmp_path / "missing.jpg"), filename="missing.jpg", original_filename="missing"),
    ]
    data = zip_media(rows)
    with ZipFile(data) as zf:
        names = sorted(zf.namelist())
    assert names == ["dup.jpg", "dup_1.jpg"]


def test_iter_zip_media_streams_large_files_in_chunks(tmp_path):
    from backend.app.utils.storage import iter_zip_media

    payloads = {}
    rows = []
    for i in range(3):
        data = bytes([i]) * (300 * 1024 + i)
        path = tmp_path / f"f{i}.png"
        path.write_bytes(data)
        payloads[f"f{i}.png"] = data
        rows.append(SimpleNamespace(filepath=str(path), filename=f"f{i}.png"))

    chunks = list(iter_zip_media(rows, chunk_size=64 * 1024))

    assert len(chunks) > 3
    assert max(len(c) for c in chunks) < 200 * 1024
    with ZipFile(io.BytesIO(b"".join(chunks))) as zf:
        assert zf.testzip() is None
        assert {n: zf.read(n) for n in zf.namelist()} == payloads


def test_iter_zip_media_writes_metadata_json(tmp_path):
    import json
    import uuid as _uuid
    from backend.app.utils.storage import iter_zip_media

    rows = []
    for name in ("metadata.json", "a.png", "a.png"):
        path = tmp_path / f"{_uuid.uuid4()}.bin"
        path.write_bytes(b"x")
        rows.append(SimpleNamespace(id=_uuid.uuid4(), filepath=str(path), filename=name))
    gone = SimpleNamespace(id=_uuid.uuid4(), filepath=str(tmp_path / "gone.png"), filename="gone.png")
    meta = {rows[1].id: {"id": str(rows[1].id), "tags": ["1girl"], "series": ["fate"]}}

    data = b"".join(iter_zip_media(rows + [gone], metadata=meta))

    with ZipFile(io.BytesIO(data)) as zf:
        assert sorted(zf.namelist()) == ["a.png", "a_1.png", "metadata.json", "metadata_1.json"]
        doc = json.loads(zf.read("metadata.json"))
    assert doc["count"] == 3
    by_file = {item["file"]: item for item in doc["items"]}
    assert by_file["a.png"]["tags"] == ["1girl"]
    assert by_file["a.png"]["series"] == ["fate"]
    assert by_file["metadata_1.json"]["id"] == str(rows[0].id)
    assert doc["missing"] == [{"id": str(gone.id), "filename": "gone.png"}]


def test_iter_zip_media_without_metadata_has_no_metadata_file(tmp_path):
    from backend.app.utils.storage import iter_zip_media

    path = tmp_path / "a.png"
    path.write_bytes(b"x")
    data = b"".join(iter_zip_media([SimpleNamespace(filepath=str(path), filename="a.png")]))
    with ZipFile(io.BytesIO(data)) as zf:
        assert zf.namelist() == ["a.png"]


def test_iter_zip_media_empty_selection_is_valid_zip():
    from backend.app.utils.storage import iter_zip_media

    with ZipFile(io.BytesIO(b"".join(iter_zip_media([])))) as zf:
        assert zf.namelist() == []


def test_ffmpeg_available_returns_bool():
    assert isinstance(ffmpeg_available(), bool)


@pytest.mark.asyncio
async def test_nas_upload_uses_share_permissions_without_chmod(tmp_path, monkeypatch):
    from backend.app.config import settings
    from backend.app.utils.library_paths import resolve_media_path, stored_path

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    def forbidden(*args, **kwargs):
        raise AssertionError("NAS ACLs must not be replaced by chmod")
    monkeypatch.setattr(Path, "chmod", forbidden)
    saved = await save_bytes(b"image content", declared_mime_type="image/png")
    assert saved is not None
    persisted = stored_path(saved.path)
    assert not Path(persisted).is_absolute()
    assert resolve_media_path(persisted).read_bytes() == b"image content"


def test_archive_names_never_repeat():
    from types import SimpleNamespace

    from backend.app.utils.storage import _unique_archive_names

    names = ["a.jpg", "a.jpg", "a_1.jpg", "README", "README", "metadata.json"]
    rows = [SimpleNamespace(filename=name) for name in names]
    result = [name for _, name in _unique_archive_names(rows, ("metadata.json",))]
    assert result == [
        "a.jpg", "a_1.jpg", "a_1_1.jpg", "README", "README_1", "metadata_1.json"
    ]
