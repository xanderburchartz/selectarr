"""Settings page: configure all service connections via the web UI."""
from __future__ import annotations

from html import escape
from typing import Annotated, Optional

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from starlette.background import BackgroundTask

from app.config import load_raw_config, save_config
from app.services import plex_auth
from app.services.discovery import discover_all
from app.services.jellyfin import JellyfinService
from app.services.plex import PlexService, get_account
from app.services.radarr import RadarrService
from app.services.seerr import SeerrService
from app.services.sonarr import SonarrService
from app.services.lidarr import LidarrService

router = APIRouter(prefix="/settings", tags=["settings"])
from app.templates_env import templates


def _parse_user_map(text: str) -> dict[str, str]:
    """Parse "Plex name = Jellyfin name" lines."""
    result = {}
    for line in text.splitlines():
        plex_name, sep, jf_name = line.partition("=")
        if sep and plex_name.strip() and jf_name.strip():
            result[plex_name.strip()] = jf_name.strip()
    return result


def _raw_to_form(raw: dict) -> dict:
    """Flatten raw config dict into template-friendly keys."""
    jf = raw.get("jellyfin") or {}
    px = raw.get("plex") or {}
    ra = raw.get("radarr") or {}
    so = raw.get("sonarr") or {}
    li = raw.get("lidarr") or {}
    se = raw.get("seerr") or {}
    return {
        "jellyfin_url": jf.get("url", ""),
        "jellyfin_api_key": jf.get("api_key", ""),
        "plex_url": px.get("url", ""),
        "plex_connected": bool(px.get("api_key")),
        "plex_auth_id": "",
        "plex_user_map": "\n".join(f"{k} = {v}" for k, v in (px.get("user_map") or {}).items()),
        "radarr_url": ra.get("url", ""),
        "radarr_api_key": ra.get("api_key", ""),
        "sonarr_url": so.get("url", ""),
        "sonarr_api_key": so.get("api_key", ""),
        "lidarr_url": li.get("url", ""),
        "lidarr_api_key": li.get("api_key", ""),
        "seerr_url": se.get("url", ""),
        "seerr_api_key": se.get("api_key", ""),
        "dry_run": raw.get("dry_run", True),
        "add_import_exclusion": raw.get("add_import_exclusion", True),
    }


def _plex_credentials(auth_id: str) -> Optional[tuple[str, str]]:
    """Return (token, client_id) from a fresh sign-in, else from the saved config."""
    fresh = plex_auth.credentials(auth_id)
    if fresh:
        return fresh
    saved = load_raw_config().get("plex") or {}
    if saved.get("api_key"):
        return saved["api_key"], saved.get("client_id") or "selectarr-server"
    return None


def _require_admin(request: Request) -> bool:
    """Return True if the logged-in user is an admin (or config is not yet complete)."""
    from app.config import is_config_complete
    if not is_config_complete():
        return True  # setup mode — allow anyone
    user = getattr(request.state, "user", None)
    return bool(user and user.get("is_admin"))


@router.get("", response_class=HTMLResponse)
async def settings_page(request: Request, saved: bool = False, error: str = ""):
    """Render the settings form, pre-populated from config and auto-discovery."""
    if not _require_admin(request):
        return templates.TemplateResponse(
            request, "error.html",
            {"message": "Settings are only accessible to administrators."},
            status_code=403,
        )
    from app.config import is_config_complete
    raw = load_raw_config()
    form_values = _raw_to_form(raw)

    # Auto-discover *arr credentials from mounted config.xml files when not yet configured.
    discovery: dict = {}
    if not is_config_complete():
        discovered = discover_all()
        for name, result in discovered.items():
            discovery[name] = {"status": result.status, "url": result.url, "api_key": result.api_key}
            if result.status == "discovered":
                if not form_values.get(f"{name}_url"):
                    form_values[f"{name}_url"] = result.url
                if not form_values.get(f"{name}_api_key"):
                    form_values[f"{name}_api_key"] = result.api_key

    return templates.TemplateResponse(
        request,
        "settings.html",
        {"saved": saved, "error": error, "discovery": discovery, **form_values},
    )


