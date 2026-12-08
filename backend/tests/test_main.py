from __future__ import annotations
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import pytest
from backend.app.main import API_KEY_AUTH_DESCRIPTION, OPENAPI_SERVERS, _MlStartupState, _augment_openapi_security, _initialize_ml_services, _run_library_enrichment_after_post_tag, ml_startup_state
from backend.app.logging_config import configure_logging
from backend.app.models.auth import User
from backend.app.models.media import Media, MediaType, ProcessingStatus, TaggingStatus

class _FakeResult:
    def __init__(self, value: bool) -> None:
        self._value = value

    def scalar(self) -> bool:
        return self._value

class _FakeDB:
    def __init__(self, has_admin: bool) -> None:
        self.has_admin = has_admin
        self.added = []
        self.committed = False

    async def execute(self, _query):
        return _FakeResult(self.has_admin)

    def add(self, obj) -> None:
        self.added.append(obj)

    async def commit(self) -> None:
        self.committed = True

@asynccontextmanager
async def _session_ctx(fake_db: _FakeDB):
    yield fake_db

def test_augment_openapi_security_describes_api_key_on_existing_bearer_scheme():
    schema = {
        "components": {
            "securitySchemes": {
                "OAuth2PasswordBearer": {
                    "type": "oauth2",
                    "flows": {"password": {"tokenUrl": "/api/v1/auth/login", "scopes": {}}},
                }
            }
        },
        "paths": {
            "/api/v1/me": {
                "get": {"security": [{"OAuth2PasswordBearer": []}]},
            },
            "/api/v1/auth/login": {
                "post": {},
            },
        },
    }

    augmented = _augment_openapi_security(schema)

    assert API_KEY_AUTH_DESCRIPTION in augmented["components"]["securitySchemes"]["OAuth2PasswordBearer"]["description"]
    assert augmented["paths"]["/api/v1/me"]["get"]["security"] == [{"OAuth2PasswordBearer": []}]
    assert "security" not in augmented["paths"]["/api/v1/auth/login"]["post"]

def test_openapi_servers_default_to_current_origin_first():
    assert OPENAPI_SERVERS[0]["url"] == "/"

@pytest.mark.anyio
async def test_ml_startup_state_wait_returns_after_ready():
    state = _MlStartupState()

    state.mark_ready()

    await state.wait_until_ready()

@pytest.mark.anyio
async def test_ml_startup_state_wait_raises_after_failure():
    state = _MlStartupState()
    error = RuntimeError("tagger failed")

    state.mark_failed(error)

    with pytest.raises(RuntimeError, match="ML services failed to initialize") as exc_info:
        await state.wait_until_ready()

    assert exc_info.value.__cause__ is error

@pytest.mark.anyio
async def test_initialize_ml_services_marks_state_ready(monkeypatch):
    calls: list[str] = []
    ml_startup_state.reset()

    async def fake_to_thread(func, *args, **kwargs):
        calls.append(func.__name__)
        return func(*args, **kwargs)

    monkeypatch.setattr("backend.app.main.asyncio.to_thread", fake_to_thread)
    monkeypatch.setattr(
        "backend.app.main.AsyncSessionLocal",
        lambda: _session_ctx(SimpleNamespace(scalar=AsyncMock(return_value=None))),
    )
    monkeypatch.setattr(
        "backend.app.workers.media_workers._persist_tagger_status", AsyncMock()
    )
    monkeypatch.setattr("backend.app.main.load_saved_tagger_backend", AsyncMock(return_value=None))
    monkeypatch.setattr("backend.app.main.tagger.load", lambda: calls.append("tagger.load"))
    monkeypatch.setattr("backend.app.main.ocr_backend.load", lambda: calls.append("ocr_backend.load"))
    monkeypatch.setattr("backend.app.main.embedding_backend.load", lambda: calls.append("embedding_backend.load"))

    await _initialize_ml_services()
    await ml_startup_state.wait_until_ready()

    assert calls == [
        "<lambda>",
        "tagger.load",
        "<lambda>",
        "ocr_backend.load",
        "<lambda>",
        "embedding_backend.load",
    ]
    ml_startup_state.reset()

