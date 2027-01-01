"""Plex API client: per-user watch status."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Optional

import httpx
from pydantic import BaseModel

from app.services.jellyfin import _cached
from app.version import __version__

_PLEX_TV = "https://plex.tv"
_PAGE_SIZE = 500
_MOVIE, _SHOW = 1, 2


class PlexUser(BaseModel):
    """A Plex account with its own access token for this server."""

    id: str
    name: str
    token: str


def _headers(token: str) -> dict[str, str]:
    return {
        "X-Plex-Token": token,
        "X-Plex-Client-Identifier": "selectarr-server",
        "X-Plex-Product": "Selectarr",
        "X-Plex-Version": __version__,
        "Accept": "application/json",
    }


def _external_ids(item: dict, provider: str) -> set[str]:
    """Return the tmdb/tvdb ids of a Plex item (new agents and legacy agents)."""
    ids = {
        g["id"].split("://", 1)[1]
        for g in item.get("Guid") or []
        if g.get("id", "").startswith(f"{provider}://")
    }
    legacy = {"tmdb": "themoviedb", "tvdb": "thetvdb"}[provider]
    prefix = f"com.plexapp.agents.{legacy}://"
    guid = item.get("guid") or ""
    if guid.startswith(prefix):
        ids.add(guid[len(prefix):].split("?")[0].split("/")[0])
    return ids


class PlexService:
    """Async client for a Plex Media Server. `token` must belong to the server owner."""

    def __init__(self, url: str, token: str) -> None:
        self.url = url.rstrip("/")
        self.token = token

    def _key(self, *parts: str) -> str:
        return ":".join(("plex", self.url, self.token, *parts))

    async def get_users(self) -> list[PlexUser]:
        """Return the owner plus everyone the server is shared with."""
        key = self._key("users")
        cached = _cached(key)
        if cached is not None:
            return cached

        async with httpx.AsyncClient(headers=_headers(self.token), timeout=30.0) as client:
            resp = await client.get(f"{self.url}/identity")
            resp.raise_for_status()
            machine_id = resp.json()["MediaContainer"]["machineIdentifier"]

            resp = await client.get(f"{_PLEX_TV}/api/v2/user")
            resp.raise_for_status()
            owner = resp.json()

            # This endpoint only speaks XML.
            resp = await client.get(f"{_PLEX_TV}/api/servers/{machine_id}/shared_servers")
            resp.raise_for_status()
            shared = ET.fromstring(resp.content)

        users = [
            PlexUser(
                id=str(owner["id"]),
                name=owner.get("username") or owner.get("title") or "Plex owner",
                token=self.token,
            )
        ]
        for node in shared.iter("SharedServer"):
            user_id, token = node.get("userID"), node.get("accessToken")
            if user_id and token:
                name = node.get("username") or node.get("email") or f"Plex {user_id}"
                users.append(PlexUser(id=user_id, name=name, token=token))

        _cached(key, users)
        return users

    async def _get_all(
        self, client: httpx.AsyncClient, path: str, params: Optional[dict] = None
    ) -> list[dict]:
        """Fetch every page of a Plex listing."""
        items: list[dict] = []
        while True:
            resp = await client.get(
                path,
                params={
                    **(params or {}),
                    "X-Plex-Container-Start": len(items),
                    "X-Plex-Container-Size": _PAGE_SIZE,
                },
            )
            resp.raise_for_status()
            container = resp.json()["MediaContainer"]
            page = container.get("Metadata") or []
            items.extend(page)
            if not page or len(items) >= container.get("totalSize", len(items)):
                return items

    def _client(self, user: PlexUser) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.url, headers=_headers(user.token), timeout=60.0
        )

    async def _get_library(self, user: PlexUser, item_type: int) -> list[dict]:
        """All movies or shows visible to a user, including that user's view counts."""
        key = self._key("library", user.id, str(item_type))
        cached = _cached(key)
        if cached is not None:
            return cached

        section_type = "movie" if item_type == _MOVIE else "show"
        items: list[dict] = []
        async with self._client(user) as client:
            resp = await client.get("/library/sections")
            resp.raise_for_status()
            for section in resp.json()["MediaContainer"].get("Directory") or []:
                if section.get("type") == section_type:
                    items += await self._get_all(
                        client,
                        f"/library/sections/{section['key']}/all",
                        {"type": item_type, "includeGuids": 1},
                    )
        _cached(key, items)
        return items

    async def get_watched_movies(self, user: PlexUser) -> dict[str, bool]:
        """Return {tmdb_id: watched}."""
        result: dict[str, bool] = {}
        for item in await self._get_library(user, _MOVIE):
            played = (item.get("viewCount") or 0) > 0
            for tmdb_id in _external_ids(item, "tmdb"):
                result[tmdb_id] = result.get(tmdb_id, False) or played
        return result

    async def get_series_progress(self, user: PlexUser) -> dict[str, tuple[bool, bool]]:
        """Return {tvdb_id: (fully_watched, partially_watched)}."""
        result: dict[str, tuple[bool, bool]] = {}
        for item in await self._get_library(user, _SHOW):
            total = item.get("leafCount") or 0
            played = item.get("viewedLeafCount") or 0
            for tvdb_id in _external_ids(item, "tvdb"):
                full, partial = result.get(tvdb_id, (False, False))
                full = full or 0 < total <= played
                result[tvdb_id] = (full, not full and (partial or 0 < played < total))
        return result

    async def get_episode_watch_data(
        self, user: PlexUser, tvdb_id: str
    ) -> dict[tuple[int, int], bool]:
        """Return {(season_number, episode_number): played} for one series."""
        key = self._key("episodes", user.id, tvdb_id)
        cached = _cached(key)
        if cached is not None:
            return cached

        result: dict[tuple[int, int], bool] = {}
        shows = await self._get_library(user, _SHOW)
        async with self._client(user) as client:
            for show in shows:
                if tvdb_id not in _external_ids(show, "tvdb"):
                    continue
                for ep in await self._get_all(
                    client, f"/library/metadata/{show['ratingKey']}/allLeaves"
                ):
                    sn, en = ep.get("parentIndex"), ep.get("index")
                    if sn is not None and en is not None:
                        played = (ep.get("viewCount") or 0) > 0
                        result[(sn, en)] = result.get((sn, en), False) or played
        _cached(key, result)
        return result
