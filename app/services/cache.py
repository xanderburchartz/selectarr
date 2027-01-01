"""In-memory cache for slow calls to other services."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

_entries: dict[str, tuple[float, Any]] = {}
_locks: dict[str, asyncio.Lock] = {}
_refreshing: dict[str, asyncio.Task] = {}
_generation = 0


async def cached(
    key: str, load: Callable[[], Awaitable[Any]], ttl: float, stale: float = 0
) -> Any:
    """Return load()'s result, cached for `ttl` seconds.

    Simultaneous callers share one load. For another `stale` seconds the old value is
    returned right away while a new one is fetched in the background. Errors are
    never cached.
    """
    entry = _entries.get(key)
    age = time.monotonic() - entry[0] if entry else None
    if age is not None and age < ttl:
        return entry[1]
    if age is not None and age < ttl + stale:
        if key not in _refreshing:
            task = asyncio.create_task(_refresh(key, load))
            _refreshing[key] = task
            task.add_done_callback(lambda _t: _refreshing.pop(key, None))
        return entry[1]

    async with _locks.setdefault(key, asyncio.Lock()):
        newer = _entries.get(key)
        if newer and newer is not entry and time.monotonic() - newer[0] < ttl:
            return newer[1]
        return await _load(key, load)


async def _load(key: str, load: Callable[[], Awaitable[Any]]) -> Any:
    generation = _generation
    value = await load()
    if generation == _generation:  # not cleared while loading
        _entries[key] = (time.monotonic(), value)
    return value


async def _refresh(key: str, load: Callable[[], Awaitable[Any]]) -> None:
    try:
        await _load(key, load)
    except Exception:
        pass  # keep the old value until it is too old; then the error is shown


def clear(*prefixes: str) -> None:
    """Forget all entries, or only those whose key starts with one of the prefixes."""
    global _generation
    _generation += 1
    for key in [k for k in _entries if not prefixes or k.startswith(prefixes)]:
        del _entries[key]
