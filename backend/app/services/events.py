from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg
from sqlalchemy import text
from sqlalchemy.engine.url import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import settings
from backend.app.errors.error import AppError

logger = logging.getLogger("backend.app.events")

EVENTS_CHANNEL = "zukan_events"
MAX_NOTIFY_BYTES = 7500

EVENT_BATCH_UPDATED = "batch.updated"
EVENT_MEDIA_UPDATED = "media.updated"
EVENT_BACKFILL_UPDATED = "backfill.updated"
EVENT_TAGGER_UPDATED = "tagger.updated"
EVENT_STORAGE_UPDATED = "storage.updated"
EVENT_RELOAD_APP_CONFIG = "reload_app_config"

SSE_EVENT_TYPES = frozenset(
    {
        EVENT_BATCH_UPDATED,
        EVENT_MEDIA_UPDATED,
        EVENT_BACKFILL_UPDATED,
        EVENT_TAGGER_UPDATED,
        EVENT_STORAGE_UPDATED,
    }
)

EventHandler = Callable[[str, dict[str, Any]], Awaitable[None] | None]
ConnectHandler = Callable[[], Awaitable[None] | None]


def asyncpg_dsn(database_url: str) -> str:
    if database_url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + database_url[len("postgresql+asyncpg://") :]
    if database_url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + database_url[len("postgresql+psycopg2://") :]
    return database_url


def format_sse(event_type: str, data: dict[str, Any]) -> str:
    encoded = json.dumps(data, separators=(",", ":"), default=str)
    return f"event: {event_type}\ndata: {encoded}\n\n"


def _encode_notify_payload(event_type: str, payload: dict[str, Any]) -> str | None:
    data = dict(payload)
    raw = json.dumps({"type": event_type, "data": data}, separators=(",", ":"), default=str)
    if len(raw.encode("utf-8")) < MAX_NOTIFY_BYTES:
        return raw
    if isinstance(data.get("error"), str):
        data["error"] = data["error"][:500]
        raw = json.dumps(
            {"type": event_type, "data": data}, separators=(",", ":"), default=str
        )
        if len(raw.encode("utf-8")) < MAX_NOTIFY_BYTES:
            return raw
    logger.warning(
        "Skipping pg_notify event exceeding %s bytes event_type=%s",
        MAX_NOTIFY_BYTES,
        event_type,
    )
    return None


class EventHub:
    def __init__(self, *, on_connect: ConnectHandler | None = None) -> None:
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._handlers: list[EventHandler] = []
        self._connect_handlers: list[ConnectHandler] = []
        if on_connect is not None:
            self._connect_handlers.append(on_connect)
        self._incoming: asyncio.Queue[tuple[str, dict[str, Any]]] | None = None
        self._listen_task: asyncio.Task | None = None
        self._dispatch_task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        if len(self._subscribers) >= max(1, settings.sse_max_subscribers):
            raise AppError(
                status_code=503,
                code="too_many_subscribers",
                detail="Too many active event stream connections",
            )
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=128)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
        self._subscribers.discard(queue)

    def add_handler(self, handler: EventHandler) -> None:
        if handler not in self._handlers:
            self._handlers.append(handler)

    def remove_handler(self, handler: EventHandler) -> None:
        if handler in self._handlers:
            self._handlers.remove(handler)

    def add_connect_handler(self, handler: ConnectHandler) -> None:
        if handler not in self._connect_handlers:
            self._connect_handlers.append(handler)

    def remove_connect_handler(self, handler: ConnectHandler) -> None:
        if handler in self._connect_handlers:
            self._connect_handlers.remove(handler)

    async def _notify_connect(self) -> None:
        for handler in list(self._connect_handlers):
            try:
                result = handler()
                if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
                    await result
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("EventHub on_connect handler failed")

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> None:
        for handler in list(self._handlers):
            try:
                result = handler(event_type, data)
                if asyncio.iscoroutine(result) or isinstance(result, Awaitable):
                    await result
            except Exception:
                logger.exception("Event handler failed event_type=%s", event_type)

        if event_type not in SSE_EVENT_TYPES:
            return

        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait((event_type, data))
            except asyncio.QueueFull:
                pass

    async def publish_local(self, event_type: str, data: dict[str, Any]) -> None:
        await self.broadcast(event_type, data)

    def _on_notify(self, _conn, _pid: int, _channel: str, payload: str) -> None:
        try:
            parsed = json.loads(payload)
            event_type = parsed.get("type")
            data = parsed.get("data")
            if not isinstance(event_type, str) or not isinstance(data, dict):
                return
        except (json.JSONDecodeError, TypeError, AttributeError):
            logger.warning("Ignoring malformed pg_notify payload on %s", EVENTS_CHANNEL)
            return

        if self._incoming is not None and self._loop is not None:
            self._loop.call_soon_threadsafe(self._enqueue_incoming, event_type, data)

    def _enqueue_incoming(self, event_type: str, data: dict[str, Any]) -> None:
        if self._incoming is None:
            return
        try:
            self._incoming.put_nowait((event_type, data))
        except asyncio.QueueFull:
            try:
                self._incoming.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._incoming.put_nowait((event_type, data))
            except asyncio.QueueFull:
                pass

    async def _dispatch_loop(self) -> None:
        assert self._incoming is not None
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                event_type, data = await self._incoming.get()
            except asyncio.CancelledError:
                raise
            try:
                await self.broadcast(event_type, data)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Failed dispatching event event_type=%s", event_type)

    async def _listen_loop(self) -> None:
        assert self._stop_event is not None
        backoff = 1.0
        while not self._stop_event.is_set():
            conn: asyncpg.Connection | None = None
            try:
                parsed = make_url(settings.database_url)
                if parsed.get_backend_name() != "postgresql":
                    return
                conn = await asyncpg.connect(asyncpg_dsn(settings.database_url))
                await conn.add_listener(EVENTS_CHANNEL, self._on_notify)
                logger.info("EventHub listening on PostgreSQL channel=%s", EVENTS_CHANNEL)
                backoff = 1.0
                await self._notify_connect()
                while not self._stop_event.is_set() and not conn.is_closed():
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=30.0)
                    except asyncio.TimeoutError:
                        await conn.execute("SELECT 1")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "EventHub LISTEN loop disconnected (%s); reconnecting in %.1fs",
                    exc,
                    backoff,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(30.0, backoff * 2)
            finally:
                if conn is not None and not conn.is_closed():
                    try:
                        await conn.remove_listener(EVENTS_CHANNEL, self._on_notify)
                    except Exception:
                        pass
                    try:
                        await conn.close()
                    except Exception:
                        pass

    async def start(self) -> None:
        if self._listen_task is not None and not self._listen_task.done():
            return
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._incoming = asyncio.Queue(maxsize=1024)
        self._dispatch_task = asyncio.create_task(self._dispatch_loop())
        self._listen_task = asyncio.create_task(self._listen_loop())

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        for task in (self._listen_task, self._dispatch_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._listen_task = None
        self._dispatch_task = None
        self._incoming = None
        self._stop_event = None
        self._loop = None


event_hub = EventHub()


async def publish_event(
    db: Any,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    """Publish an event via PostgreSQL NOTIFY in the caller's transaction."""
    raw = _encode_notify_payload(event_type, payload)
    if raw is None:
        return
    if isinstance(db, AsyncSession):
        await db.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": EVENTS_CHANNEL, "payload": raw},
        )
    else:
        await event_hub.publish_local(event_type, payload)
