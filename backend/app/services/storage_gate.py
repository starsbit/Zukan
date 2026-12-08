"""Drain file operations before migration, and readers only during cutover."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import threading
import time

from backend.app.storage.filesystem import (
    LibraryFilesystem,
    StorageUnavailable,
    current_filesystem,
)
from backend.app.storage.io import run_storage_io, run_storage_read_io

READ_AVAILABILITY_TTL_SECONDS = 2.0


class StorageGate:
    def __init__(self, *, read_cache_ttl: float = READ_AVAILABILITY_TTL_SECONDS):
        self.condition = asyncio.Condition()
        self.migration_lock = asyncio.Lock()
        self.pending = False
        self.paused = False
        self.frozen = False
        self.writers = 0
        self.readers = 0
        self.available = True
        self._read_cache_ttl = read_cache_ttl
        self._read_cache_key: tuple[Path, str | None, Path | None] | None = None
        self._read_cache_expires_at: float = 0.0
        self._cache_epoch: int = 0
        self._cache_lock = threading.Lock()

    def invalidate_availability_cache(self) -> None:
        with self._cache_lock:
            self._cache_epoch += 1
            self._read_cache_key = None
            self._read_cache_expires_at = 0.0

    @staticmethod
    def _filesystem_cache_key(
        filesystem: LibraryFilesystem,
    ) -> tuple[Path, str | None, Path | None]:
        return (filesystem.root, filesystem.identity, filesystem.mount_path)

    async def _check_availability(self, *, writer: bool) -> bool:
        filesystem = current_filesystem()
        if not writer and self._read_cache_ttl > 0:
            cache_key = self._filesystem_cache_key(filesystem)
            with self._cache_lock:
                if (
                    self.available
                    and self._read_cache_key == cache_key
                    and time.monotonic() < self._read_cache_expires_at
                ):
                    return True
                epoch = self._cache_epoch
            available = await run_storage_read_io(filesystem.available)
            if available:
                with self._cache_lock:
                    if (
                        epoch == self._cache_epoch
                        and not self.frozen
                        and not self.paused
                    ):
                        self.available = True
                        self._read_cache_key = cache_key
                        self._read_cache_expires_at = (
                            time.monotonic() + self._read_cache_ttl
                        )
            else:
                self.invalidate_availability_cache()
                self.available = False
            return available

        with self._cache_lock:
            epoch = self._cache_epoch
        available = await run_storage_io(filesystem.available)
        if available:
            with self._cache_lock:
                if epoch == self._cache_epoch:
                    self.available = True
        else:
            self.invalidate_availability_cache()
            self.available = False
        return available

    @asynccontextmanager
    async def operation(
        self, *, writer=True, wait_for_storage=False, require_available=None
    ):
        if require_available is None:
            require_available = writer
        while True:
            # NAS metadata calls can block as well as file reads. Never perform
            # them under the condition lock or on the API event loop.
            async with self.condition:
                await self.condition.wait_for(
                    lambda: not self.frozen and (not writer or not self.paused)
                )
            available = (
                True
                if not require_available
                else await self._check_availability(writer=writer)
            )
            async with self.condition:
                if self.frozen or (writer and self.paused):
                    continue
                if available:
                    if writer:
                        self.writers += 1
                    else:
                        self.readers += 1
                    break
            if not wait_for_storage:
                raise StorageUnavailable("Library storage is unavailable")
            await asyncio.sleep(5)
        try:
            yield
        except StorageUnavailable:
            self.invalidate_availability_cache()
            self.available = False
            raise
        finally:
            async with self.condition:
                if writer:
                    self.writers -= 1
                else:
                    self.readers -= 1
                self.condition.notify_all()

    @asynccontextmanager
    async def migration(self):
        async with self.migration_lock:
            async with self.condition:
                self.pending = False
                self.paused = True
                self.invalidate_availability_cache()
                await self.condition.wait_for(lambda: self.writers == 0)
            try:
                yield
            finally:
                async with self.condition:
                    self.paused = self.pending
                    self.invalidate_availability_cache()
                    self.condition.notify_all()

    @asynccontextmanager
    async def cutover(self):
        async with self.condition:
            self.frozen = True
            self.invalidate_availability_cache()
            await self.condition.wait_for(
                lambda: self.readers == 0 and self.writers == 0
            )
        try:
            yield
        finally:
            async with self.condition:
                self.frozen = False
                self.invalidate_availability_cache()
                self.condition.notify_all()


storage_gate = StorageGate()


class StorageMiddleware:
    """Pure ASGI middleware holds the lease until streaming responses finish."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or not path.startswith("/api/")
            or "/admin/storage" in path
            or path == "/api/v1/events"
        ):
            return await self.app(scope, receive, send)
        writer = scope.get("method") not in (
            "GET",
            "HEAD",
            "OPTIONS",
        ) and path.startswith("/api/v1/media")
        asset_read = path.startswith(("/api/v1/media", "/api/v1/albums")) and (
            path.endswith(("/file", "/preview", "/thumbnail", "/poster", "/download"))
        )
        from starlette.responses import JSONResponse

        if writer and storage_gate.paused:
            return await JSONResponse(
                {"detail": "Storage is migrating; retry later"}, status_code=503
            )(scope, receive, send)
        response_started = False

        async def tracked_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            async with storage_gate.operation(
                writer=writer, require_available=writer or asset_read
            ):
                if writer or asset_read:
                    scope.setdefault("state", {})["storage_validated"] = True
                await self.app(scope, receive, tracked_send)
        except StorageUnavailable:
            if response_started:
                raise
            return await JSONResponse(
                {"detail": "Library storage is unavailable; metadata is retained"},
                status_code=503,
                headers={"Retry-After": "30"},
            )(scope, receive, send)
