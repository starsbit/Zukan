from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image

from backend.app.models.media import MediaType
from backend.app.utils.thumbnails import (
    extract_dominant_color,
    generate_media_assets,
    generate_poster_and_thumbnail,
    generate_preview_and_color,
    generate_thumbnail,
    get_media_dimensions,
)


def test_generate_thumbnail_and_dimensions(tmp_path):
    fid = uuid.uuid4()
    source = tmp_path / f"{fid}.jpg"
    Image.new("RGB", (32, 16), color="red").save(source)

    from backend.app import config as config_module
    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        thumb = generate_thumbnail(str(source))
        dims = get_media_dimensions(str(source))
    finally:
        config_module.settings.storage_dir = old

    assert thumb is not None
    assert thumb.exists()
    assert dims == (32, 16)


def test_generate_poster_and_thumbnail_for_image_and_gif(tmp_path):
    fid = uuid.uuid4()
    source = tmp_path / f"{fid}.jpg"
    Image.new("RGB", (16, 16), color="red").save(source)

    from backend.app import config as config_module
    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        poster, thumb = generate_poster_and_thumbnail(str(source), MediaType.IMAGE)
    finally:
        config_module.settings.storage_dir = old

    assert poster is None
    assert thumb is not None

    gid = uuid.uuid4()
    gif = tmp_path / f"{gid}.gif"
    Image.new("RGB", (16, 16), color="blue").save(gif, save_all=True, append_images=[Image.new("RGB", (16, 16), color="green")])
    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path
    try:
        poster2, thumb2 = generate_poster_and_thumbnail(str(gif), MediaType.GIF)
    finally:
        config_module.settings.storage_dir = old

    assert poster2 is not None
    assert thumb2 is not None


def test_generate_poster_and_thumbnail_video_mocked_ffmpeg(tmp_path):
    fid = uuid.uuid4()
    vid = tmp_path / f"{fid}.mp4"
    vid.write_text("x")

    from backend.app import config as config_module
    old = config_module.settings.storage_dir
    config_module.settings.storage_dir = tmp_path

    def fake_run(cmd, capture_output, text, timeout):
        Image.new("RGB", (16, 16), color="white").save(Path(cmd[-1]), "PNG")
        return SimpleNamespace(returncode=0)

    try:
        with patch("backend.app.utils.thumbnails.ffmpeg_available", return_value=True), patch(
            "backend.app.utils.thumbnails.probe_media", return_value={"format": {"duration": "2.0"}}
        ), patch("backend.app.utils.thumbnails.subprocess.run", side_effect=fake_run):
            poster, thumb = generate_poster_and_thumbnail(str(vid), MediaType.VIDEO)
    finally:
        config_module.settings.storage_dir = old

    assert poster is not None
    assert thumb is not None


@pytest.mark.parametrize("media_type", [MediaType.IMAGE, MediaType.GIF, MediaType.VIDEO])
def test_new_nas_previews_can_be_reopened_from_stored_paths(tmp_path, monkeypatch, media_type):
    from backend.app.config import settings
    from backend.app.utils.library_paths import resolve_media_path, stored_path

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(settings, "generated_files_dir", ".zukan")
    source = tmp_path / f"{uuid.uuid4().hex}.gif"
    Image.new("RGB", (16, 16), "red").save(source)
    def forbidden_chmod(*args, **kwargs):
        raise AssertionError("Share ACLs must be respected")

    def fake_ffmpeg(cmd, **kwargs):
        Image.new("RGB", (16, 16), "blue").save(Path(cmd[-1]), "PNG")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(Path, "chmod", forbidden_chmod)
    monkeypatch.setattr("backend.app.utils.thumbnails.ffmpeg_available", lambda: True)
    monkeypatch.setattr("backend.app.utils.thumbnails.probe_media", lambda path: {})
    monkeypatch.setattr("backend.app.utils.thumbnails.subprocess.run", fake_ffmpeg)

    poster, thumb = generate_poster_and_thumbnail(str(source), media_type)
    assert thumb is not None
    if media_type != MediaType.IMAGE:
        assert poster is not None
    for path in (poster, thumb):
        if path is not None:
            persisted = stored_path(path)
            with Image.open(resolve_media_path(persisted)) as reopened:
                reopened.load()


