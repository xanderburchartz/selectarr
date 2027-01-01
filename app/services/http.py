"""Shared HTTP connections.

Every `httpx.AsyncClient()` builds its own TLS context and its own connections, and
throws both away again. Clients made here share them, so calls to the same server
reuse an open connection.
"""
from __future__ import annotations

import asyncio
import weakref
from urllib.request import getproxies

import httpx

_SSL_CONTEXT = httpx.create_ssl_context()
# One pool per event loop: connections cannot move between loops.
_pools: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


class _SharedTransport(httpx.AsyncBaseTransport):
    """Delegates to the loop's pool, which stays open when a client is closed."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        loop = asyncio.get_running_loop()
        pool = _pools.get(loop)
        if pool is None:
            pool = _pools[loop] = httpx.AsyncHTTPTransport(
                verify=_SSL_CONTEXT,
                limits=httpx.Limits(
                    max_connections=100, max_keepalive_connections=20, keepalive_expiry=30.0
                ),
            )
        return await pool.handle_async_request(request)


def http_client(**kwargs) -> httpx.AsyncClient:
    """Drop-in replacement for httpx.AsyncClient(...)."""
    if getproxies():
        # A custom transport would bypass the system proxy, so share only the context.
        return httpx.AsyncClient(verify=_SSL_CONTEXT, **kwargs)
    return httpx.AsyncClient(transport=_SharedTransport(), **kwargs)


async def close_pool() -> None:
    pool = _pools.pop(asyncio.get_running_loop(), None)
    if pool:
        await pool.aclose()
