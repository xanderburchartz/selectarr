"""Plex sign-in (PIN flow) and server discovery through plex.tv.

The Plex token never reaches the browser: the browser only holds a random flow id,
and the token stays in memory here until the settings are saved.
"""
from __future__ import annotations

import asyncio
import secrets
import time
import uuid
from typing import Optional
from urllib.parse import urlencode

import httpx

from app.services.http import http_client
from app.services.plex import _PLEX_TV, _headers

_FLOW_TTL = 3600  # seconds; leaves time to fill in the rest of the settings form
_MAX_FLOWS = 100
_flows: dict[str, dict] = {}


class PlexAuthExpired(Exception):
    """The sign-in attempt is unknown or has expired."""


def new_client_id() -> str:
    return f"selectarr-{uuid.uuid4()}"


def _prune() -> None:
    now = time.monotonic()
    for flow_id in [k for k, f in _flows.items() if now - f["created"] > _FLOW_TTL]:
        del _flows[flow_id]
    while len(_flows) >= _MAX_FLOWS:
        del _flows[next(iter(_flows))]


def _get(flow_id: str, purpose: str) -> Optional[dict]:
    flow = _flows.get(flow_id)
    if not flow or flow["purpose"] != purpose:
        return None
    if time.monotonic() - flow["created"] > _FLOW_TTL:
        del _flows[flow_id]
        return None
    return flow


async def start(purpose: str, client_id: str) -> dict[str, str]:
    """Create a PIN. Returns {id, url}; `url` is the Plex page to open in a popup."""
    _prune()
    async with http_client(headers=_headers("", client_id), timeout=15.0) as client:
        resp = await client.post(f"{_PLEX_TV}/api/v2/pins", params={"strong": "true"})
        resp.raise_for_status()
        pin = resp.json()
    flow_id = secrets.token_urlsafe(32)
    _flows[flow_id] = {
        "purpose": purpose,
        "client_id": client_id,
        "pin_id": pin["id"],
        "token": None,
        "created": time.monotonic(),
    }
    query = urlencode(
        {
            "clientID": client_id,
            "code": pin["code"],
            "context[device][product]": "Selectarr",
            "context[device][deviceName]": "Selectarr",
        }
    )
    return {"id": flow_id, "url": f"https://app.plex.tv/auth/#!?{query}"}


async def poll(flow_id: str, purpose: str) -> Optional[str]:
    """Return the token once the user has signed in, or None while still waiting."""
    flow = _get(flow_id, purpose)
    if not flow:
        raise PlexAuthExpired
    if flow["token"]:
        return flow["token"]
    try:
        async with http_client(
            headers=_headers("", flow["client_id"]), timeout=15.0
        ) as client:
            resp = await client.get(f"{_PLEX_TV}/api/v2/pins/{flow['pin_id']}")
    except httpx.TransportError:
        return None  # temporary hiccup; the browser polls again
    if resp.status_code == 404:
        _flows.pop(flow_id, None)
        raise PlexAuthExpired
    resp.raise_for_status()
    flow["token"] = resp.json().get("authToken") or None
    return flow["token"]


def finish(flow_id: str) -> None:
    _flows.pop(flow_id, None)


def credentials(flow_id: str) -> Optional[tuple[str, str]]:
    """Return (token, client_id) of a completed settings sign-in."""
    flow = _get(flow_id, "settings")
    return (flow["token"], flow["client_id"]) if flow and flow["token"] else None


async def discover_servers(token: str, client_id: str) -> list[dict]:
    """Return the user's own servers with every LAN and external URL.

    Each URL is tried from here, because the browser may be on another network
    than Selectarr. Result: [{name, connections: [{url, local, reachable}]}].
    """
    async with http_client(headers=_headers(token, client_id), timeout=15.0) as client:
        resp = await client.get(f"{_PLEX_TV}/api/v2/resources", params={"includeHttps": 1})
        resp.raise_for_status()
        resources = resp.json()

    servers = []
    # No token on these requests: the address is not verified yet.
    async with http_client(timeout=5.0) as client:

        async def reachable(url: str, machine_id: str) -> bool:
            try:
                resp = await client.get(
                    f"{url}/identity", headers={"Accept": "application/json"}
                )
                found = resp.json()["MediaContainer"]["machineIdentifier"]
                return resp.status_code == 200 and found == machine_id
            except Exception:
                return False

        for res in resources:
            if "server" not in (res.get("provides") or "").split(",") or not res.get("owned"):
                continue
            urls: dict[str, bool] = {}
            for conn in res.get("connections") or []:
                if conn.get("relay"):
                    continue
                local = bool(conn.get("local"))
                if local and conn.get("address") and conn.get("port"):
                    host = conn["address"]
                    host = f"[{host}]" if ":" in host else host
                    urls.setdefault(f"http://{host}:{conn['port']}", True)
                if conn.get("uri"):
                    urls.setdefault(conn["uri"].rstrip("/"), local)
            checks = await asyncio.gather(
                *(reachable(url, res["clientIdentifier"]) for url in urls)
            )
            connections = [
                {"url": url, "local": local, "reachable": ok}
                for (url, local), ok in zip(urls.items(), checks)
            ]
            connections.sort(key=lambda c: (not c["reachable"], not c["local"]))
            servers.append({"name": res.get("name") or "Plex", "connections": connections})
    return servers
