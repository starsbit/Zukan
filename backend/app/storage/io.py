"""Bound storage I/O without blocking the API event loop.

Cancellation waits for an in-flight operation: dropping a storage lease while a
thread still writes would allow migration cutover to race the write. Mount I/O
limits and recovery time are controlled by the operating system's NFS/SMB client.
"""

import asyncio
from functools import partial
from typing import Callable, Literal, ParamSpec, TypeVar
from weakref import WeakKeyDictionary

import anyio

P = ParamSpec("P")
R = TypeVar("R")
READ_IO_CONCURRENCY = 16
WRITE_IO_CONCURRENCY = 4

_limiters: dict[str, WeakKeyDictionary[asyncio.AbstractEventLoop, anyio.CapacityLimiter]] = {
    "write": WeakKeyDictionary(),
    "read": WeakKeyDictionary(),
}
_pool_limits: dict[str, int] = {
    "write": WRITE_IO_CONCURRENCY,
    "read": READ_IO_CONCURRENCY,
}


def _limiter_for_loop(
    loop: asyncio.AbstractEventLoop, pool: Literal["write", "read"]
) -> anyio.CapacityLimiter:
    pool_limiters = _limiters[pool]
    limiter = pool_limiters.get(loop)
    if limiter is None:
        limiter = anyio.CapacityLimiter(_pool_limits[pool])
        pool_limiters[loop] = limiter
    return limiter


async def _run_in_pool(
    pool: Literal["write", "read"],
    function: Callable[P, R],
    *args: P.args,
    **kwargs: P.kwargs,
) -> R:
    loop = asyncio.get_running_loop()
    limiter = _limiter_for_loop(loop, pool)
    work = asyncio.create_task(
        anyio.to_thread.run_sync(
            partial(function, *args, **kwargs),
            abandon_on_cancel=False,
            limiter=limiter,
        )
    )
    cancelled = False
    # ASGI servers can cancel the raw asyncio task, outside AnyIO cancel scopes.
    # Shield the worker task as well, then deliver cancellation after it exits.
    with anyio.CancelScope(shield=True):
        while True:
            try:
                result = await asyncio.shield(work)
                break
            except asyncio.CancelledError:
                if work.cancelled():
                    raise
                cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


async def run_storage_io(
    function: Callable[P, R],
    *args: P.args,
    pool: Literal["write", "read"] = "write",
    **kwargs: P.kwargs,
) -> R:
    return await _run_in_pool(pool, function, *args, **kwargs)


async def run_storage_read_io(
    function: Callable[P, R], *args: P.args, **kwargs: P.kwargs
) -> R:
    return await _run_in_pool("read", function, *args, **kwargs)
