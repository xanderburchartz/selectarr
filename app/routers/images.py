"""Artwork route used by the poster UI: /img/{kind}/{id}/{type}?w=&v=."""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Response
from fastapi.responses import FileResponse

from app.services.images import ImageNotFound, get_image

router = APIRouter(prefix="/img", tags=["images"], include_in_schema=False)


@router.get("/{kind}/{item_id}/{image_type}")
async def image(kind: str, item_id: str, image_type: str, w: Optional[int] = None, v: str = ""):
    try:
        result = await get_image(kind, item_id, image_type, w, v)
    except ImageNotFound:
        # Short cache so artwork that appears later (new download) shows up soon.
        return Response(status_code=404, headers={"Cache-Control": "public, max-age=600"})
    except Exception:
        return Response(status_code=502, headers={"Cache-Control": "no-store"})
    cache = "public, max-age=31536000, immutable" if v else "public, max-age=86400"
    return FileResponse(result.path, media_type=result.media_type, headers={"Cache-Control": cache})
