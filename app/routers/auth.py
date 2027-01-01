"""Authentication routes: login and logout."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app.config import get_config
from app.services.auth import _COOKIE, create_session, delete_session, get_session
from app.services import plex_auth
from app.services.jellyfin import JellyfinService
from app.services.plex import get_account

router = APIRouter(tags=["auth"])
from app.templates_env import templates


def _login_page(request: Request, error: str | None = None, status_code: int = 200):
    config = get_config()
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": error, "jellyfin": bool(config.jellyfin), "plex": bool(config.plex)},
        status_code=status_code,
    )


def _set_session_cookie(response, token: str) -> None:
    response.set_cookie(_COOKIE, token, httponly=True, samesite="lax", max_age=24 * 3600)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if get_session(request.cookies.get(_COOKIE)):
        return RedirectResponse("/", status_code=302)
    return _login_page(request)


@router.post("/login")
async def login_submit(
    request: Request,
    username: Annotated[str, Form()],
    password: Annotated[str, Form()],
):
    config = get_config()
    if not config.jellyfin:
        return RedirectResponse("/login", status_code=302)
    jf = JellyfinService(config.jellyfin.url, config.jellyfin.api_key)
    result = await jf.authenticate_user(username, password)
    if not result:
        return _login_page(request, "Incorrect username or password.", 401)
    token = create_session(
        result["user_id"], result["username"], result["is_admin"], result["token"]
    )
    response = RedirectResponse("/", status_code=302)
    _set_session_cookie(response, token)
    return response


@router.post("/login/plex/start")
async def plex_login_start():
    """Begin a Plex sign-in; the browser opens the returned url in a popup."""
    config = get_config()
    if not config.plex:
        return JSONResponse({"error": "Plex is not configured."}, status_code=400)
    try:
        # Separate client id, so signing in never affects the saved server token.
        return await plex_auth.start("login", f"{config.plex.client_id}-login")
    except Exception:
        return JSONResponse({"error": "Could not reach plex.tv."}, status_code=502)


@router.post("/login/plex/{flow_id}/poll")
async def plex_login_poll(flow_id: str):
    """Create a session once the Plex sign-in is done.

    Only the account that linked the server gets in: everyone a server is shared
    with has a Plex account too, and every Selectarr user can delete media.
    """
    plex = get_config().plex
    if not plex:
        return JSONResponse({"error": "Plex is not configured."}, status_code=400)
    try:
        token = await plex_auth.poll(flow_id, "login")
        if not token:
            return {"status": "pending"}
        account_id, name = await get_account(token, f"{plex.client_id}-login")
        owner_id = plex.account_id or (await get_account(plex.api_key, plex.client_id))[0]
    except plex_auth.PlexAuthExpired:
        return JSONResponse({"error": "Plex sign-in expired. Try again."}, status_code=410)
    except Exception:
        return JSONResponse({"error": "Could not reach plex.tv."}, status_code=502)
    plex_auth.finish(flow_id)
    if account_id != owner_id:
        return JSONResponse(
            {"error": "Only the Plex account that linked the server can sign in."},
            status_code=403,
        )
    response = JSONResponse({"status": "ok"})
    _set_session_cookie(response, create_session(f"plex-{account_id}", name, True, ""))
    return response


@router.post("/logout")
async def logout(request: Request):
    token = request.cookies.get(_COOKIE)
    if token:
        delete_session(token)
    response = RedirectResponse("/login", status_code=302)
    response.delete_cookie(_COOKIE)
    return response
