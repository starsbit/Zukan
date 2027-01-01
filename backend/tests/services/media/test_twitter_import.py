from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import respx

from backend.app.config import settings
from backend.app.errors.error import AppError
from backend.app.models.media import Media, MediaType
from backend.app.schemas import ExternalRefCreate
from backend.app.services.media import upload, url_fetch
from backend.app.services.media.vxtwitter import twitter_status_path
from backend.app.utils import media_detection

POST = "https://x.com/IofiWangy/status/2132778723481203181"
API = "https://vx.example/IofiWangy/status/2132778723481203181"
COBALT = "https://cobalt.example/"


@pytest.fixture
def workflow(monkeypatch, tmp_path, fake_db, stub_query):
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)
    monkeypatch.setattr(settings, "cobalt_api_url", COBALT)
    monkeypatch.setattr(settings, "vxtwitter_api_url", "https://vx.example/")
    monkeypatch.setattr(url_fetch, "_check_ssrf", lambda url: None)
    monkeypatch.setattr(media_detection, "_detect_magika_mime_type", lambda data: None)
    monkeypatch.setattr(upload, "extract_media_metadata", lambda *args: SimpleNamespace(
        width=512, height=288, duration_seconds=None, frame_count=None,
    ))
    monkeypatch.setattr(upload, "generate_media_assets", lambda *args: SimpleNamespace(
        thumbnail_path=None, poster_path=None, preview_path=None,
        preview_width=None, preview_height=None, dominant_color=None,
    ))
    stub_query.get_media_by_sha256.return_value = None
    workflow = upload.MediaUploadWorkflow(
        db=fake_db, query=stub_query, tags_repo=AsyncMock(), post_processor=AsyncMock()
    )
    monkeypatch.setattr(workflow, "_enqueue_background_jobs", AsyncMock())
    monkeypatch.setattr(workflow, "_replace_external_refs", AsyncMock())
    return workflow


async def import_post(workflow, user):
    return await workflow.run_from_url(
        user=user, url=POST, tags=None, album_id=None,
        external_refs=[ExternalRefCreate(provider="twitter", url=POST)],
    )


@pytest.mark.asyncio
async def test_sensitive_gif_import(workflow, user, fake_db):
    video = "https://video.twimg.com/tweet_video/HZkmpmzbgAAHlUe.mp4"
    with respx.mock() as http:
        http.post(COBALT).respond(json={"status": "error", "error": {"code": "error.api.fetch.empty"}})
        http.get(API).respond(json={
            "possibly_sensitive": True,
            "media_extended": [{"type": "gif", "url": video}],
            "mediaURLs": [video],
        })
        http.get(video).respond(content=b"video", headers={"Content-Type": "application/octet-stream"})
        result = await import_post(workflow, user)
        # Cloudflare in front of vxtwitter blocks browser-looking user agents
        vx_request, = [call.request for call in http.calls if str(call.request.url) == API]
        assert "Mozilla" not in vx_request.headers["User-Agent"]

    assert result.accepted == 1
    media, = [item for item in fake_db.added if isinstance(item, Media)]
    assert media.media_type == MediaType.VIDEO
    assert media.mime_type == "video/mp4"
    assert media.original_filename == "HZkmpmzbgAAHlUe.mp4"
    assert str(workflow._replace_external_refs.await_args.args[1][0].url) == POST


@pytest.mark.asyncio
async def test_multi_photo_import(workflow, user):
    first = "https://pbs.twimg.com/media/a.jpg"
    second = "https://pbs.twimg.com/media/b?format=jpg&name=small"
    with respx.mock() as http:
        http.post(COBALT).respond(json={"status": "picker", "picker": []})
        http.get(API).respond(json={"media_extended": [
            {"type": "image", "url": first}, {"type": "image", "url": second},
        ]})
        http.get(first + "?name=orig").respond(content=b"a", headers={"Content-Type": "image/jpeg"})
        http.get(second.replace("small", "orig")).respond(content=b"b", headers={"Content-Type": "image/jpeg"})
        result = await import_post(workflow, user)

    assert result.accepted == 2
    assert [item.original_filename for item in result.results] == ["a.jpg", "b.jpg"]


@pytest.mark.asyncio
async def test_vxtwitter_failure(workflow, user):
    with respx.mock() as http:
        http.post(COBALT).respond(json={"status": "error"})
        http.get(API).respond(404)
        with pytest.raises(AppError) as error:
            await import_post(workflow, user)
    assert error.value.detail["code"] == "vxtwitter_resolve_failed"
    assert "404" in error.value.detail["message"]


@pytest.mark.asyncio
async def test_cobalt_tunnel_takes_priority(workflow, user):
    tunnel = COBALT + "tunnel?id=1"
    with respx.mock() as http:
        http.post(COBALT).respond(json={"status": "tunnel", "url": tunnel})
        http.get(tunnel).respond(content=b"video", headers={"Content-Type": "video/mp4"})
        result = await import_post(workflow, user)
    assert result.results[0].original_filename == "tunnel.mp4"


def test_status_path():
    assert twitter_status_path("https://mobile.twitter.com/a/status/123/photo/1?s=20") == "/a/status/123"
    assert twitter_status_path("https://x.com.example/a/status/123") is None
    assert twitter_status_path("https://x.com/a") is None
