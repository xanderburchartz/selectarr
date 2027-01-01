"""Combined watch status from Jellyfin and (optionally) Plex.

Exposes the same methods the routers already used on JellyfinService. A Plex user
that is linked to a Jellyfin user counts as one person: watched on either server
means watched. Any Plex failure is raised instead of ignored, because missing Plex
data would make watched items look unwatched (and therefore safe to delete).
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Optional

import httpx

from app.config import AppConfig
from app.models import UserInfo
from app.services.jellyfin import JellyfinService
from app.services.plex import PlexService, PlexUser

IGNORE = "-"


@contextmanager
def _plex_errors(name: str = "Plex"):
    """Re-raise any Plex failure as an httpx error labelled with its source."""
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
        self.jf = JellyfinService(config.jellyfin.url, config.jellyfin.api_key)
        self.plex: Optional[PlexService] = None
        self._user_map: dict[str, str] = {}
        if config.plex:
            self.plex = PlexService(config.plex.url, config.plex.api_key)
            self._user_map = {
                k.strip().lower(): v.strip().lower()
                for k, v in config.plex.user_map.items()
            }

    async def _plex_users(self) -> list[tuple[PlexUser, UserInfo]]:
        """Return (plex_user, person), where person is a Jellyfin user when linked."""
        if not self.plex:
            return []
        jf_by_name = {u.name.lower(): u for u in await self.jf.get_users()}
        with _plex_errors():
            plex_users = await self.plex.get_users()
        result = []
        for pu in plex_users:
            # Without an explicit link, identical names are treated as the same person.
            target = self._user_map.get(pu.name.lower(), pu.name.lower())
            if target == IGNORE:
                continue
            person = jf_by_name.get(target) or UserInfo(
                id=f"plex-{pu.id}", name=f"{pu.name} (Plex)"
            )
            result.append((pu, person))
        return result

    async def get_users(self) -> list[UserInfo]:
        """Jellyfin users, followed by Plex users not linked to one of them."""
        users = list(await self.jf.get_users())
        seen = {u.id for u in users}
        for _, person in await self._plex_users():
            if person.id not in seen:
                seen.add(person.id)
                users.append(person)
        return users

    async def _jellyfin_only(self, users: list[UserInfo]) -> list[UserInfo]:
        ids = {u.id for u in await self.jf.get_users()}
        return [u for u in users if u.id in ids]

    async def build_movie_watch_map(self, users: list[UserInfo]) -> dict[str, dict[str, bool]]:
        """Return {tmdb_id: {user_id: watched}}."""
        result = await self.jf.build_movie_watch_map(await self._jellyfin_only(users))
        for pu, person in await self._plex_users():
            with _plex_errors(f"Plex ({pu.name})"):
                watched = await self.plex.get_watched_movies(pu)
            for tmdb_id, played in watched.items():
                per_user = result.setdefault(tmdb_id, {})
                per_user[person.id] = per_user.get(person.id, False) or played
        return result

    async def build_series_watch_map(self, users: list[UserInfo]) -> dict[str, dict[str, bool]]:
        """Return {tvdb_id: {user_id: fully_watched}}."""
        result = await self.jf.build_series_watch_map(await self._jellyfin_only(users))
        for pu, person in await self._plex_users():
            with _plex_errors(f"Plex ({pu.name})"):
                progress = await self.plex.get_series_progress(pu)
            for tvdb_id, (full, _) in progress.items():
                per_user = result.setdefault(tvdb_id, {})
                per_user[person.id] = per_user.get(person.id, False) or full
        return result

    async def build_series_partial_map(self, users: list[UserInfo]) -> dict[str, dict[str, bool]]:
        """Return {tvdb_id: {user_id: partially_watched}}."""
        result = await self.jf.build_series_partial_map(await self._jellyfin_only(users))
        if not self.plex:
            return result
        for pu, person in await self._plex_users():
            with _plex_errors(f"Plex ({pu.name})"):
                progress = await self.plex.get_series_progress(pu)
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
        users = await self.jf.get_users()
        return await self.jf.get_jellyfin_series_id(users[0].id, tvdb_id) if users else None

    async def get_episode_images(self, jf_series_id: str) -> dict[tuple[int, int], tuple[str, str]]:
        users = await self.jf.get_users()
        return await self.jf.get_episode_images(users[0].id, jf_series_id) if users else {}

    async def build_episode_watch_map(
        self, tvdb_id: Optional[str], jf_series_id: Optional[str]
    ) -> dict[tuple[int, int], dict[str, bool]]:
        """Return {(season, episode): {user_id: watched}} for one series."""
        result: dict[tuple[int, int], dict[str, bool]] = {}
        if jf_series_id:
            for user in await self.jf.get_users():
                data = await self.jf.get_episode_watch_data(user.id, jf_series_id)
                for key, played in data.items():
                    result.setdefault(key, {})[user.id] = played
        if tvdb_id:
            for pu, person in await self._plex_users():
                with _plex_errors(f"Plex ({pu.name})"):
                    data = await self.plex.get_episode_watch_data(pu, tvdb_id)
                for key, played in data.items():
                    per_user = result.setdefault(key, {})
                    per_user[person.id] = per_user.get(person.id, False) or played
        return result
