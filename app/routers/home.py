"""Home page — library statistics overview."""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.config import get_config, is_config_complete
from app.database import get_log_entries
from app.services import cache

router = APIRouter(tags=["home"])
from app.templates_env import templates

_STATS_TTL = 900  # 15 minutes
_stats_cache: list = []


def _fmt_date(iso: Optional[str]) -> Optional[str]:
    if not iso or iso.startswith("0001"):
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%b %-d, %Y")
    except Exception:
        return None


def _gb(b: int) -> float:
    return round(b / 1_073_741_824, 1)


def _human_space(b: int) -> str:
    """Format a byte count as a human-readable size (TB when >= 1 TB, else GB)."""
    gb = b / 1_073_741_824
    if gb >= 1024:
        return f"{gb / 1024:.1f} TB"
    return f"{gb:.1f} GB"


async def _fetch_movies(config) -> Optional[dict]:
    if not config.radarr:
        return None
    try:
        from app.services.radarr import RadarrService
        movies = await RadarrService(config.radarr.url, config.radarr.api_key).get_movies_cached()
        downloaded = [m for m in movies if m.get("hasFile")]
        total = sum(m.get("sizeOnDisk", 0) or 0 for m in downloaded)
        dated = sorted(
            [m for m in downloaded if m.get("added") and not m["added"].startswith("0001")],
            key=lambda m: m["added"], reverse=True,
        )
        last = dated[0] if dated else None
        return {
            "count": len(downloaded),
            "size_gb": _gb(total),
            "last_added": {"title": f"{last['title']} ({last.get('year', '?')})", "date": _fmt_date(last["added"])} if last else None,
        }
    except Exception:
        return {"error": True}


async def _fetch_series(config) -> Optional[dict]:
    if not config.sonarr:
        return None
    try:
        from app.services.sonarr import SonarrService
        series = await SonarrService(config.sonarr.url, config.sonarr.api_key).get_series_cached()
        total = sum(s.get("statistics", {}).get("sizeOnDisk", 0) or 0 for s in series)
        season_count = sum(
            len([sn for sn in s.get("seasons", [])
                 if sn.get("seasonNumber", 0) > 0
                 and sn.get("statistics", {}).get("episodeFileCount", 0) > 0])
            for s in series
        )
        ep_count = sum(s.get("statistics", {}).get("episodeFileCount", 0) for s in series)
        dated = sorted(
            [s for s in series if s.get("added") and not s["added"].startswith("0001")],
            key=lambda s: s["added"], reverse=True,
        )
        last = dated[0] if dated else None
        return {
            "count": len(series),
            "season_count": season_count,
            "episode_count": ep_count,
            "size_gb": _gb(total),
            "last_added": {"title": last["title"], "date": _fmt_date(last["added"])} if last else None,
        }
    except Exception:
        return {"error": True}


async def _fetch_music(config) -> Optional[dict]:
    if not config.lidarr:
        return None
    try:
        from app.services.lidarr import LidarrService
        svc = LidarrService(config.lidarr.url, config.lidarr.api_key)
        artists, all_albums = await asyncio.gather(svc.get_artists(), svc.get_all_albums())
        artists_with_files = [a for a in artists if a.get("statistics", {}).get("trackFileCount", 0) > 0]
        total = sum(a.get("statistics", {}).get("sizeOnDisk", 0) or 0 for a in artists_with_files)
        album_count = sum(
            1 for a in all_albums if a.get("statistics", {}).get("trackFileCount", 0) > 0
        )
        track_count = sum(a.get("statistics", {}).get("trackFileCount", 0) for a in artists_with_files)
        dated = sorted(
            [a for a in artists_with_files if a.get("added") and not a["added"].startswith("0001")],
            key=lambda a: a["added"], reverse=True,
        )
        last = dated[0] if dated else None
        return {
            "artist_count": len(artists_with_files),
            "album_count": album_count,
            "track_count": track_count,
            "size_gb": _gb(total),
            "last_added": {"title": last["artistName"], "date": _fmt_date(last["added"])} if last else None,
        }
    except Exception:
        return {"error": True}


