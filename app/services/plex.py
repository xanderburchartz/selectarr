"""Plex API client: per-user watch status."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Optional

import httpx
from pydantic import BaseModel

from app.services.cache import cached
from app.services.http import http_client
from app.version import __version__

_PLEX_TV = "https://plex.tv"
_PAGE_SIZE = 1000
_FRESH, _STALE = 300, 1500  # seconds, see cache.cached
# Leave out everything we do not use; this makes large libraries much faster.
_SLIM = {
    "excludeElements": "Media,Genre,Country,Rating,Collection,Director,Writer,Role,Producer,Similar",
    "excludeFields": "summary,tagline",
}
_MOVIE, _SHOW = 1, 2
_KEEP = {"ratingKey", "guid", "Guid", "viewCount", "leafCount", "viewedLeafCount", "lastViewedAt"}


class PlexUser(BaseModel):
    """A Plex account with its own access token for this server."""

    id: str
    name: str
    token: str


def _headers(token: str, client_id: str) -> dict[str, str]:
    return {
        **({"X-Plex-Token": token} if token else {}),
        "X-Plex-Client-Identifier": client_id,
        "X-Plex-Product": "Selectarr",
        "X-Plex-Version": __version__,
        "Accept": "application/json",
    }


async def _fetch_account(client: httpx.AsyncClient) -> tuple[str, str]:
    resp = await client.get(f"{_PLEX_TV}/api/v2/user")
    resp.raise_for_status()
    data = resp.json()
    return str(data["id"]), data.get("username") or data.get("title") or "Plex owner"


async def get_account(token: str, client_id: str) -> tuple[str, str]:
    """Return (account_id, name) of the Plex account a token belongs to."""
    async with http_client(headers=_headers(token, client_id), timeout=15.0) as client:
        return await _fetch_account(client)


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

    def __init__(self, url: str, token: str, client_id: str = "selectarr-server") -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.client_id = client_id

    @classmethod
    def from_config(cls, config) -> "PlexService":
        return cls(config.url, config.api_key, config.client_id)

    def _key(self, *parts: str) -> str:
        return ":".join(("plex", self.url, self.token, *parts))

    async def refresh_library(self, section_type: str) -> None:
        """Scan all libraries of one type ("movie", "show" or "artist")."""
        async with http_client(
            base_url=self.url, headers=_headers(self.token, self.client_id), timeout=30.0
        ) as client:
            resp = await client.get("/library/sections")
            resp.raise_for_status()
            for section in resp.json()["MediaContainer"].get("Directory") or []:
                if section.get("type") == section_type:
                    resp = await client.get(f"/library/sections/{section['key']}/refresh")
                    resp.raise_for_status()

    async def get_users(self) -> list[PlexUser]:
        """Return the owner plus everyone the server is shared with."""
        return await cached(self._key("users"), self._fetch_users, _FRESH, _STALE)

    async def _fetch_users(self) -> list[PlexUser]:
        async with http_client(
            headers=_headers(self.token, self.client_id), timeout=30.0
        ) as client:
            resp = await client.get(f"{self.url}/identity")
            resp.raise_for_status()
            machine_id = resp.json()["MediaContainer"]["machineIdentifier"]

            owner = await _fetch_account(client)

            # This endpoint only speaks XML.
            resp = await client.get(f"{_PLEX_TV}/api/servers/{machine_id}/shared_servers")
            resp.raise_for_status()
            shared = ET.fromstring(resp.content)

        users = [
            PlexUser(id=owner[0], name=owner[1], token=self.token)
        ]
        for node in shared.iter("SharedServer"):
            user_id, token = node.get("userID"), node.get("accessToken")
            if user_id and token:
                name = node.get("username") or node.get("email") or f"Plex {user_id}"
                users.append(PlexUser(id=user_id, name=name, token=token))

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
        return http_client(
            base_url=self.url, headers=_headers(user.token, self.client_id), timeout=60.0
        )

    async def _get_library(self, user: PlexUser, item_type: int) -> list[dict]:
        """All movies or shows visible to a user, including that user's view counts."""
        return await cached(
            self._key("library", user.id, str(item_type)),
            lambda: self._fetch_library(user, item_type),
            _FRESH,
            _STALE,
        )

    async def _fetch_library(self, user: PlexUser, item_type: int) -> list[dict]:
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
                        {"type": item_type, "includeGuids": 1, **_SLIM},
                    )
        return [{k: v for k, v in item.items() if k in _KEEP} for item in items]

    async def get_watched_movies(self, user: PlexUser) -> dict[str, bool]:
        """Return {tmdb_id: watched}."""
        result: dict[str, bool] = {}
        for item in await self._get_library(user, _MOVIE):
            played = (item.get("viewCount") or 0) > 0
            for tmdb_id in _external_ids(item, "tmdb"):
                result[tmdb_id] = result.get(tmdb_id, False) or played
        return result

    async def get_last_watched(self, user: PlexUser, media_type: str) -> dict[str, datetime]:
        """Return {tmdb_id: last_watched} for "movie", {tvdb_id: last_watched} for "series"."""
        item_type, provider = (_MOVIE, "tmdb") if media_type == "movie" else (_SHOW, "tvdb")
        result: dict[str, datetime] = {}
        for item in await self._get_library(user, item_type):
            # Movies that were only started have a date too, but no view count.
            if not item.get("lastViewedAt") or (item_type == _MOVIE and not item.get("viewCount")):
                continue
            watched_at = datetime.fromtimestamp(int(item["lastViewedAt"])).astimezone()
            for media_id in _external_ids(item, provider):
                result[media_id] = max(result.get(media_id, watched_at), watched_at)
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
        return await cached(
            self._key("episodes", user.id, tvdb_id),
            lambda: self._fetch_episodes(user, tvdb_id),
            _FRESH,
        )

    async def _fetch_episodes(
        self, user: PlexUser, tvdb_id: str
    ) -> dict[tuple[int, int], bool]:
        result: dict[tuple[int, int], bool] = {}
        shows = await self._get_library(user, _SHOW)
        async with self._client(user) as client:
            for show in shows:
                if tvdb_id not in _external_ids(show, "tvdb"):
                    continue
                for ep in await self._get_all(
                    client, f"/library/metadata/{show['ratingKey']}/allLeaves", _SLIM
                ):
                    sn, en = ep.get("parentIndex"), ep.get("index")
                    if sn is not None and en is not None:
                        played = (ep.get("viewCount") or 0) > 0
                        result[(sn, en)] = result.get((sn, en), False) or played
        return result