@router.post("", response_class=RedirectResponse)
async def settings_save(  # noqa: PLR0913
    request: Request,
    jellyfin_url: Annotated[str, Form()] = "",
    jellyfin_api_key: Annotated[str, Form()] = "",
    plex_url: Annotated[str, Form()] = "",
    plex_auth_id: Annotated[str, Form()] = "",
    plex_user_map: Annotated[str, Form()] = "",
    radarr_url: Annotated[str, Form()] = "",
    radarr_api_key: Annotated[str, Form()] = "",
    sonarr_url: Annotated[str, Form()] = "",
    sonarr_api_key: Annotated[str, Form()] = "",
    lidarr_url: Annotated[str, Form()] = "",
    lidarr_api_key: Annotated[str, Form()] = "",
    seerr_url: Annotated[str, Form()] = "",
    seerr_api_key: Annotated[str, Form()] = "",
):
    """Save the settings form to config.yaml."""
    if not _require_admin(request):
        return RedirectResponse("/", status_code=303)
    # Checkboxes are absent from form data when unchecked — read the raw form body
    form = await request.form()
    dry_run = "dry_run" in form
    add_import_exclusion = "add_import_exclusion" in form

    def fail(message: str):
        """Show the form again with everything the user typed."""
        return templates.TemplateResponse(
            request,
            "settings.html",
            {
                "saved": False,
                "error": message,
                "discovery": {},
                "jellyfin_url": jellyfin_url,
                "jellyfin_api_key": jellyfin_api_key,
                "plex_url": plex_url,
                "plex_connected": bool(_plex_credentials(plex_auth_id)),
                "plex_auth_id": plex_auth_id,
                "plex_user_map": plex_user_map,
                "radarr_url": radarr_url,
                "radarr_api_key": radarr_api_key,
                "sonarr_url": sonarr_url,
                "sonarr_api_key": sonarr_api_key,
                "lidarr_url": lidarr_url,
                "lidarr_api_key": lidarr_api_key,
                "seerr_url": seerr_url,
                "seerr_api_key": seerr_api_key,
                "dry_run": dry_run,
                "add_import_exclusion": add_import_exclusion,
            },
            status_code=400,
        )

    jellyfin_url = jellyfin_url.strip()
    jellyfin_api_key = jellyfin_api_key.strip()
    plex_url = plex_url.strip()

    if bool(jellyfin_url) != bool(jellyfin_api_key):
        return fail("Jellyfin needs both a URL and an API key.")
    if not plex_url and plex_auth.credentials(plex_auth_id):
        return fail("Choose a Plex server, or enter its URL.")
    if not jellyfin_url and not plex_url:
        return fail("Connect at least one media server: Jellyfin or Plex.")

    config_data: dict = {}
    if jellyfin_url:
        config_data["jellyfin"] = {"url": jellyfin_url, "api_key": jellyfin_api_key}

    if plex_url:
        plex_credentials = _plex_credentials(plex_auth_id)
        if not plex_credentials:
            return fail("Sign in with Plex first.")
        token, client_id = plex_credentials
        account_id = (load_raw_config().get("plex") or {}).get("account_id", "")
        if plex_auth.credentials(plex_auth_id) or not account_id:
            try:
                account_id, _ = await get_account(token, client_id)
            except Exception:
                return fail("Could not verify your Plex account at plex.tv. Try again.")
        config_data["plex"] = {
            "url": plex_url,
            "api_key": token,
            "client_id": client_id,
            "account_id": account_id,
            "user_map": _parse_user_map(plex_user_map),
        }

    config_data["dry_run"] = dry_run
    config_data["add_import_exclusion"] = add_import_exclusion

    if radarr_url.strip() and radarr_api_key.strip():
        config_data["radarr"] = {"url": radarr_url.strip(), "api_key": radarr_api_key.strip()}

    if sonarr_url.strip() and sonarr_api_key.strip():
        config_data["sonarr"] = {"url": sonarr_url.strip(), "api_key": sonarr_api_key.strip()}

    if lidarr_url.strip() and lidarr_api_key.strip():
        config_data["lidarr"] = {"url": lidarr_url.strip(), "api_key": lidarr_api_key.strip()}

    if seerr_url.strip() and seerr_api_key.strip():
        config_data["seerr"] = {"url": seerr_url.strip(), "api_key": seerr_api_key.strip()}

    try:
        save_config(config_data)
    except OSError as exc:
        return fail(f"Could not write config: {exc}")

    plex_auth.finish(plex_auth_id)
    from app.routers.home import warm_up
    return RedirectResponse(
        "/settings?saved=1", status_code=303, background=BackgroundTask(warm_up)
    )


@router.post("/plex/start")
async def plex_start(request: Request):
    """Begin a Plex sign-in; the browser opens the returned url in a popup."""
    if not _require_admin(request):
        return JSONResponse({"error": "Administrators only."}, status_code=403)
    saved = load_raw_config().get("plex") or {}
    try:
        return await plex_auth.start(
            "settings", saved.get("client_id") or plex_auth.new_client_id()
        )
    except Exception:
        return JSONResponse({"error": "Could not reach plex.tv."}, status_code=502)


