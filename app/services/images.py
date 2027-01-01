"""Artwork for the poster UI: posters, fanart, logos, album covers, episode stills.

Sources, in order of preference (everything stays on the local network, so the
UI keeps working offline):

1. The *arr ``MediaCover`` folder on disk.  Selectarr already mounts the
   Radarr/Sonarr/Lidarr config directories read-only under ``/arr/<service>``
   (see docker-compose.yml); the *arr apps keep their downloaded artwork there,
   including pre-scaled variants such as ``poster-250.jpg`` and ``fanart-360.jpg``.
2. The same file from the *arr API (``{url}/api/v3/mediacover/...``), for
   setups that do not mount the config directories.
3. Jellyfin's image API, which also scales server-side.  This is the only local
   source for episode stills (Sonarr only stores a remote thetvdb URL for those).

Remote URLs (TMDB, thetvdb, coverartarchive) are never fetched.

Scaled copies are written to ``<config dir>/cache/img``.  URLs carry a version
(the *arr image hash / lastWrite, or the Jellyfin image tag) so the browser can
cache them forever and a changed poster simply gets a new URL.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

import httpx

from app.services.http import http_client
from app.config import get_config

try:  # Pillow is optional: without it the source image is served unscaled.
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

# Allowed output widths — requests are snapped up to one of these so the cache
# stays bounded no matter what the template asks for.
WIDTHS = (120, 240, 360, 480, 720, 1280)

ARR_ROOT = Path(os.environ.get("SELECTARR_ARR_ROOT", "/arr"))

# kind -> (service, {image type -> MediaCover base name})
_ARR_KINDS: dict[str, tuple[str, dict[str, str]]] = {
    "movie": ("radarr", {"poster": "poster", "fanart": "fanart", "logo": "clearlogo"}),
    "series": ("sonarr", {"poster": "poster", "fanart": "fanart", "logo": "clearlogo"}),
    "artist": ("lidarr", {"poster": "poster", "fanart": "fanart", "logo": "clearlogo"}),
    "album": ("lidarr", {"cover": "cover"}),
}
# Pre-scaled variants the *arr apps write next to the original.  The number is
# the *height* (poster-500.jpg is 333x500, fanart-360.jpg is 640x360), so a
# variant is good enough when height >= requested width * typical aspect.
_ARR_VARIANTS = {"poster": (250, 500), "fanart": (180, 360), "banner": (35, 70)}
_ASPECT = {"poster": 1.5, "fanart": 0.5625, "banner": 0.185}

_JELLYFIN_KINDS = {"episode": {"still": "Primary"}, "item": {"primary": "Primary", "backdrop": "Backdrop"}}

_SAFE = re.compile(r"[^A-Za-z0-9_.-]")


def snap_width(w: Optional[int]) -> int:
    if not w or w <= 0:
        return 360
    for size in WIDTHS:
        if w <= size:
            return size
    return WIDTHS[-1]


def cover_versions(images: Optional[list]) -> dict[str, str]:
    """Map coverType -> version token from an *arr ``images`` list.

    Radarr uses ``?h=<hash>``, Sonarr/Lidarr ``?lastWrite=<ticks>``; either way the
    token changes when the artwork changes.  Only covers that exist locally
    (have a ``url``) are returned.
    """
    out: dict[str, str] = {}
    for img in images or []:
        url = img.get("url") or ""
        cover = img.get("coverType")
        if not url or not cover:
            continue
        qs = parse_qs(urlparse(url).query)
        token = (qs.get("h") or qs.get("lastWrite") or [""])[0]
        out[cover] = token or "1"
    return out


def cache_dir() -> Path:
    from app.database import _get_db_path

    return _get_db_path().parent / "cache" / "img"


@dataclass
class ImageResult:
    path: Path
    media_type: str


class ImageNotFound(Exception):
    pass


def _arr_filenames(base: str, width: int, ext: str) -> list[str]:
    """Candidate MediaCover filenames, smallest adequate variant first."""
    names = []
    need = width * _ASPECT.get(base, 1.0)
    for v in _ARR_VARIANTS.get(base, ()):
        if v >= need:
            names.append(f"{base}-{v}{ext}")
    names.append(f"{base}{ext}")
    return names


async def _read_arr(kind: str, item_id: int, image_type: str, width: int) -> tuple[bytes, str]:
    service, types = _ARR_KINDS[kind]
    base = types.get(image_type)
    if not base:
        raise ImageNotFound(image_type)
    ext = ".png" if base == "clearlogo" else ".jpg"
    folder = f"Albums/{item_id}" if kind == "album" else str(item_id)
    names = _arr_filenames(base, width, ext)

    # 1. Local MediaCover folder (read-only mount).
    local_dir = ARR_ROOT / service / "MediaCover" / folder
    for name in names:
        p = local_dir / name
        if p.is_file():
            return await asyncio.to_thread(p.read_bytes), name

    # 2. The *arr API. (The plain /MediaCover/ URLs need a browser login there, an API
    #    key is not enough.) It falls back to the full image if a variant is missing.
    svc_cfg = getattr(get_config(), service, None)
    if svc_cfg:
        api = "v1" if service == "lidarr" else "v3"
        subfolder = f"{kind}/" if service == "lidarr" else ""
        async with http_client(
            base_url=svc_cfg.url.rstrip("/"), headers={"X-Api-Key": svc_cfg.api_key}, timeout=15.0
        ) as client:
            resp = await client.get(f"/api/{api}/mediacover/{subfolder}{item_id}/{names[0]}")
        if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("image/"):
            return resp.content, names[0]
    raise ImageNotFound(f"{kind}/{item_id}/{image_type}")


async def _read_jellyfin(item_id: str, image_type: str, width: int) -> tuple[bytes, str]:
    from app.services.jellyfin import _client

    cfg = get_config().jellyfin
    if not cfg:
        raise ImageNotFound("Jellyfin is not configured")
    async with _client(cfg.url, cfg.api_key) as client:
        resp = await client.get(
            f"/Items/{item_id}/Images/{image_type}", params={"fillWidth": width, "quality": 85}
        )
    if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image/"):
        raise ImageNotFound(f"jellyfin/{item_id}/{image_type}")
    return resp.content, "jellyfin.jpg"


def _scale(data: bytes, width: int, keep_alpha: bool) -> tuple[bytes, str]:
    """Scale to ``width`` (never upscale). Returns (bytes, extension)."""
    if Image is None:
        return data, ".png" if keep_alpha else ".jpg"
    with Image.open(io.BytesIO(data)) as im:
        im.load()
        if im.width > width:
            h = max(1, round(im.height * width / im.width))
            im = im.resize((width, h), Image.LANCZOS)
        buf = io.BytesIO()
        if keep_alpha:
            im.save(buf, "PNG", optimize=True)
            return buf.getvalue(), ".png"
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.save(buf, "JPEG", quality=80, optimize=True, progressive=True)
        return buf.getvalue(), ".jpg"


_locks: dict[str, asyncio.Lock] = {}


async def get_image(kind: str, item_id: str, image_type: str, width: Optional[int], version: str = "") -> ImageResult:
    """Return a cached, scaled image file for the given artwork."""
    width = snap_width(width)
    if kind in _ARR_KINDS:
        if not item_id.isdigit():
            raise ImageNotFound(item_id)
    elif kind in _JELLYFIN_KINDS:
        if image_type not in _JELLYFIN_KINDS[kind] or not re.fullmatch(r"[0-9a-fA-F-]{16,40}", item_id):
            raise ImageNotFound(item_id)
    else:
        raise ImageNotFound(kind)

    keep_alpha = image_type == "logo"
    ver = hashlib.sha1(version.encode()).hexdigest()[:10] if version else "0"
    stem = _SAFE.sub("_", f"{kind}-{item_id}-{image_type}-{width}-{ver}")
    folder = cache_dir() / kind
    ext = ".png" if keep_alpha else ".jpg"
    target = folder / f"{stem}{ext}"
    media_type = "image/png" if keep_alpha else "image/jpeg"
    if target.is_file():
        return ImageResult(target, media_type)

    lock = _locks.setdefault(stem, asyncio.Lock())
    async with lock:
        if target.is_file():
            return ImageResult(target, media_type)
        if kind in _ARR_KINDS:
            data, _ = await _read_arr(kind, int(item_id), image_type, width)
        else:
            data, _ = await _read_jellyfin(item_id, _JELLYFIN_KINDS[kind][image_type], width)
        try:
            scaled, _ = await asyncio.to_thread(_scale, data, width, keep_alpha)
        except Exception:  # unreadable image: serve as-is rather than failing
            scaled = data
        folder.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".tmp")
        await asyncio.to_thread(tmp.write_bytes, scaled)
        os.replace(tmp, target)
    _locks.pop(stem, None)
    return ImageResult(target, media_type)


def img_url(kind: str, item_id, image_type: str, width: int = 360, version: Optional[str] = None) -> str:
    """Template helper: URL for an artwork image (see app/routers/images.py)."""
    url = f"/img/{kind}/{item_id}/{image_type}?w={snap_width(width)}"
    if version:
        url += f"&v={version}"
    return url
