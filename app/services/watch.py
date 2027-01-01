"""Combined watch status from Jellyfin, Plex or both.

Exposes the same methods the routers already used on JellyfinService. A Plex user
that is linked to a Jellyfin user counts as one person: watched on either server
means watched. Any Plex failure is raised instead of ignored, because missing Plex
data would make watched items look unwatched (and therefore safe to delete).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import datetime
from typing import Optional

import httpx

from app.config import AppConfig
from app.database import log_action
from app.services import cache
from app.models import UserInfo
from app.services.jellyfin import JellyfinService
from app.services.plex import PlexService, PlexUser
from app.services.seerr import Requests, SeerrService

IGNORE = "-"


@contextmanager
def _source_errors(name: str = "Plex"):
    """Re-raise any failure as an httpx error labelled with its source."""
    try:
        yield
    except httpx.HTTPError as exc:
        exc.source = name
        raise
    except Exception as exc:
        error = httpx.RequestError(f"Unexpected response from {name}: {exc}")
        error.source = name
        raise error from exc


class WatchService:
    def __init__(self, config: AppConfig) -> None:
        self.jf: Optional[JellyfinService] = None
        if config.jellyfin:
            self.jf = JellyfinService(config.jellyfin.url, config.jellyfin.api_key)
        self.plex: Optional[PlexService] = None
        self._seerr = config.seerr
        self._user_map: dict[str, str] = {}
        if config.plex:
            self.plex = PlexService.from_config(config.plex)
            self._user_map = {
                k.strip().lower(): v.strip().lower()
                for k, v in config.plex.user_map.items()
            }

    async def _jf_users(self) -> list[UserInfo]:
        return await self.jf.get_users() if self.jf else []

    async def _plex_users(self) -> list[tuple[PlexUser, UserInfo]]:
        """Return (plex_user, person), where person is a Jellyfin user when linked."""
        if not self.plex:
            return []
        jf_by_name = {u.name.lower(): u for u in await self._jf_users()}
        with _source_errors():
            plex_users = await self.plex.get_users()
        result = []
        for pu in plex_users:
            # Without an explicit link, identical names are treated as the same person.
            target = self._user_map.get(pu.name.lower(), pu.name.lower())
            if target == IGNORE:
                continue
            person = jf_by_name.get(target) or UserInfo(
                id=f"plex-{pu.id}", name=f"{pu.name} (Plex)" if self.jf else pu.name
            )
            result.append((pu, person))
        return result

    async def _from_plex(self, fetch) -> list[tuple[UserInfo, dict]]:
        """Call fetch(plex_user) for all Plex users at once; returns (person, result)."""

        async def one(pu: PlexUser) -> dict:
            with _source_errors(f"Plex ({pu.name})"):
                return await fetch(pu)

        users = await self._plex_users()
        results = await asyncio.gather(*(one(pu) for pu, _ in users))
        return [(person, result) for (_, person), result in zip(users, results)]

    async def get_users(self) -> list[UserInfo]:
        """Jellyfin users, followed by Plex users not linked to one of them."""
        users = list(await self._jf_users())
        seen = {u.id for u in users}
        for _, person in await self._plex_users():
            if person.id not in seen:
                seen.add(person.id)
                users.append(person)
        return users

    async def get_requests(self) -> tuple[Requests, dict[int, Optional[str]]]:
        """Return (requests, {seerr_user_id: user_id or None}) from Seerr.

        Users are matched on their Plex or Jellyfin account id. Names are only used
        when Seerr does not know that id.
        """
        with _source_errors("Seerr"):
            requests = await SeerrService(self._seerr.url, self._seerr.api_key).get_requests()

        by_id: dict[tuple[str, str], str] = {}
        by_name: dict[tuple[str, str], str] = {}
        for user in await self._jf_users():
            by_id["jellyfin", user.id.replace("-", "").lower()] = user.id
            by_name["jellyfin", user.name.lower()] = user.id
        for pu, person in await self._plex_users():
            by_id["plex", pu.id] = person.id
            by_name["plex", pu.name.lower()] = person.id

        people: dict[int, Optional[str]] = {}
        for who in requests.requesters():
            person_id = None
            for source, account_id, name in (
                ("plex", who.plex_id, who.plex_name),
                ("jellyfin", who.jellyfin_id, who.jellyfin_name),
            ):
                if account_id:
                    person_id = person_id or by_id.get((source, account_id))
                elif name:
                    person_id = person_id or by_name.get((source, name.lower()))
            people[who.seerr_id] = person_id
        return requests, people

    async def get_last_watched(self, media_type: str) -> dict[str, dict[str, datetime]]:
        """Return {tmdb_id or tvdb_id: {user_id: last_watched}} for "movie" or "series"."""
        sources = []
        for user in await self._jf_users():
            sources.append((user, await self.jf.get_last_watched(user.id, media_type)))
        sources += await self._from_plex(lambda pu: self.plex.get_last_watched(pu, media_type))
        result: dict[str, dict[str, datetime]] = {}
        for person, dates in sources:
            for media_id, watched_at in dates.items():
                per_user = result.setdefault(media_id, {})
                per_user[person.id] = max(per_user.get(person.id, watched_at), watched_at)
        return result

    async def build_movie_watch_map(self, users: list[UserInfo]) -> dict[str, dict[str, bool]]:
        """Return {tmdb_id: {user_id: watched}}."""
        result = await self.jf.build_movie_watch_map(await self._jf_users()) if self.jf else {}
        for person, watched in await self._from_plex(lambda pu: self.plex.get_watched_movies(pu)):
            for tmdb_id, played in watched.items():
                per_user = result.setdefault(tmdb_id, {})
                per_user[person.id] = per_user.get(person.id, False) or played
        return result

    async def build_series_watch_map(self, users: list[UserInfo]) -> dict[str, dict[str, bool]]:
        """Return {tvdb_id: {user_id: fully_watched}}."""
        result = await self.jf.build_series_watch_map(await self._jf_users()) if self.jf else {}
        for person, progress in await self._from_plex(lambda pu: self.plex.get_series_progress(pu)):
            for tvdb_id, (full, _) in progress.items():
                per_user = result.setdefault(tvdb_id, {})
                per_user[person.id] = per_user.get(person.id, False) or full
        return result

    async def build_series_partial_map(self, users: list[UserInfo]) -> dict[str, dict[str, bool]]:
        """Return {tvdb_id: {user_id: partially_watched}}."""
        result = await self.jf.build_series_partial_map(await self._jf_users()) if self.jf else {}
        if not self.plex:
            return result
        for person, progress in await self._from_plex(lambda pu: self.plex.get_series_progress(pu)):
            for tvdb_id, (_, partial) in progress.items():
                per_user = result.setdefault(tvdb_id, {})
                per_user[person.id] = per_user.get(person.id, False) or partial
        # Fully watched on one server wins from partially watched on the other.
        full_map = await self.build_series_watch_map(users)
        for tvdb_id, per_user in result.items():
            for user_id, full in full_map.get(tvdb_id, {}).items():
                if full:
                    per_user[user_id] = False
        return result

    async def get_jellyfin_series_id(self, tvdb_id: str) -> Optional[str]:
        users = await self._jf_users()
        return await self.jf.get_jellyfin_series_id(users[0].id, tvdb_id) if users else None

    async def get_episode_images(self, jf_series_id: str) -> dict[tuple[int, int], tuple[str, str]]:
        users = await self._jf_users()
        return await self.jf.get_episode_images(users[0].id, jf_series_id) if users else {}

    async def build_episode_watch_map(
        self, tvdb_id: Optional[str], jf_series_id: Optional[str]
    ) -> dict[tuple[int, int], dict[str, bool]]:
        """Return {(season, episode): {user_id: watched}} for one series."""
        result: dict[tuple[int, int], dict[str, bool]] = {}
        if jf_series_id:
            for user in await self._jf_users():
                data = await self.jf.get_episode_watch_data(user.id, jf_series_id)
                for key, played in data.items():
                    result.setdefault(key, {})[user.id] = played
        if tvdb_id:
            for person, data in await self._from_plex(
                lambda pu: self.plex.get_episode_watch_data(pu, tvdb_id)
            ):
                for key, played in data.items():
                    per_user = result.setdefault(key, {})
                    per_user[person.id] = per_user.get(person.id, False) or played
        return result


async def refresh_media_servers(config: AppConfig, media_type: str) -> None:
    """Let the configured media servers rescan after a delete (media_type as in the log)."""
    cache.clear("radarr:", "sonarr:")  # the *arr apps have rescanned by now
    jobs = []
    if config.jellyfin:
        jf = JellyfinService(config.jellyfin.url, config.jellyfin.api_key)
        jobs.append(("Jellyfin", jf.refresh_library))
    if config.plex:
        plex = PlexService.from_config(config.plex)
        section_type = {"movie": "movie", "series": "show", "music": "artist"}[media_type]
        jobs.append(("Plex", lambda: plex.refresh_library(section_type)))
    for name, refresh in jobs:
        success, details = True, "library refresh"
        try:
            await refresh()
        except Exception as exc:
            success, details = False, str(exc)
        await log_action(
            media_type, f"{name} library", "refresh",
            dry_run=False, success=success, details=f"{name}: {details}",
        )