@router.post("/plex/{flow_id}/poll")
async def plex_poll(flow_id: str, request: Request):
    """Report whether the Plex sign-in is done. The token itself is never returned."""
    if not _require_admin(request):
        return JSONResponse({"error": "Administrators only."}, status_code=403)
    try:
        token = await plex_auth.poll(flow_id, "settings")
    except plex_auth.PlexAuthExpired:
        return JSONResponse({"error": "Plex sign-in expired. Try again."}, status_code=410)
    except Exception:
        return JSONResponse({"error": "Could not reach plex.tv."}, status_code=502)
    return {"status": "ok" if token else "pending"}


@router.post("/plex/servers")
async def plex_servers(request: Request, plex_auth_id: Annotated[str, Form()] = ""):
    """List the LAN and external URLs of the user's own Plex servers."""
    if not _require_admin(request):
        return JSONResponse({"error": "Administrators only."}, status_code=403)
    credentials = _plex_credentials(plex_auth_id)
    if not credentials:
        return JSONResponse({"error": "Sign in with Plex first."}, status_code=400)
    try:
        return {"servers": await plex_auth.discover_servers(*credentials)}
    except Exception:
        return JSONResponse(
            {"error": "Could not get your servers from plex.tv. Try signing in again."},
            status_code=502,
        )


@router.post("/language")
async def set_language(language: Annotated[str, Form()]):
    """Set the UI language cookie and redirect back to /settings."""
    from fastapi.responses import RedirectResponse
    resp = RedirectResponse("/settings", status_code=303)
    from app.i18n import SUPPORTED_LANGUAGES
    if language in SUPPORTED_LANGUAGES:
        resp.set_cookie("selectarr_lang", language, max_age=60*60*24*365, httponly=False, samesite="lax")
    return resp


@router.post("/test/{service}", response_class=HTMLResponse)
async def test_connection(service: str, request: Request):
    """HTMX endpoint: test connectivity to a service and return a status badge.

    Reads {service}_url and {service}_api_key from the form, matching the field
    names used in settings.html so the current typed values are used directly.
    """
    form = await request.form()
    if service == "plex":
        return await _test_plex(request, form)

    url = str(form.get(f"{service}_url", "") or form.get("url", "")).strip()
    api_key = str(form.get(f"{service}_api_key", "") or form.get("api_key", "")).strip()

    if not url or not api_key:
        return HTMLResponse(_badge("warning", "Enter URL and API key first"))

    try:
        if service == "jellyfin":
            jf = JellyfinService(url, api_key)
            users = await jf.get_users()
            return HTMLResponse(_badge("ok", f"Connected &mdash; {len(users)} user(s)"))

        elif service == "radarr":
            ok = await RadarrService(url, api_key).health_check()
            return HTMLResponse(_badge("ok" if ok else "error", "Connected" if ok else "Unreachable"))

        elif service == "sonarr":
            ok = await SonarrService(url, api_key).health_check()
            return HTMLResponse(_badge("ok" if ok else "error", "Connected" if ok else "Unreachable"))

        elif service == "seerr":
            count = await SeerrService(url, api_key).count_requests()
            return HTMLResponse(_badge("ok", f"Connected &mdash; {count} request(s)"))

        elif service == "lidarr":
            ok = await LidarrService(url, api_key).health_check()
            return HTMLResponse(_badge("ok" if ok else "error", "Connected" if ok else "Unreachable"))

        else:
            return HTMLResponse(_badge("error", "Unknown service"))

    except Exception as exc:
        short = str(exc)[:120]
        return HTMLResponse(_badge("error", f"Error: {short}"))


async def _test_plex(request: Request, form) -> HTMLResponse:
    # This uses the stored token, so unlike the other tests it is for admins only.
    if not _require_admin(request):
        return HTMLResponse(_badge("error", "Administrators only"))
    url = str(form.get("plex_url", "")).strip()
    credentials = _plex_credentials(str(form.get("plex_auth_id", "")))
    if not url or not credentials:
        return HTMLResponse(_badge("warning", "Sign in with Plex and choose a server first"))
    try:
        users = await PlexService(url, *credentials).get_users()
    except Exception as exc:
        return HTMLResponse(_badge("error", f"Error: {escape(str(exc)[:120])}"))
    names = escape(", ".join(u.name for u in users))
    return HTMLResponse(_badge("ok", f"Connected &mdash; {names}"))


def _badge(kind: str, text: str) -> str:
    tone = {"ok": "success", "error": "danger", "warning": "warning"}.get(kind, "muted")
    return f'<span class="pill pill-{tone}"><span class="pill-dot"></span>{text}</span>'