def _mount_for(path: str, disks: list[tuple[str, int, int]]) -> Optional[tuple[str, int, int]]:
    """Return the (path, free, total) disk entry that `path` lives on (longest prefix)."""
    best = None
    for entry in disks:
        base = entry[0].rstrip("/")
        if path == entry[0] or path == base or path.startswith(base + "/"):
            if best is None or len(entry[0]) > len(best[0]):
                best = entry
    return best


async def _fetch_disk_space(config) -> Optional[dict]:
    """Free/total space of the drive(s) holding the media libraries.

    A single physical disk is often mounted at several paths (e.g. /tv,
    /movies, /config all on the same drive), so summing raw `diskspace` entries
    over-counts. Instead we look up the disk backing each *arr root folder and
    de-duplicate by total size (same physical disk → same total), which matches
    the "Disk Space" figures shown in Radarr/Sonarr/Lidarr themselves.
    """
    services = []
    if config.radarr:
        from app.services.radarr import RadarrService
        services.append(RadarrService(config.radarr.url, config.radarr.api_key))
    if config.sonarr:
        from app.services.sonarr import SonarrService
        services.append(SonarrService(config.sonarr.url, config.sonarr.api_key))
    if config.lidarr:
        from app.services.lidarr import LidarrService
        services.append(LidarrService(config.lidarr.url, config.lidarr.api_key))
    if not services:
        return None

    tasks = []
    for svc in services:
        tasks.append(svc.get_disk_space())
        tasks.append(svc.get_root_folders())
    results = await asyncio.gather(*tasks, return_exceptions=True)

    disks: list[tuple[str, int, int]] = []   # (path, free, total)
    root_paths: list[str] = []               # media library paths
    for i in range(len(services)):
        ds, rf = results[2 * i], results[2 * i + 1]
        if not isinstance(ds, BaseException) and ds:
            for d in ds:
                path, total = d.get("path"), d.get("totalSpace", 0) or 0
                if path and total > 0:
                    disks.append((path, d.get("freeSpace", 0) or 0, total))
        if not isinstance(rf, BaseException) and rf:
            for r in rf:
                if r.get("path"):
                    root_paths.append(r["path"])

    if not disks:
        return None

    # Keyed by total size so the same physical disk is counted once.
    by_disk: dict[int, tuple[int, int]] = {}
    for r in root_paths:
        m = _mount_for(r, disks)
        if m:
            by_disk[m[2]] = (m[1], m[2])
    if not by_disk:
        # No root folders matched — fall back to all distinct disks the services see.
        for (_p, free, total) in disks:
            by_disk[total] = (free, total)

    free = sum(v[0] for v in by_disk.values())
    total = sum(v[1] for v in by_disk.values())
    if total <= 0:
        return None
    return {
        "free_human": _human_space(free),
        "total_human": _human_space(total),
        "used_pct": round((total - free) / total * 100),
    }


async def _fetch_last_deleted() -> dict:
    try:
        entries = await get_log_entries(limit=500)
        result: dict = {}
        for mt in ("movie", "series", "music"):
            last = next(
                (e for e in entries if e.media_type == mt and e.success and not e.dry_run and e.level != "refresh"),
                None,
            )
            result[mt] = {"title": last.title, "date": _fmt_date(last.timestamp)} if last else None
        return result
    except Exception:
        return {"movie": None, "series": None, "music": None}


def invalidate_stats_cache() -> None:
    """Drop the cached Overview stats so the next load recomputes from the *arr APIs.

    Called after a successful deletion so the library size and free disk space
    on the Overview reflect the change immediately, instead of after the TTL.
    """
    cache.clear("radarr:", "sonarr:")
    global _stats_cache
    _stats_cache = []


