from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
import uuid

import httpx
import pytest
from fastapi import FastAPI

from backend.app.config import settings
from backend.app.database import get_db
from backend.app.errors.error import AppError
from backend.app.main import app_error_handler, v1_router
from backend.app.models.auth import AuthSession, User
from backend.app.routers.deps import EVENTS_COOKIE_NAME, MEDIA_COOKIE_NAME
from backend.app.services import events as events_service
from backend.app.services import storage_gate as gate_module
from backend.app.services.auth import AuthService
from backend.app.services.owner_auth import auth_fingerprint
from backend.app.utils.tokens import (
    create_access_token,
    create_events_token,
    create_media_token,
    decode_access_claims,
    decode_events_claims,
    decode_media_claims,
)


def _build_sse_test_app(*, user: User, session: AuthSession):
    app = FastAPI()
    app.include_router(v1_router)
    app.add_exception_handler(AppError, app_error_handler)
    app.add_middleware(gate_module.StorageMiddleware)

    class _FakeDB:
        async def get(self, model, pk):
            if model is AuthSession and pk == session.id:
                return session
            if model is User and pk == user.id:
                return user
            return None

        async def execute(self, _stmt):
            return SimpleNamespace(scalar_one_or_none=lambda: None)

        async def scalar(self, _stmt):
            return user

    async def _db_override():
        yield _FakeDB()

    app.dependency_overrides[get_db] = _db_override
    return app


async def _open_asgi_sse(
    app,
    *,
    headers: list[tuple[bytes, bytes]] | None = None,
):
    start_future: asyncio.Future[dict] = asyncio.get_running_loop().create_future()
    chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
    disconnected = asyncio.Event()

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            if not start_future.done():
                start_future.set_result(message)
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            if body:
                await chunks.put(body)
            if not message.get("more_body", False):
                await chunks.put(None)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/events",
        "raw_path": b"/api/v1/events",
        "query_string": b"",
        "headers": headers or [],
        "client": ("127.0.0.1", 12345),
        "server": ("localhost", 80),
    }
    task = asyncio.create_task(app(scope, receive, send))
    start_msg = await asyncio.wait_for(start_future, timeout=2.0)
    resp_headers = {
        k.decode("latin1").lower(): v.decode("latin1")
        for k, v in start_msg.get("headers", [])
    }
    return start_msg["status"], resp_headers, chunks, disconnected, task


def test_token_scope_isolation():
    uid = uuid.uuid4()
    sid = uuid.uuid4()
    access = create_access_token(uid, sid)
    media = create_media_token(uid, sid)
    events = create_events_token(uid, sid)

    assert decode_access_claims(access) is not None
    assert decode_access_claims(media) is None
    assert decode_access_claims(events) is None

    assert decode_media_claims(media) is not None
    assert decode_media_claims(access) is None
    assert decode_media_claims(events) is None

    assert decode_events_claims(events) is not None
    assert decode_events_claims(access) is None
    assert decode_events_claims(media) is None


@pytest.mark.asyncio
async def test_events_auth_and_cookie_rejection(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "storage_dir", tmp_path)
    monkeypatch.setattr(settings, "library_paths_relative", False)
    user = User(
        id=uuid.uuid4(),
        username="owner",
        email="owner@localhost",
        hashed_password="hash",
    )
    session = AuthSession(
        id=uuid.uuid4(),
        auth_config=auth_fingerprint(),
        revoked=False,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    app = _build_sse_test_app(user=user, session=session)
    monkeypatch.setattr(
        AuthService,
        "get_user_by_id",
        lambda self, uid: _async_return(user if uid == user.id else None),
    )
    monkeypatch.setattr(
        AuthService,
        "get_user_by_api_key",
        lambda self, key: _async_return(user if key == "zk_valid_key" else None),
    )

    events_tok = create_events_token(user.id, session.id)
    media_tok = create_media_token(user.id, session.id)
    access_tok = create_access_token(user.id, session.id)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        # Unauthenticated rejected
        assert (await client.get("/api/v1/events")).status_code == 401

        # Media cookie rejected on /events
        assert (
            await client.get(
                "/api/v1/events",
                headers={"Cookie": f"{MEDIA_COOKIE_NAME}={media_tok}"},
            )
        ).status_code == 401

        # Events cookie rejected on /me and /media/{id}/file
        assert (
            await client.get(
                "/api/v1/me", headers={"Authorization": f"Bearer {events_tok}"}
            )
        ).status_code == 401
        assert (
            await client.get(
                f"/api/v1/media/{uuid.uuid4()}/file",
                headers={"Cookie": f"{MEDIA_COOKIE_NAME}={events_tok}"},
            )
        ).status_code == 401

    # Bearer access token, API key, and scoped events cookie accepted on /events
    for headers in (
        [(b"authorization", f"Bearer {access_tok}".encode())],
        [(b"authorization", b"Bearer zk_valid_key")],
        [(b"cookie", f"{EVENTS_COOKIE_NAME}={events_tok}".encode())],
    ):
        status_code, resp_headers, chunks, disconnected, task = await _open_asgi_sse(
            app, headers=headers
        )
        try:
            assert status_code == 200
            assert resp_headers["content-type"].startswith("text/event-stream")
            assert resp_headers["x-accel-buffering"] == "no"
            assert resp_headers["cache-control"] == "no-cache, no-transform"
            first_chunk = await asyncio.wait_for(chunks.get(), timeout=2.0)
            assert first_chunk == b": connected\n\n"
        finally:
            disconnected.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass


@pytest.mark.asyncio
async def test_events_stream_delivers_connected_events_and_keepalive_without_holding_storage_gate(
    monkeypatch,
):
    user = User(
        id=uuid.uuid4(),
        username="owner",
        email="owner@localhost",
        hashed_password="hash",
    )
    session = AuthSession(
        id=uuid.uuid4(),
        auth_config=auth_fingerprint(),
        revoked=False,
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    gate = gate_module.StorageGate()
    monkeypatch.setattr(gate_module, "storage_gate", gate)
    app = _build_sse_test_app(user=user, session=session)
    monkeypatch.setattr(
        AuthService,
        "get_user_by_id",
        lambda self, uid: _async_return(user if uid == user.id else None),
    )
    monkeypatch.setattr(settings, "sse_keepalive_seconds", 1)

    access_tok = create_access_token(user.id, session.id)
    status_code, _, chunks, disconnected, task = await _open_asgi_sse(
        app, headers=[(b"authorization", f"Bearer {access_tok}".encode())]
    )
    try:
        assert status_code == 200
        assert await asyncio.wait_for(chunks.get(), timeout=2.0) == b": connected\n\n"
        assert gate.readers == 0

        await events_service.event_hub.publish_local(
            "media.updated",
            {"media_id": "m1", "tagging_status": "done", "version": 3},
        )
        event_chunk = await asyncio.wait_for(chunks.get(), timeout=2.0)
        assert (
            event_chunk
            == b'event: media.updated\ndata: {"media_id":"m1","tagging_status":"done","version":3}\n\n'
        )
        assert gate.readers == 0

        keepalive_chunk = await asyncio.wait_for(chunks.get(), timeout=2.5)
        assert keepalive_chunk == b": keepalive\n\n"
    finally:
        disconnected.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _async_return(val):
    return val
