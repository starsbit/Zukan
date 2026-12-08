from __future__ import annotations
import errno
import json
from datetime import datetime, timezone
from types import SimpleNamespace
import uuid
from fastapi import HTTPException
import pytest
from starlette.requests import Request as StarletteRequest
from backend.app.config import settings
from backend.app.models.media import MediaType, ProcessingStatus, TaggingStatus
from backend.app.models.relations import MediaEntityType
from backend.app.schemas import ImportBatchRecommendationSuggestionRead
from backend.app.services.library_classification import MediaLibraryEnrichmentService
from backend.app.services.media.lifecycle import MediaLifecycleService
from backend.app.services.media.metadata import MediaMetadataService
from backend.app.services.media.processing import MediaProcessingService
from backend.app.services.media.query import MediaQueryService
from backend.app.services.media.upload import MediaUploadService
from backend.app.utils.idempotency import IdempotencyStore

def _media_read_payload(media_id: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    return {
        "id": media_id,
        "uploader_id": str(uuid.uuid4()),
        "uploader_username": "uploader",
        "owner_id": str(uuid.uuid4()),
        "owner_username": "owner",
        "visibility": "private",
        "filename": "a.webp",
        "original_filename": "a.webp",
        "media_type": "image",
        "metadata": {
            "file_size": 123,
            "width": 10,
            "height": 10,
            "duration_seconds": None,
            "frame_count": 1,
            "mime_type": "image/webp",
            "captured_at": now,
        },
        "version": 1,
        "uploaded_at": now,
        "deleted_at": None,
        "tags": ["safe"],
        "ocr_text_override": None,
        "is_nsfw": False,
        "is_sensitive": False,
        "is_nsfw_override": None,
        "is_sensitive_override": None,
        "tagging_status": "done",
        "tagging_error": None,
        "thumbnail_status": "done",
        "poster_status": "not_applicable",
        "ocr_text": None,
        "is_favorited": False,
    }

def _preview_media(media_id: uuid.UUID, **overrides):
    media = SimpleNamespace(id=media_id, deleted_at=None, tagging_status=TaggingStatus.DONE, thumbnail_status=ProcessingStatus.DONE, poster_status=ProcessingStatus.NOT_APPLICABLE, media_type=MediaType.IMAGE, thumbnail_path='/tmp/thumb.webp', poster_path=None, original_filename='shared & preview.webp', filename='shared.webp', version=7, width=1280, height=720, duration_seconds=None, media_tags=[SimpleNamespace(tag=SimpleNamespace(name='safe')), SimpleNamespace(tag=SimpleNamespace(name='landscape'))], entities=[])
    for key, value in overrides.items():
        setattr(media, key, value)
    return media

def test_upload_media_contract(api_client, monkeypatch):
    captured = {}

    async def _fake_upload(
        self,
        user,
        files,
        album_id,
        tags,
        captured_at_override,
        captured_at_values=None,
        external_refs_values=None,
        visibility="private",
    ):
        captured["captured_at_values"] = captured_at_values
        captured["external_refs_values"] = external_refs_values
        batch_id = str(uuid.uuid4())
        item_id = str(uuid.uuid4())
        media_id = str(uuid.uuid4())
        return {
            "batch_id": batch_id,
            "batch_url": f"/api/v1/me/import-batches/{batch_id}",
            "batch_items_url": f"/api/v1/me/import-batches/{batch_id}/items",
            "poll_after_seconds": 2,
            "webhooks_supported": False,
            "accepted": 1,
            "duplicates": 0,
            "errors": 0,
            "results": [
                {
                    "id": media_id,
                    "batch_item_id": item_id,
                    "original_filename": "a.webp",
                    "status": "accepted",
                    "message": None,
                }
            ],
        }

    monkeypatch.setattr(MediaUploadService, "upload_files", _fake_upload)

    response = api_client.post(
        "/api/v1/media",
        files=[
            ("files", ("a.webp", b"abc", "image/webp")),
            ("captured_at_values", (None, "2024-02-03T04:05:06Z")),
            ("external_refs_values", (None, json.dumps([{"provider": "twitter", "url": "https://x.com/example/status/1"}]))),
        ],
    )

    assert response.status_code == 202
    assert response.json()["accepted"] == 1
    assert captured["captured_at_values"] == [datetime(2024, 2, 3, 4, 5, 6, tzinfo=timezone.utc)]
    assert len(captured["external_refs_values"]) == 1
    assert captured["external_refs_values"][0][0].provider == "twitter"
    assert captured["external_refs_values"][0][0].url == "https://x.com/example/status/1"
    assert captured["external_refs_values"][0][0].external_id is None

def test_upload_media_uses_configured_multipart_max_files(api_client, monkeypatch):
    captured = {}

    async def _fake_upload(
        self,
        user,
        files,
        album_id,
        tags,
        captured_at_override,
        captured_at_values=None,
        external_refs_values=None,
        visibility="private",
    ):
        return {
            "batch_id": str(uuid.uuid4()),
            "batch_url": "/api/v1/me/import-batches/test",
            "batch_items_url": "/api/v1/me/import-batches/test/items",
            "poll_after_seconds": 2,
            "webhooks_supported": False,
            "accepted": 1,
            "duplicates": 0,
            "errors": 0,
            "results": [],
        }

    original_form = StarletteRequest.form

    def _capture_form_limit(self, *, max_files=1000, max_fields=1000, max_part_size=1024 * 1024):
        captured["max_files"] = max_files
        return original_form(self, max_files=max_files, max_fields=max_fields, max_part_size=max_part_size)

    monkeypatch.setattr(MediaUploadService, "upload_files", _fake_upload)
    monkeypatch.setattr(StarletteRequest, "form", _capture_form_limit)
    monkeypatch.setattr(settings, "upload_multipart_max_files", 5001)

    response = api_client.post(
        "/api/v1/media",
        files=[
            ("files", ("a.webp", b"abc", "image/webp")),
        ],
    )

    assert response.status_code == 202
    assert captured["max_files"] == 5001

def test_upload_media_rejects_invalid_external_refs_json(api_client):
    response = api_client.post(
        "/api/v1/media",
        files=[
            ("files", ("a.webp", b"abc", "image/webp")),
            ("external_refs_values", (None, "{not-json")),
        ],
    )

    assert response.status_code == 422
    payload = response.json()
    assert payload["code"] == "validation_error"
    assert payload["request_id"] == response.headers["x-request-id"]

def test_upload_media_rejects_external_ref_count_mismatch(api_client):
    response = api_client.post(
        "/api/v1/media",
        files=[
            ("files", ("a.webp", b"abc", "image/webp")),
            ("files", ("b.webp", b"def", "image/webp")),
            ("external_refs_values", (None, json.dumps([{"provider": "twitter", "url": "https://x.com/example/status/1"}]))),
        ],
    )

    assert response.status_code == 422
    payload = response.json()
    assert payload["code"] == "validation_error"
    assert payload["request_id"] == response.headers["x-request-id"]

def test_ingest_url_contract_accepts_captured_at(api_client, monkeypatch):
    captured = {}

    async def _fake_ingest(
        self,
        user,
        url,
        album_id=None,
        tags=None,
        captured_at_override=None,
        external_refs=None,
        visibility="private",
    ):
        captured["url"] = url
        captured["captured_at_override"] = captured_at_override
        captured["external_refs"] = external_refs
        return {
            "batch_id": str(uuid.uuid4()),
            "batch_url": "/api/v1/me/import-batches/test",
            "batch_items_url": "/api/v1/me/import-batches/test/items",
            "poll_after_seconds": 2,
            "webhooks_supported": False,
            "accepted": 1,
            "duplicates": 0,
            "errors": 0,
            "results": [],
        }

    monkeypatch.setattr(MediaUploadService, "ingest_url", _fake_ingest)

    response = api_client.post(
        "/api/v1/media/ingest-url",
        json={
            "url": "https://pbs.twimg.com/media/test.jpg?format=jpg&name=orig",
            "captured_at": "2024-02-03T04:05:06Z",
            "external_refs": [{"provider": "twitter", "url": "https://x.com/example/status/1"}],
            "visibility": "private",
        },
    )

    assert response.status_code == 202
    assert captured["url"] == "https://pbs.twimg.com/media/test.jpg?format=jpg&name=orig"
    assert captured["captured_at_override"] == datetime(2024, 2, 3, 4, 5, 6, tzinfo=timezone.utc)
    assert len(captured["external_refs"]) == 1
    assert captured["external_refs"][0].provider == "twitter"
    assert captured["external_refs"][0].url == "https://x.com/example/status/1"

def test_list_media_contract(api_client, monkeypatch):
    captured = {}

    async def _fake_list(self, **kwargs):
        captured.update(kwargs)
        return {'total': 0, 'next_cursor': None, 'has_more': False, 'page_size': 5, 'items': []}
    monkeypatch.setattr(MediaQueryService, 'list_media', _fake_list)
    response = api_client.get('/api/v1/media', params={'page_size': 5})
    assert response.status_code == 200
    assert response.json()['page_size'] == 5

def test_search_media_contract(api_client, monkeypatch):
    captured = {}

    async def _fake_list(self, **kwargs):
        captured.update(kwargs)
        return {'total': 0, 'next_cursor': None, 'has_more': False, 'page_size': 6, 'items': []}
    monkeypatch.setattr(MediaQueryService, 'list_media', _fake_list)
    response = api_client.get('/api/v1/media/search', params=[('page_size', '6'), ('ocr_text', 'fate'), ('character_name', 'Rin'), ('character_name', 'Saber'), ('series_name', 'Fate'), ('series_name', 'Tsukihime'), ('character_mode', 'or'), ('series_mode', 'and'), ('owner_username', 'owner_user'), ('uploader_username', 'Uploader_User')])
    assert response.status_code == 200
    assert response.json()['page_size'] == 6
    assert captured['character_names'] == ['Rin', 'Saber']
    assert captured['series_names'] == ['Fate', 'Tsukihime']
    assert captured['character_mode'] == 'or'
    assert captured['series_mode'] == 'and'

def test_media_timeline_contract(api_client, monkeypatch):
    captured = {}

    async def _fake_timeline(self, user, **kwargs):
        captured.update(kwargs)
        return {"buckets": []}
    monkeypatch.setattr(MediaQueryService, 'get_timeline', _fake_timeline)
    response = api_client.get('/api/v1/media/timeline', params=[('tag', 'safe'), ('status', 'reviewed'), ('favorited', 'false'), ('character_name', 'Rin'), ('character_name', 'Saber'), ('series_name', 'Fate'), ('character_mode', 'or'), ('series_mode', 'and'), ('owner_username', 'owner_user'), ('uploader_username', 'Uploader_User')])
    assert response.status_code == 200
    assert response.json() == {'buckets': []}
    assert captured['tags'] == ['safe']
    assert captured['status_filter'] == 'reviewed'
    assert captured['favorited'] is False
    assert captured['character_names'] == ['Rin', 'Saber']
    assert captured['series_names'] == ['Fate']
    assert captured['character_mode'] == 'or'
    assert captured['series_mode'] == 'and'

def test_character_suggestions_contract(api_client, monkeypatch):

    async def _fake_suggestions(self, user, q, limit):
        return [{'name': 'Saber', 'media_count': 2}]
    monkeypatch.setattr(MediaQueryService, 'list_character_suggestions', _fake_suggestions)
    response = api_client.get('/api/v1/media/character-suggestions', params={'q': 'Sa', 'limit': 10})
    assert response.status_code == 200
    assert response.json()[0]['name'] == 'Saber'

def test_series_suggestions_contract(api_client, monkeypatch):

    async def _fake_suggestions(self, user, q, limit):
        assert q == 'S'
        assert limit == 6
        return [{'name': 'Fate/stay night', 'media_count': 2}]
    monkeypatch.setattr(MediaQueryService, 'list_series_suggestions', _fake_suggestions)
    response = api_client.get('/api/v1/media/series-suggestions', params={'q': 'S', 'limit': 6})
    assert response.status_code == 200
    assert response.json()[0]['name'] == 'Fate/stay night'

def test_library_classification_suggestions_contract(api_client, monkeypatch):
    media_id = uuid.uuid4()

    async def _fake_enrich(
        self,
        requested_media_id,
        *,
        apply=True,
        target_media=None,
        backfill_missing=True,
    ):
        assert requested_media_id == media_id
        assert apply is False
        assert backfill_missing is False
        return SimpleNamespace(suggestions={MediaEntityType.character: [ImportBatchRecommendationSuggestionRead(name='Saber', confidence=0.92, source='prototype', model_version='clip_onnx_v1', visual_similarity=0.88, explanation='Matched trusted examples.')], MediaEntityType.series: [ImportBatchRecommendationSuggestionRead(name='Fate/stay night', confidence=0.8)]}, metadata={})
    monkeypatch.setattr(MediaLibraryEnrichmentService, 'enrich_media', _fake_enrich)
    response = api_client.get(f'/api/v1/media/{media_id}/library-classification-suggestions')
    assert response.status_code == 200
    payload = response.json()
    assert payload['suggested_characters'][0]['name'] == 'Saber'
    assert payload['suggested_characters'][0]['source'] == 'prototype'
    assert payload['suggested_series'][0]['name'] == 'Fate/stay night'

def test_library_classification_feedback_bulk_contract(api_client, monkeypatch):
    captured = {}

    async def _fake_record_bulk(self, payloads):
        captured['count'] = len(payloads)
        captured['action'] = payloads[0].action
        return {'processed': len(payloads), 'skipped': 0}
    monkeypatch.setattr(MediaLibraryEnrichmentService, 'record_feedback_bulk', _fake_record_bulk)
    response = api_client.post('/api/v1/media/library-classification-feedback/bulk', json={'items': [{'media_id': str(uuid.uuid4()), 'entity_type': 'character', 'suggested_name': 'Saber', 'action': 'accepted', 'source': 'prototype'}]})
    assert response.status_code == 200
    assert response.json() == {'processed': 1, 'skipped': 0}
    assert captured == {'count': 1, 'action': 'accepted'}

def test_batch_update_contract(api_client, monkeypatch):
    async def _fake_bulk_delete(self, media_ids, user):
        return {"processed": 1, "skipped": 0}

    monkeypatch.setattr(MediaLifecycleService, "bulk_delete_media", _fake_bulk_delete)

    response = api_client.patch("/api/v1/media", json={"media_ids": [str(uuid.uuid4())], "deleted": True})

    assert response.status_code == 200
    assert response.json()["processed"] == 1

def test_batch_update_metadata_review_dismissed_contract(api_client, monkeypatch):
    async def _fake_bulk_dismissed(self, media_ids, user, metadata_review_dismissed):
        assert metadata_review_dismissed is True
        return {"processed": 2, "skipped": 1}

    monkeypatch.setattr(MediaMetadataService, "bulk_update_metadata_review_dismissed", _fake_bulk_dismissed)

    response = api_client.patch(
        "/api/v1/media",
        json={"media_ids": [str(uuid.uuid4())], "metadata_review_dismissed": True},
    )

    assert response.status_code == 200
    assert response.json() == {"processed": 2, "skipped": 1}

def test_batch_update_entities_contract(api_client, monkeypatch):
    async def _fake_bulk_entities(self, body, user):
        assert body.character_names == ["Saber"]
        assert body.series_names == ["Fate/stay night"]
        return {"processed": 2, "skipped": 0}

    monkeypatch.setattr(MediaMetadataService, "bulk_update_entities", _fake_bulk_entities)

    response = api_client.patch(
        "/api/v1/media/entities",
        json={
            "media_ids": [str(uuid.uuid4())],
            "character_names": ["Saber"],
            "series_names": ["Fate/stay night"],
        },
    )

    assert response.status_code == 200
    assert response.json() == {"processed": 2, "skipped": 0}

def test_batch_update_annotations_contract(api_client, monkeypatch):
    async def _fake_bulk_annotations(self, body, user):
        assert body.add_tags == ["safe"]
        assert body.remove_tags == ["old_tag"]
        assert body.add_character_names == ["Saber"]
        assert body.remove_character_names == ["Rin"]
        assert body.add_series_names == ["Fate/stay night"]
        assert body.remove_series_names == ["Tsukihime"]
        return {"processed": 2, "skipped": 0}

    monkeypatch.setattr(MediaMetadataService, "bulk_update_annotations", _fake_bulk_annotations)

    response = api_client.patch(
        "/api/v1/media/annotations",
        json={
            "media_ids": [str(uuid.uuid4())],
            "add_tags": ["safe"],
            "remove_tags": ["old_tag"],
            "add_character_names": ["Saber"],
            "remove_character_names": ["Rin"],
            "add_series_names": ["Fate/stay night"],
            "remove_series_names": ["Tsukihime"],
        },
    )

    assert response.status_code == 200
    assert response.json() == {"processed": 2, "skipped": 0}

def test_batch_update_annotations_rejects_empty_mutation(api_client):
    response = api_client.patch(
        "/api/v1/media/annotations",
        json={"media_ids": [str(uuid.uuid4())]},
    )

    assert response.status_code == 422

def test_batch_delete_command_contract(api_client, monkeypatch):
    async def _fake_delete(self, body, user):
        return {"processed": 2, "skipped": 1}

    monkeypatch.setattr(MediaLifecycleService, "batch_delete_media", _fake_delete)

    response = api_client.post("/api/v1/media/actions/delete", json={"media_ids": [str(uuid.uuid4())]})

    assert response.status_code == 200
    assert response.json()["skipped"] == 1

def test_batch_purge_contract(api_client, monkeypatch):
    async def _fake_purge(self, body, user):
        return {"processed": 3, "skipped": 1}

    monkeypatch.setattr(MediaLifecycleService, "batch_purge_media", _fake_purge)

    response = api_client.post("/api/v1/media/actions/purge", json={"media_ids": [str(uuid.uuid4())]})

    assert response.status_code == 200
    assert response.json()["processed"] == 3

def test_batch_update_replays_idempotent_response_without_reinvoking_service(api_client, monkeypatch):
    calls = {"count": 0}

    async def _fake_bulk_delete(self, media_ids, user):
        calls["count"] += 1
        return {"processed": len(media_ids), "skipped": 0}

    monkeypatch.setattr("backend.app.routers.media.idempotency_store", IdempotencyStore())
    monkeypatch.setattr(MediaLifecycleService, "bulk_delete_media", _fake_bulk_delete)

    payload = {"media_ids": [str(uuid.uuid4())], "deleted": True}
    headers = {"Idempotency-Key": "media-batch-update-replay"}

    first = api_client.patch("/api/v1/media", json=payload, headers=headers)
    second = api_client.patch("/api/v1/media", json=payload, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json() == second.json() == {"processed": 1, "skipped": 0}
    assert calls["count"] == 1

def test_batch_update_rejects_idempotency_key_reuse_with_different_payload(api_client, monkeypatch):
    async def _fake_bulk_delete(self, media_ids, user):
        return {"processed": len(media_ids), "skipped": 0}

    monkeypatch.setattr("backend.app.routers.media.idempotency_store", IdempotencyStore())
    monkeypatch.setattr(MediaLifecycleService, "bulk_delete_media", _fake_bulk_delete)

    headers = {"Idempotency-Key": "media-batch-update-conflict"}
    first = api_client.patch("/api/v1/media", json={"media_ids": [str(uuid.uuid4())], "deleted": True}, headers=headers)
    second = api_client.patch("/api/v1/media", json={"media_ids": [str(uuid.uuid4())], "deleted": False}, headers=headers)

    assert first.status_code == 200
    assert second.status_code == 409
    payload = second.json()
    assert payload["code"] == "idempotency_key_conflict"
    assert payload["request_id"] == second.headers["x-request-id"]

def test_upload_rejects_idempotency_key_reuse_when_external_refs_change(api_client, monkeypatch):
    calls = {"count": 0}

    async def _fake_upload(
        self,
        user,
        files,
        album_id,
        tags,
        captured_at_override,
        captured_at_values=None,
        external_refs_values=None,
        visibility="private",
    ):
        calls["count"] += 1
        batch_id = str(uuid.uuid4())
        return {
            "batch_id": batch_id,
            "batch_url": f"/api/v1/me/import-batches/{batch_id}",
            "batch_items_url": f"/api/v1/me/import-batches/{batch_id}/items",
            "poll_after_seconds": 2,
            "webhooks_supported": False,
            "accepted": 1,
            "duplicates": 0,
            "errors": 0,
            "results": [],
        }

    monkeypatch.setattr("backend.app.routers.media.idempotency_store", IdempotencyStore())
    monkeypatch.setattr(MediaUploadService, "upload_files", _fake_upload)

    headers = {"Idempotency-Key": "media-upload-conflict"}
    first = api_client.post(
        "/api/v1/media",
        files=[
            ("files", ("a.webp", b"abc", "image/webp")),
            ("external_refs_values", (None, json.dumps([{"provider": "twitter", "url": "https://x.com/example/status/1"}]))),
        ],
        headers=headers,
    )
    second = api_client.post(
        "/api/v1/media",
        files=[
            ("files", ("a.webp", b"abc", "image/webp")),
            ("external_refs_values", (None, json.dumps([{"provider": "pixiv", "url": "https://www.pixiv.net/en/artworks/1"}]))),
        ],
        headers=headers,
    )

    assert first.status_code == 202
    assert second.status_code == 409
    assert calls["count"] == 1
    payload = second.json()
    assert payload["code"] == "idempotency_key_conflict"
    assert payload["request_id"] == second.headers["x-request-id"]

def test_empty_trash_contract(api_client, monkeypatch):
    async def _fake_empty(self, user):
        return None

    monkeypatch.setattr(MediaLifecycleService, "empty_trash", _fake_empty)

    response = api_client.post("/api/v1/media/actions/empty-trash")

    assert response.status_code == 204

def test_download_media_contract(api_client, monkeypatch):
    async def _fake_downloadables(self, user, media_ids):
        return [{"filepath": "/tmp/a", "filename": "a.webp", "original_filename": "a.webp"}]

    monkeypatch.setattr(MediaQueryService, "get_downloadable_media", _fake_downloadables)
    monkeypatch.setattr("backend.app.routers.media.iter_zip_media", lambda rows, **kw: iter([b"zip-", b"bytes"]))
    monkeypatch.setattr("backend.app.routers.media.build_download_metadata", _no_metadata)

    response = api_client.post("/api/v1/media/download", json={"media_ids": [str(uuid.uuid4())]})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert response.content == b"zip-bytes"


def test_download_media_accepts_more_than_bulk_limit(api_client, monkeypatch):
    seen = {}

    async def _fake_downloadables(self, user, media_ids):
        seen["count"] = len(media_ids)
        return []

    monkeypatch.setattr(MediaQueryService, "get_downloadable_media", _fake_downloadables)
    monkeypatch.setattr("backend.app.routers.media.iter_zip_media", lambda rows, **kw: iter([b"z"]))
    monkeypatch.setattr("backend.app.routers.media.build_download_metadata", _no_metadata)

    ids = [str(uuid.uuid4()) for _ in range(640)]
    response = api_client.post("/api/v1/media/download", json={"media_ids": ids})

    assert response.status_code == 200
    assert seen["count"] == 640


def test_download_link_roundtrip(api_client, monkeypatch):
    from backend.app.services.auth import AuthService
    from backend.app.services.download_links import clear_download_links

    clear_download_links()
    requested = [str(uuid.uuid4()) for _ in range(3)]
    calls = []
    link_user = SimpleNamespace(id=uuid.uuid4())

    async def _fake_downloadables(self, user, media_ids):
        calls.append([str(m) for m in media_ids])
        return [{"filepath": "/tmp/a", "filename": "a.webp"}]

    async def _fake_get_user(self, user_id):
        return link_user

    monkeypatch.setattr(MediaQueryService, "get_downloadable_media", _fake_downloadables)
    monkeypatch.setattr(AuthService, "get_user_by_id", _fake_get_user)
    monkeypatch.setattr("backend.app.routers.media.iter_zip_media", lambda rows, **kw: iter([b"zip-bytes"]))
    monkeypatch.setattr("backend.app.routers.media.build_download_metadata", _no_metadata)

    created = api_client.post("/api/v1/media/download-links", json={"media_ids": requested})
    assert created.status_code == 201
    url = created.json()["url"]
    assert url.startswith("/api/v1/media/download-links/")

    response = api_client.get(url)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert "attachment" in response.headers["content-disposition"]
    assert response.content == b"zip-bytes"
    assert calls[-1] == requested

    missing = api_client.get("/api/v1/media/download-links/not-a-token")
    assert missing.status_code == 404
    clear_download_links()


def test_download_link_expires(monkeypatch):
    from backend.app.services import download_links

    download_links.clear_download_links()
    token, _ = download_links.issue_download_link(uuid.uuid4(), [uuid.uuid4()])
    assert download_links.resolve_download_link(token) is not None
    now = download_links.time.time()
    monkeypatch.setattr(download_links.time, "time", lambda: now + download_links.DOWNLOAD_LINK_TTL_SECONDS + 1)
    assert download_links.resolve_download_link(token) is None


def test_get_media_contract(api_client, monkeypatch):
    media_id = uuid.uuid4()

    async def _fake_get(self, requested_media_id, user):
        payload = _media_read_payload(str(requested_media_id))
        payload["tag_details"] = []
        payload["external_refs"] = []
        payload["entities"] = []
        payload["related_posts"] = [
            {
                **_media_read_payload(str(uuid.uuid4())),
                "similarity": 0.87,
            }
        ]
        return payload

    monkeypatch.setattr(MediaQueryService, "get_media_detail", _fake_get)

    response = api_client.get(f"/api/v1/media/{media_id}")

    assert response.status_code == 200
    assert response.json()["id"] == str(media_id)
    assert response.json()["related_posts"][0]["similarity"] == 0.87

def test_list_similar_media_contract(api_client, monkeypatch):
    media_id = uuid.uuid4()
    captured = {}

    async def _fake_list(self, requested_media_id, user, *, after, page_size):
        captured.update(media_id=requested_media_id, after=after, page_size=page_size)
        return {
            "items": [{**_media_read_payload(str(uuid.uuid4())), "similarity": 0.91}],
            "next_cursor": "next",
            "has_more": True,
            "page_size": page_size,
        }

    monkeypatch.setattr(MediaQueryService, "list_similar_media", _fake_list)

    response = api_client.get(f"/api/v1/media/{media_id}/similar", params={"after": "abc", "page_size": 10})

    assert response.status_code == 200
    assert captured == {"media_id": media_id, "after": "abc", "page_size": 10}
    assert response.json()["next_cursor"] == "next"
    assert response.json()["items"][0]["similarity"] == 0.91

def test_list_similar_media_rejects_oversized_pages(api_client):
    response = api_client.get(f"/api/v1/media/{uuid.uuid4()}/similar", params={"page_size": 101})

    assert response.status_code == 422

def test_update_media_contract(api_client, monkeypatch):
    media_id = uuid.uuid4()

    async def _fake_update(self, requested_media_id, user, body):
        payload = _media_read_payload(str(requested_media_id))
        payload["tag_details"] = []
        payload["external_refs"] = []
        payload["entities"] = []
        payload["related_posts"] = []
        return payload

    monkeypatch.setattr(MediaMetadataService, "update_media_metadata", _fake_update)

    response = api_client.patch(f"/api/v1/media/{media_id}", json={"version": 1, "favorited": True})

    assert response.status_code == 200
    assert response.json()["id"] == str(media_id)

def test_get_media_file_contract(api_client, monkeypatch, tmp_path):
    media_path = tmp_path / "a.webp"
    media_path.write_bytes(b"abc")

    async def _fake_visible(self, media_id, user):
        return SimpleNamespace(filepath=str(media_path), mime_type="image/webp")

    monkeypatch.setattr(MediaQueryService, "get_visible_media", _fake_visible)

    response = api_client.get(f"/api/v1/media/{uuid.uuid4()}/file")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/webp")

def test_get_media_thumbnail_contract(api_client, monkeypatch, tmp_path):
    thumb_path = tmp_path / "thumb.webp"
    thumb_path.write_bytes(b"thumb")

    async def _fake_visible(self, media_id, user):
        return SimpleNamespace(thumbnail_path=str(thumb_path))

    monkeypatch.setattr(MediaQueryService, "get_visible_media", _fake_visible)

    response = api_client.get(f"/api/v1/media/{uuid.uuid4()}/thumbnail")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/webp")

def test_get_media_poster_contract(api_client, monkeypatch, tmp_path):
    poster_png = tmp_path / "poster.png"
    poster_png.write_bytes(b"poster")
    poster_webp = tmp_path / "poster.webp"
    poster_webp.write_bytes(b"poster-webp")

    state = {"path": str(poster_png)}

    async def _fake_visible(self, media_id, user):
        return SimpleNamespace(poster_path=state["path"])

    monkeypatch.setattr(MediaQueryService, "get_visible_media", _fake_visible)

    response = api_client.get(f"/api/v1/media/{uuid.uuid4()}/poster")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/png")

    state["path"] = str(poster_webp)
    response_webp = api_client.get(f"/api/v1/media/{uuid.uuid4()}/poster")
    assert response_webp.status_code == 200
    assert response_webp.headers["content-type"].startswith("image/webp")


def test_media_assets_emit_cache_headers_and_support_if_none_match(api_client, monkeypatch, tmp_path):
    media_id = uuid.uuid4()
    file_path = tmp_path / "a.webp"
    thumb_path = tmp_path / "thumb.webp"
    poster_path = tmp_path / "poster.webp"
    preview_path = tmp_path / "preview.webp"
    file_path.write_bytes(b"file-bytes")
    thumb_path.write_bytes(b"thumb-bytes")
    poster_path.write_bytes(b"poster-bytes")
    preview_path.write_bytes(b"preview-bytes")

    async def _fake_visible(self, requested_media_id, user):
        return SimpleNamespace(
            id=media_id,
            version=4,
            media_type=MediaType.VIDEO,
            filepath=str(file_path),
            thumbnail_path=str(thumb_path),
            poster_path=str(poster_path),
            preview_path=str(preview_path),
            mime_type="video/mp4",
        )

    monkeypatch.setattr(MediaQueryService, "get_visible_media", _fake_visible)

    expected_cache_control = "private, max-age=86400, stale-while-revalidate=604800"
    for variant in ("file", "preview", "thumbnail", "poster"):
        first = api_client.get(f"/api/v1/media/{media_id}/{variant}")
        assert first.status_code == 200
        assert first.headers["cache-control"] == expected_cache_control
        expected_etag = f'"{media_id}-4-{variant}"'
        assert first.headers["etag"] == expected_etag

        versioned = api_client.get(f"/api/v1/media/{media_id}/{variant}", params={"v": "4"})
        assert versioned.status_code == 200
        assert versioned.headers["cache-control"] == "private, max-age=31536000, immutable"

        not_modified = api_client.get(
            f"/api/v1/media/{media_id}/{variant}",
            headers={"If-None-Match": expected_etag},
        )
        assert not_modified.status_code == 304
        assert not_modified.headers["cache-control"] == expected_cache_control
        assert not_modified.headers["etag"] == expected_etag


def test_get_media_preview_fallbacks_and_x_accel_redirect(api_client, monkeypatch, tmp_path):
    media_id = uuid.uuid4()
    img_path = tmp_path / "orig.png"
    gif_path = tmp_path / "anim.gif"
    poster_path = tmp_path / "poster.webp"
    thumb_path = tmp_path / "thumb.webp"
    preview_path = tmp_path / "preview.webp"
    img_path.write_bytes(b"orig-png")
    gif_path.write_bytes(b"gif-bytes")
    poster_path.write_bytes(b"poster-webp")
    thumb_path.write_bytes(b"thumb-webp")
    preview_path.write_bytes(b"preview-webp")

    current = SimpleNamespace(
        id=media_id,
        version=2,
        media_type=MediaType.IMAGE,
        filepath=str(img_path),
        thumbnail_path=str(thumb_path),
        poster_path=None,
        preview_path=None,
        mime_type="image/png",
        original_filename="hello world.png",
        filename="orig.png",
    )

    async def _fake_visible(self, requested_media_id, user):
        return current

    monkeypatch.setattr(MediaQueryService, "get_visible_media", _fake_visible)

    # Image without preview_path falls back to filepath with short Cache-Control and preview-fallback ETag.
    res = api_client.get(f"/api/v1/media/{media_id}/preview", params={"v": "2"})
    assert res.status_code == 200
    assert res.content == b"orig-png"
    assert res.headers["content-type"].startswith("image/png")
    assert res.headers["cache-control"] == "private, max-age=300"
    assert res.headers["etag"] == f'"{media_id}-2-preview-fallback"'

    # GIF/VIDEO fallback order: poster -> thumbnail -> gif filepath -> 404 for video.
    current.media_type = MediaType.VIDEO
    current.poster_path = str(poster_path)
    res_vid_poster = api_client.get(f"/api/v1/media/{media_id}/preview")
    assert res_vid_poster.status_code == 200
    assert res_vid_poster.headers["content-type"].startswith("image/webp")
    assert res_vid_poster.headers["cache-control"] == "private, max-age=300"

    current.poster_path = None
    res_vid_thumb = api_client.get(f"/api/v1/media/{media_id}/preview")
    assert res_vid_thumb.status_code == 200
    assert res_vid_thumb.content == b"thumb-webp"

    current.thumbnail_path = None
    assert api_client.get(f"/api/v1/media/{media_id}/preview").status_code == 404

    current.media_type = MediaType.GIF
    current.filepath = str(gif_path)
    current.mime_type = "image/gif"
    res_gif = api_client.get(f"/api/v1/media/{media_id}/preview")
    assert res_gif.status_code == 200
    assert res_gif.content == b"gif-bytes"
    assert res_gif.headers["content-type"].startswith("image/gif")

    # Ready preview with X-Accel-Redirect enabled under relative paths.
    rel_dir = tmp_path / ".zukan" / "previews" / "ab"
    rel_dir.mkdir(parents=True)
    rel_preview = rel_dir / "abcd.webp"
    rel_preview.write_bytes(b"ready-preview")
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(settings, "x_accel_redirect_enabled", True)
    monkeypatch.setattr(settings, "x_accel_redirect_prefix", "/internal-library")
    monkeypatch.setattr(
        "backend.app.services.library_storage.storage_available", lambda: True
    )
    current.preview_path = ".zukan/previews/ab/abcd.webp"
    accel_res = api_client.get(f"/api/v1/media/{media_id}/preview", params={"v": "2"})
    assert accel_res.status_code == 200
    assert accel_res.content == b""
    assert accel_res.headers["x-accel-redirect"] == "/internal-library/.zukan/previews/ab/abcd.webp"
    assert "hello%20world.png" in accel_res.headers["content-disposition"]
    assert accel_res.headers["cache-control"] == "private, max-age=31536000, immutable"

def test_delete_media_contract(api_client, monkeypatch):
    async def _fake_delete(self, media_id, user):
        return None

    monkeypatch.setattr(MediaLifecycleService, "soft_delete_media", _fake_delete)

    response = api_client.delete(f"/api/v1/media/{uuid.uuid4()}")

    assert response.status_code == 204

def test_restore_media_contract(api_client, monkeypatch):
    async def _fake_restore(self, media_id, user):
        return None

    monkeypatch.setattr(MediaLifecycleService, "restore_media", _fake_restore)

    response = api_client.post(f"/api/v1/media/{uuid.uuid4()}/restore")

    assert response.status_code == 204

def test_purge_media_contract(api_client, monkeypatch):
    async def _fake_purge(self, media_id, user):
        return None

    monkeypatch.setattr(MediaLifecycleService, "purge_media", _fake_purge)

    response = api_client.delete(f"/api/v1/media/{uuid.uuid4()}/purge")

    assert response.status_code == 204

def test_queue_media_tagging_job_contract(api_client, monkeypatch):
    async def _fake_retag(self, media_id, user):
        return 4

    monkeypatch.setattr(MediaProcessingService, "retag_media", _fake_retag)

    response = api_client.post(f"/api/v1/media/{uuid.uuid4()}/tagging-jobs")

    assert response.status_code == 202
    assert response.json() == {"queued": 4}

def test_queue_bulk_media_tagging_jobs_contract(api_client, monkeypatch):
    async def _fake_bulk_retag(self, media_ids, user):
        return 2

    monkeypatch.setattr(MediaProcessingService, "bulk_retag_media", _fake_bulk_retag)

    response = api_client.post("/api/v1/media/tagging-jobs", json={"media_ids": [str(uuid.uuid4()), str(uuid.uuid4())]})

    assert response.status_code == 202
    assert response.json() == {"queued": 2}

def test_import_media_tagging_result_contract(api_client, monkeypatch):
    from backend.app.services.tags import TagService

    media_id = uuid.uuid4()
    captured = {}

    async def _fake_import(self, requested_media_id, result):
        captured["media_id"] = requested_media_id
        captured["result"] = result

    async def _fake_get(self, requested_media_id, user):
        payload = _media_read_payload(str(requested_media_id))
        payload["tag_details"] = []
        payload["external_refs"] = []
        payload["entities"] = []
        return payload

    monkeypatch.setattr(TagService, "import_tagging_result", _fake_import)
    monkeypatch.setattr(MediaQueryService, "get_media_detail", _fake_get)

    response = api_client.put(
        f"/api/v1/media/{media_id}/tagging-result",
        json={"predictions": [{"name": "saber", "category": 4, "confidence": 0.9}], "is_nsfw": False},
    )

    assert response.status_code == 200
    assert response.json()["id"] == str(media_id)
    assert captured["media_id"] == media_id
    assert captured["result"].predictions[0].name == "saber"
    assert captured["result"].predictions[0].category == 4
    assert captured["result"].is_sensitive is False

def test_import_media_tagging_result_rejects_invalid_confidence(api_client):
    response = api_client.put(
        f"/api/v1/media/{uuid.uuid4()}/tagging-result",
        json={"predictions": [{"name": "saber", "category": 4, "confidence": 1.5}], "is_nsfw": False},
    )

    assert response.status_code == 422


def test_media_asset_path_returns_503_and_invalidates_gate_when_storage_drops_under_cached_check(
    monkeypatch, tmp_path
):
    from backend.app.routers import media_assets
    from backend.app.services.storage_gate import StorageGate

    gate = StorageGate()
    gate.available = True
    gate._read_cache_key = (tmp_path, "id-1", None)
    gate._read_cache_expires_at = 9999.0
    monkeypatch.setattr(media_assets, "storage_gate", gate)
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)

    storage_state = {"available": False, "checks": 0}

    def _fake_storage_available():
        storage_state["checks"] += 1
        return storage_state["available"]

    monkeypatch.setattr(
        "backend.app.services.library_storage.storage_available",
        _fake_storage_available,
    )

    # Happy path: existing file with check_storage=False skips storage_available() completely.
    existing = tmp_path / "present.webp"
    existing.write_bytes(b"ok")
    assert media_assets._media_asset_path("present.webp", check_storage=False) == existing
    assert storage_state["checks"] == 0

    # Missing file when storage became unavailable -> invalidates gate cache and raises 503.
    epoch_before = gate._cache_epoch
    with pytest.raises(HTTPException) as exc_info:
        media_assets._media_asset_path("missing.webp", check_storage=False)
    assert exc_info.value.status_code == 503
    assert gate.available is False
    assert gate._read_cache_key is None
    assert gate._read_cache_expires_at == 0.0
    assert gate._cache_epoch == epoch_before + 1

    # Non-ValueError OSError when storage became unavailable -> invalidates gate cache and raises 503.
    gate.available = True
    gate._read_cache_key = (tmp_path, "id-1", None)
    gate._read_cache_expires_at = 9999.0

    def _raise_estale(_value):
        raise OSError(errno.ESTALE, "Stale file handle")

    monkeypatch.setattr(media_assets, "resolve_media_path", _raise_estale)
    with pytest.raises(HTTPException) as exc_os_err:
        media_assets._media_asset_path("stale.webp", check_storage=False)
    assert exc_os_err.value.status_code == 503
    assert gate.available is False
    assert gate._read_cache_key is None
    assert gate._read_cache_expires_at == 0.0

    # Genuinely missing file on available storage still returns 404 without invalidating gate.
    monkeypatch.undo()
    gate = StorageGate()
    gate.available = True
    gate._read_cache_key = (tmp_path, "id-1", None)
    gate._read_cache_expires_at = 9999.0
    monkeypatch.setattr(media_assets, "storage_gate", gate)
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", True)
    monkeypatch.setattr(
        "backend.app.services.library_storage.storage_available",
        lambda: True,
    )
    with pytest.raises(HTTPException) as exc_404:
        media_assets._media_asset_path("missing.webp", check_storage=False)
    assert exc_404.value.status_code == 404
    assert gate.available is True
    assert gate._read_cache_key == (tmp_path, "id-1", None)


async def _no_metadata(db, rows):
    return {}