async def _build_stats(config, force: bool = False) -> dict:
    global _stats_cache
    if not force and _stats_cache and time.monotonic() - _stats_cache[0] < _STATS_TTL:
        return _stats_cache[1]

    movies, series, music, disk, last_del = await asyncio.gather(
        _fetch_movies(config),
        _fetch_series(config),
        _fetch_music(config),
        _fetch_disk_space(config),
        _fetch_last_deleted(),
    )

    if movies and not movies.get("error"):
        movies["last_deleted"] = last_del.get("movie")
    if series and not series.get("error"):
        series["last_deleted"] = last_del.get("series")
    if music and not music.get("error"):
        music["last_deleted"] = last_del.get("music")

    total_gb = round(sum(
        s.get("size_gb", 0) for s in [movies, series, music]
        if s and not s.get("error")
    ), 1)

    data = {"movies": movies, "series": series, "music": music, "total_gb": total_gb, "disk": disk}
    _stats_cache = [time.monotonic(), data]
    return data


@router.get("/", response_class=HTMLResponse)
async def home_page(request: Request):
    config = get_config()
    stats = await _build_stats(config)
    return templates.TemplateResponse(request, "home.html", {"stats": stats})


@router.get("/stats", response_class=HTMLResponse)
async def stats_partial(request: Request, refresh: bool = False):
    config = get_config()
    stats = await _build_stats(config, force=refresh)
    return templates.TemplateResponse(request, "partials/stats.html", {"stats": stats})


# ── Poster UI: overview shelves ──────────────────────────────────────────────


async def _shelf_items(config) -> tuple[list[dict], list]:
    """Movies, series and artists as one list of poster cards."""
    from app.routers.movies import _build_movie_items
    from app.routers.music import _build_artists_list
    from app.routers.series import _build_series_list
    from app.services.images import img_url

    jobs, kinds = [], []
    if config.radarr:
        jobs.append(_build_movie_items("all", None, config)); kinds.append("movie")
    if config.sonarr:
        jobs.append(_build_series_list("all", None, config)); kinds.append("series")
    if config.lidarr:
        jobs.append(_build_artists_list("all", None, config)); kinds.append("artist")
    results = await asyncio.gather(*jobs, return_exceptions=True)

    items: list[dict] = []
    users: list = []
    for kind, res in zip(kinds, results):
        if isinstance(res, Exception):
            continue
        rows, res_users = res[0], res[1]
        users = users or res_users
        for r in rows:
            if kind == "movie":
                id_, title, size, sub, href = r.radarr_id, r.title, r.file_size_bytes or 0, r.year, "/movies"
            elif kind == "series":
                id_, title, size, sub, href = r.sonarr_id, r.title, r.total_size_bytes or 0, r.year, f"/series/{r.sonarr_id}"
            else:
                id_, title, size, sub, href = r.lidarr_id, r.name, r.total_size_bytes or 0, "Artist", f"/music/artist/{r.lidarr_id}"
            ver = r.image_versions.get("poster")
            items.append({
                "kind": kind, "title": title, "size": size, "sub": sub, "href": href,
                "ws": r.watch_status,
                "img": img_url(kind, id_, "poster", 360, ver) if ver else None,
            })
    return items, users


async def warm_up() -> None:
    """Load the library and watch status ahead of the first page view."""
    try:
        if is_config_complete():
            await _shelf_items(get_config())
    except Exception:
        pass  # the pages themselves report connection problems


@router.get("/shelves", response_class=HTMLResponse)
async def shelves_partial(request: Request):
    """HTMX partial: poster shelves on the overview page."""
    config = get_config()
    items, users = await _shelf_items(config)
    by_size = sorted(items, key=lambda i: i["size"], reverse=True)
    watched_all = [i for i in by_size if i["ws"] and i["ws"].watched_by_all and i["kind"] != "artist"]
    in_progress = [
        i for i in by_size
        if i["ws"] and any(i["ws"].partial_per_user.values()) and not i["ws"].watched_by_all
    ]
    shelves = [
        ("home.watched_all", watched_all[:16], sum(i["size"] for i in watched_all)),
        ("home.biggest", by_size[:16], None),
        ("home.in_progress", in_progress[:16], None),
    ]
    return templates.TemplateResponse(
        request, "partials/shelves.html", {"shelves": [s for s in shelves if s[1]], "users": users}
    )
