from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from backend.app.config import settings
from backend.app.database import AsyncSessionLocal, get_db
from backend.app.models.auth import User
from backend.app.routers.deps import authenticate_events_with_db
from backend.app.services.events import event_hub, format_sse

router = APIRouter(tags=["events"])


async def authenticate_events_request(request: Request) -> User:
    app = getattr(request, "app", None)
    override = app.dependency_overrides.get(get_db) if app is not None else None
    if override is not None:
        gen = override()
        try:
            db = await anext(gen)
            return await authenticate_events_with_db(request, db)
        finally:
            await gen.aclose()

    async with AsyncSessionLocal() as db:
        return await authenticate_events_with_db(request, db)


@router.get("/events")
async def stream_events(request: Request):
    await authenticate_events_request(request)
    queue = event_hub.subscribe()
    keepalive_seconds = max(1, settings.sse_keepalive_seconds)

    async def event_stream():
        try:
            yield ": connected\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event_type, data = await asyncio.wait_for(
                        queue.get(), timeout=keepalive_seconds
                    )
                    yield format_sse(event_type, data)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            event_hub.unsubscribe(queue)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream; charset=utf-8",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