@pytest.mark.anyio
async def test_initialize_ml_services_marks_state_failed(monkeypatch):
    failure = RuntimeError("download failed")
    ml_startup_state.reset()

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("backend.app.main.asyncio.to_thread", fake_to_thread)
    monkeypatch.setattr(
        "backend.app.main.AsyncSessionLocal",
        lambda: _session_ctx(SimpleNamespace(scalar=AsyncMock(return_value=None))),
    )
    monkeypatch.setattr(
        "backend.app.workers.media_workers._persist_tagger_status", AsyncMock()
    )
    monkeypatch.setattr("backend.app.main.load_saved_tagger_backend", AsyncMock(return_value=None))

    def fail_load():
        raise failure

    monkeypatch.setattr("backend.app.main.tagger.load", fail_load)

    await _initialize_ml_services()

    with pytest.raises(RuntimeError, match="ML services failed to initialize") as exc_info:
        await ml_startup_state.wait_until_ready()

    assert exc_info.value.__cause__ is failure
    ml_startup_state.reset()

def test_configure_logging_wires_backend_and_uvicorn_loggers_to_console():
    configure_logging("warning")

    backend_logger = __import__("logging").getLogger("backend")
    uvicorn_access_logger = __import__("logging").getLogger("uvicorn.access")

    assert backend_logger.level == __import__("logging").WARNING
    assert backend_logger.propagate is False
    assert backend_logger.handlers
    assert uvicorn_access_logger.level == __import__("logging").WARNING
    assert uvicorn_access_logger.propagate is False
    assert uvicorn_access_logger.handlers

@pytest.mark.anyio
async def test_post_tag_library_enrichment_applies_for_enabled_user(monkeypatch):
    user_id = __import__('uuid').uuid4()
    media_id = __import__('uuid').uuid4()
    now = datetime.now(timezone.utc)
    media = Media(id=media_id, filename='one.webp', original_filename='one.webp', filepath='/tmp/one.webp', media_type=MediaType.IMAGE, captured_at=now, uploaded_at=now, version=1, tagging_status=TaggingStatus.DONE, thumbnail_status=ProcessingStatus.DONE, poster_status=ProcessingStatus.NOT_APPLICABLE, deleted_at=None)
    user = User(id=user_id, username='enabled', email='enabled@example.com', hashed_password='x', library_classification_enabled=True)
    db = SimpleNamespace(get=AsyncMock(return_value=media), scalar=AsyncMock(return_value=user))
    enrichment = SimpleNamespace(enrich_media=AsyncMock(return_value=SimpleNamespace(applied={})))
    enrichment_cls = Mock(return_value=enrichment)
    monkeypatch.setattr('backend.app.main.MediaLibraryEnrichmentService', enrichment_cls)
    await _run_library_enrichment_after_post_tag(db, media_id)
    enrichment.enrich_media.assert_awaited_once_with(media_id, apply=True)

@pytest.mark.anyio
async def test_post_tag_library_enrichment_skips_disabled_user(monkeypatch):
    user_id = __import__('uuid').uuid4()
    media_id = __import__('uuid').uuid4()
    now = datetime.now(timezone.utc)
    media = Media(id=media_id, filename='one.webp', original_filename='one.webp', filepath='/tmp/one.webp', media_type=MediaType.IMAGE, captured_at=now, uploaded_at=now, version=1, tagging_status=TaggingStatus.DONE, thumbnail_status=ProcessingStatus.DONE, poster_status=ProcessingStatus.NOT_APPLICABLE, deleted_at=None)
    user = User(id=user_id, username='disabled', email='disabled@example.com', hashed_password='x', library_classification_enabled=False)
    db = SimpleNamespace(get=AsyncMock(return_value=media), scalar=AsyncMock(return_value=user))
    enrichment_cls = Mock()
    monkeypatch.setattr('backend.app.main.MediaLibraryEnrichmentService', enrichment_cls)
    await _run_library_enrichment_after_post_tag(db, media_id)
    enrichment_cls.assert_not_called()


@pytest.mark.anyio
async def test_initialize_ml_services_selects_saved_tagger_before_loading(monkeypatch):
    calls: list[str] = []
    ml_startup_state.reset()

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr("backend.app.main.asyncio.to_thread", fake_to_thread)
    monkeypatch.setattr("backend.app.main.load_saved_tagger_backend", AsyncMock(return_value="pixai_v1_336_int8"))
    monkeypatch.setattr("backend.app.main.tagger.select", lambda backend: calls.append(f"select:{backend}"))
    monkeypatch.setattr("backend.app.main.tagger.load", lambda: calls.append("tagger.load"))
    monkeypatch.setattr("backend.app.main.ocr_backend.load", lambda: None)
    monkeypatch.setattr("backend.app.main.embedding_backend.load", lambda: None)

    await _initialize_ml_services()

    assert calls == ["select:pixai_v1_336_int8", "tagger.load"]
    ml_startup_state.reset()