def test_extract_dominant_color_and_generate_preview_no_upscale(tmp_path, monkeypatch):
    from backend.app.config import settings
    from backend.app.utils.library_paths import resolve_media_path

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)

    solid = Image.new("RGB", (64, 64), (18, 52, 86))
    color = extract_dominant_color(solid)
    assert color.startswith("#") and len(color) == 7 and color == color.lower()
    assert color == "#123456"

    small_id = uuid.uuid4()
    small_src = tmp_path / f"{small_id}.png"
    Image.new("RGBA", (320, 180), (200, 10, 20, 128)).save(small_src)
    key, width, height, dom = generate_preview_and_color(small_src, small_id, max_edge=960)
    assert key is not None
    assert (width, height) == (320, 180)
    assert dom == "#c80a14"
    with Image.open(resolve_media_path(key)) as reopened:
        assert reopened.format == "WEBP"
        assert reopened.mode == "RGBA"
        assert reopened.size == (320, 180)

    large_id = uuid.uuid4()
    large_src = tmp_path / f"{large_id}.jpg"
    Image.new("RGB", (1920, 960), (10, 200, 30)).save(large_src)
    key2, width2, height2, dom2 = generate_preview_and_color(large_src, large_id, max_edge=960)
    assert key2 is not None
    assert (width2, height2) == (960, 480)
    assert dom2.startswith("#") and len(dom2) == 7


def test_generate_media_assets_for_image_and_gif(tmp_path, monkeypatch):
    from backend.app.config import settings

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(settings, "generated_files_dir", ".zukan")

    gid = uuid.uuid4()
    gif = tmp_path / f"{gid.hex}.gif"
    Image.new("RGB", (40, 20), color="blue").save(
        gif, save_all=True, append_images=[Image.new("RGB", (40, 20), color="green")]
    )
    assets = generate_media_assets(str(gif), MediaType.GIF, gid)
    assert assets.poster_path is not None and assets.poster_path.endswith(".webp")
    assert assets.thumbnail_path is not None and assets.thumbnail_path.endswith(".webp")
    assert assets.preview_path is not None and assets.preview_path.endswith(".webp")
    assert (assets.preview_width, assets.preview_height) == (40, 20)
    assert assets.dominant_color is not None and assets.dominant_color.startswith("#")


def test_image_assets_share_one_decode(tmp_path, monkeypatch):
    from backend.app.config import settings
    from backend.app.utils import thumbnails

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(settings, "generated_files_dir", ".zukan")
    mid = uuid.uuid4()
    source = tmp_path / f"{mid.hex}.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6  # rotated by 90 degrees
    Image.new("RGB", (200, 100), "red").save(source, exif=exif)
    opened = []
    real_open = thumbnails.PILImage.open
    monkeypatch.setattr(
        thumbnails.PILImage, "open", lambda p, *a, **k: opened.append(p) or real_open(p, *a, **k)
    )
    assets = generate_media_assets(str(source), MediaType.IMAGE, mid)
    assert opened == [source]
    assert assets.thumbnail_path and assets.preview_path
    assert (assets.preview_width, assets.preview_height) == (100, 200)


def test_undecodable_image_yields_no_assets(tmp_path, monkeypatch):
    from backend.app.config import settings

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    broken = tmp_path / f"{uuid.uuid4().hex}.png"
    broken.write_bytes(b"not an image")
    assets = generate_media_assets(str(broken), MediaType.IMAGE)
    assert assets.thumbnail_path is None and assets.preview_path is None


def test_thumbnail_follows_the_exif_orientation(tmp_path, monkeypatch):
    from backend.app.config import settings
    from backend.app.utils.library_paths import resolve_media_path

    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(settings, "generated_files_dir", ".zukan")
    mid = uuid.uuid4()
    source = tmp_path / f"{mid.hex}.jpg"
    picture = Image.new("RGB", (400, 200), "red")
    picture.paste("blue", (200, 0, 400, 200))  # right half: the bottom once turned
    exif = Image.Exif()
    exif[0x0112] = 6
    picture.save(source, exif=exif, quality=95)
    assets = generate_media_assets(str(source), MediaType.IMAGE, mid)
    with Image.open(resolve_media_path(assets.thumbnail_path)) as thumb:
        size = thumb.width
        top = thumb.convert("RGB").getpixel((size // 2, 10))
        bottom = thumb.convert("RGB").getpixel((size // 2, size - 10))
    assert top[0] > 200 and top[2] < 60
    assert bottom[2] > 200 and bottom[0] < 60
