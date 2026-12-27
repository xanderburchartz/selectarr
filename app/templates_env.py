"""Shared Jinja2Templates instance used by all routers."""
from fastapi.templating import Jinja2Templates
from app.version import __version__
from app.i18n import get_translator, SUPPORTED_LANGUAGES
from app.services.images import cover_versions, img_url

templates = Jinja2Templates(directory="app/templates")
templates.env.globals["app_version"] = __version__
templates.env.globals["SUPPORTED_LANGUAGES"] = SUPPORTED_LANGUAGES
templates.env.globals["img_url"] = img_url
templates.env.globals["cover_versions"] = cover_versions


def _human_size(b) -> str:
    """Bytes -> '15.2 GB' / '334 MB' / '—'."""
    b = b or 0
    if b >= 1024 ** 4:
        return f"{b / 1024 ** 4:.1f} TB"
    if b >= 1024 ** 3:
        return f"{b / 1024 ** 3:.1f} GB"
    if b > 0:
        return f"{b / 1024 ** 2:.0f} MB"
    return "—"


templates.env.filters["human_size"] = _human_size

_orig_tr = templates.TemplateResponse

def _i18n_response(request, name, context=None, **kwargs):
    ctx = dict(context or {})
    lang = getattr(getattr(request, "state", None), "lang", "en")
    ctx.setdefault("t", get_translator(lang))
    ctx.setdefault("current_lang", lang)
    return _orig_tr(request, name, ctx, **kwargs)

templates.TemplateResponse = _i18n_response


def view_mode(request, view=None) -> str:
    """Poster grid (default) or list; remembered in the selectarr_view cookie."""
    v = view or request.cookies.get("selectarr_view") or "grid"
    return v if v in ("grid", "list") else "grid"
