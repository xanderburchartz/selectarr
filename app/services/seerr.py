"""Seerr API client (also works with Overseerr and Jellyseerr): who requested what."""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import BaseModel

from app.models import RequestInfo
from app.services.cache import cached
from app.services.http import http_client

_PAGE_SIZE = 500
_DECLINED = 3


class Requester(BaseModel):
    """A Seerr user, with what is needed to recognise them on Plex or Jellyfin."""

    seerr_id: int
    name: str
    plex_id: str = ""
    plex_name: str = ""
    jellyfin_id: str = ""
    jellyfin_name: str = ""


class Requests:
    """Requesters per title."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str, str], dict[int, Requester]] = {}

    def add(self, media_type: str, provider: str, media_id, who: Requester) -> None:
        if media_id:
            self._by_key.setdefault((media_type, provider, str(media_id)), {})[who.seerr_id] = who

    def movie(self, tmdb_id) -> list[Requester]:
        return self._find(("movie", "tmdb", tmdb_id))

    def series(self, tvdb_id, tmdb_id=None) -> list[Requester]:
        return self._find(("tv", "tvdb", tvdb_id), ("tv", "tmdb", tmdb_id))

    def requesters(self) -> list[Requester]:
        """Everyone who requested something, once."""
        return list({k: v for found in self._by_key.values() for k, v in found.items()}.values())

    def _find(self, *keys) -> list[Requester]:
        found: dict[int, Requester] = {}
        for media_type, provider, media_id in keys:
            found |= self._by_key.get((media_type, provider, str(media_id)), {})
        return list(found.values())


def _requester(user: dict) -> Requester:
    plex_name = user.get("plexUsername") or ""
    jellyfin_name = user.get("jellyfinUsername") or ""
    return Requester(
        seerr_id=user["id"],
        name=user.get("displayName") or plex_name or jellyfin_name or f"Seerr {user['id']}",
        plex_id=str(user.get("plexId") or ""),
        plex_name=plex_name,
        jellyfin_id=(user.get("jellyfinUserId") or "").replace("-", "").lower(),
        jellyfin_name=jellyfin_name,
    )


class SeerrService:
    def __init__(self, url: str, api_key: str) -> None:
        self.url = url.rstrip("/")
        self.api_key = api_key

    def _client(self):
        return http_client(
            base_url=self.url, headers={"X-Api-Key": self.api_key}, timeout=60.0
        )

    async def count_requests(self) -> int:
        """Number of requests; also proves that the API key works."""
        async with self._client() as client:
            resp = await client.get("/api/v1/request", params={"take": 1})
            resp.raise_for_status()
            return resp.json()["pageInfo"]["results"]

    async def get_requests(self) -> Requests:
        """All requests that were not declined."""
        return await cached(f"seerr:{self.url}:{self.api_key}", self._fetch, ttl=300, stale=1500)

    async def _fetch(self) -> Requests:
        result = Requests()
        skip = 0
        async with self._client() as client:
            while True:
                resp = await client.get(
                    "/api/v1/request", params={"take": _PAGE_SIZE, "skip": skip}
                )
                resp.raise_for_status()
                data = resp.json()
                page = data["results"]
                for req in page:
                    media, user = req.get("media"), req.get("requestedBy")
                    if not media or not user or req.get("status") == _DECLINED:
                        continue
                    who = _requester(user)
                    result.add(req["type"], "tmdb", media.get("tmdbId"), who)
                    result.add(req["type"], "tvdb", media.get("tvdbId"), who)
                skip += len(page)
                if not page or skip >= data["pageInfo"]["results"]:
                    return result


def watched_by_requesters(
    requesters: list[Requester], people: dict[int, Optional[str]], per_user: dict[str, bool]
) -> bool:
    """True if there is a requester and every requester has watched the title.

    `people` maps a Seerr user id to a user id in per_user. Someone who cannot be
    matched counts as "not watched", so the title is not offered for deletion.
    """
    return bool(requesters) and all(
        per_user.get(people.get(r.seerr_id) or "", False) for r in requesters
    )


def request_info(
    requesters: list[Requester], people: dict[int, Optional[str]], dates: dict[str, datetime]
) -> list[RequestInfo]:
    """Requesters with the date they last watched the title; `dates` is {user_id: date}."""
    return [
        RequestInfo(name=r.name, watched_at=dates.get(people.get(r.seerr_id) or ""))
        for r in requesters
    ]
