from __future__ import annotations

import io
import uuid
import zipfile
from datetime import datetime, timezone
from urllib.parse import unquote

import pytest
import pytest_asyncio

from backend.app.config import settings
from backend.app.models.media import Media, MediaType, ProcessingStatus, TaggingStatus
from backend.app.services import library_storage

from .test_authentication import bearer, setup

pytestmark = pytest.mark.asyncio
API = "/api/v1"


@pytest_asyncio.fixture
async def library(owner_client, tmp_path, monkeypatch):
    client, maker = owner_client
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)
    monkeypatch.setattr(settings, "library_root_identity", None)
    monkeypatch.setattr(library_storage, "AsyncSessionLocal", maker)
    await library_storage.initialize_library()
    headers = bearer(await setup(client))
    media_id = await _add_media(maker, tmp_path, "a.webp")
    return client, headers, media_id


async def _add_media(maker, folder, name) -> str:
    media_id, now = uuid.uuid4(), datetime(2024, 2, 29, 12, tzinfo=timezone.utc)
    path = folder / name
    path.write_bytes(b"x")
    async with maker() as db:
        db.add(
            Media(
                id=media_id, filename=name, original_filename=name, filepath=str(path), file_size=1,
                sha256=media_id.hex, mime_type="image/webp", media_type=MediaType.IMAGE, width=10, height=10,
                tagging_status=TaggingStatus.DONE, thumbnail_status=ProcessingStatus.DONE,
                poster_status=ProcessingStatus.NOT_APPLICABLE, captured_at=now, uploaded_at=now,
            )
        )
        await db.commit()
    return str(media_id)


@pytest.mark.parametrize(
    ("query", "status", "total"),
    [
        ("captured_year=2024&captured_month=2&captured_day=29", 200, 1),
        ("captured_month=2&captured_day=29", 200, 1),
        ("captured_year=2023&captured_month=2&captured_day=29", 422, None),
        ("uploaded_year=2023&uploaded_month=2&uploaded_day=29", 422, None),
        ("captured_year=99999", 422, None),
        ("captured_year=0", 422, None),
        ("captured_before_year=9999", 200, 1),
        ("captured_after=2024-01-01T00:00:00&captured_before=2025-01-01T00:00:00Z", 200, 1),
        ("media_type=image&media_type=gif", 200, 1),
        ("media_type=video", 200, 0),
        ("media_type=foo", 422, None),
        ("status=done", 200, 1),
        ("status=bogus", 200, 0),
        ("status=done,bogus", 200, 1),
    ],
)
async def test_search_parameters(library, query, status, total):
    client, headers, _ = library
    response = await client.get(f"{API}/media/search?{query}&include_total=true", headers=headers)
    assert response.status_code == status, response.text
    if total is not None:
        assert len(response.json()["items"]) == total


@pytest.mark.parametrize(
    "search",
    [
        {"captured_month": 2, "captured_day": 30},
        {"captured_year": 2023, "captured_month": 2, "captured_day": 29},
        {"captured_after": "2026-02-01T00:00:00Z", "captured_before": "2026-01-01T00:00:00Z"},
    ],
)
async def test_impossible_smart_album_is_refused(library, search):
    client, headers, _ = library
    refused = await client.post(f"{API}/albums", headers=headers, json={"name": "s", "smart_query": search})
    assert refused.status_code == 422
    good = await client.post(
        f"{API}/albums", headers=headers, json={"name": "s", "smart_query": {"captured_year": 2024}}
    )
    assert good.status_code == 201
    album = good.json()
    assert album["media_count"] == 1
    refused = await client.patch(f"{API}/albums/{album['id']}", headers=headers, json={"smart_query": search})
    assert refused.status_code == 422
    listed = await client.get(f"{API}/albums", headers=headers)
    assert listed.status_code == 200
    assert [item["smart_query"] for item in listed.json()["items"]] == [{"captured_year": 2024}]


@pytest.mark.parametrize("name", ["Plain album", "初音ミク", "Été", 'a"b/c', "two\nlines"])
async def test_album_download_works_for_any_name(library, name):
    client, headers, media_id = library
    album = (await client.post(f"{API}/albums", headers=headers, json={"name": name})).json()
    await client.put(f"{API}/albums/{album['id']}/media", headers=headers, json={"media_ids": [media_id]})
    response = await client.get(f"{API}/albums/{album['id']}/download", headers=headers)
    assert response.status_code == 200
    assert "a.webp" in " ".join(zipfile.ZipFile(io.BytesIO(response.content)).namelist())
    expected = name.replace('"', "").replace("/", "-") + ".zip"
    disposition = response.headers["content-disposition"]
    if expected.isascii() and expected.isprintable():
        assert disposition == f'attachment; filename="{expected}"'
    else:
        assert unquote(disposition.removeprefix("attachment; filename*=UTF-8''")) == expected


@pytest.mark.parametrize("how", ["edit", "bulk", "library", "merge", "purge", "edit_trashed"])
async def test_trashed_media_never_lose_their_tags(library, owner_client, tmp_path, how):
    """The migrated schema deletes a tag, and its links, when its stored count reaches zero."""
    client, headers, kept = library
    other = await _add_media(owner_client[1], tmp_path, "b.webp")
    third = await _add_media(owner_client[1], tmp_path, "c.webp")

    async def call(method, url, **kwargs):
        response = await client.request(method, API + url, headers=headers, **kwargs)
        assert response.status_code < 300, (url, response.status_code, response.text)
        return response.json() if response.content else None

    async def tags(media_id):
        return sorted((await call("GET", f"/media/{media_id}"))["tags"])

    async def tag_id(name):
        return next(t["id"] for t in (await call("GET", "/tags"))["items"] if t["name"] == name)

    await call("PATCH", "/media/annotations", json={"media_ids": [kept, other, third], "add_tags": ["rare", "common"]})
    await call("DELETE", f"/media/{kept}")
    # Recounts "rare" while one of its media is in the trash.
    await call("PATCH", f"/media/{third}", json={"tags": ["common"]})

    removed_everywhere = False
    if how == "edit":
        await call("PATCH", f"/media/{other}", json={"tags": ["common"]})
    elif how == "bulk":
        await call("PATCH", "/media/annotations", json={"media_ids": [other], "remove_tags": ["rare"]})
    elif how == "purge":
        await call("DELETE", f"/media/{other}")
        await call("POST", "/media/actions/purge", json={"media_ids": [other]})
    elif how == "edit_trashed":
        await call("DELETE", f"/media/{other}")
        await call("PATCH", f"/media/{other}", json={"tags": ["common"]})
    else:
        # These two are meant for every media, the trash included.
        removed_everywhere = True
        if how == "library":
            result = await call("POST", f"/tags/{await tag_id('rare')}/actions/remove-from-media")
        else:
            result = await call(
                "POST", f"/tags/{await tag_id('rare')}/actions/merge", json={"target_tag_id": await tag_id("common")}
            )
        assert result["deleted_tag"] is True

    await call("POST", f"/media/{kept}/restore")
    assert await tags(kept) == (["common"] if removed_everywhere else ["common", "rare"])
    assert await tags(third) == ["common"]
    # The tag works as usual afterwards, and is gone once nothing uses it.
    await call("PATCH", f"/media/{kept}", json={"tags": ["common"]})
    assert [t["name"] for t in (await call("GET", "/tags"))["items"]] == ["common"]
