"""Static serving of the unified web application at ``/`` and ``/designer`` (T17, T49; A2, A3).

Fail-closed file serving: only regular files that resolve inside the bundle directory are
served; anything else is a 404 problem document, never a directory listing and never a path
outside the bundle. Unknown extension-less paths outside ``/api`` fall back to ``index.html``
so the single-page app owns its client-side routes (``/``, ``/sign-in``, ``/dashboard``,
``/designer``, etc.). Routes are excluded from the OpenAPI schema, and ``/api`` paths are
never intercepted by the SPA fallback.
"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

DESIGNER_PREFIX = "/designer"
NOT_BUILT_CODE = "designer_not_built"
NOT_FOUND_CODE = "designer_asset_not_found"

DESIGNER_CSP = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        # Vue Flow positions canvas nodes/edges via inline transforms; script-src stays 'self'.
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        "media-src 'self' blob:",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
"""No external origin is allowed for anything: the bundle is self-contained (amendments A2, A3)."""

WEB_CSP = DESIGNER_CSP

NOT_BUILT_DETAIL = (
    "The web application (including the topology designer) has not been built. Build it with "
    "`npm ci && npm run build` in frontend/ (output goes to src/cyberrange/web/static/), then "
    "reload this page. The REST API under /api/v1 is unaffected."
)

_SECURITY_HEADERS = {
    "Content-Security-Policy": DESIGNER_CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


def default_static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


def designer_built(static_dir: Path | None = None) -> bool:
    """True when the bundle's entry point exists."""
    return ((static_dir or default_static_dir()) / "index.html").is_file()


web_built = designer_built


def _problem(status: int, title: str, code: str, detail: str, instance: str) -> dict[str, Any]:
    return {
        "type": f"urn:cyberrange:problem:{code}",
        "title": title,
        "status": status,
        "code": code,
        "detail": detail,
        "instance": instance,
    }


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "")


def _not_built(request: Request) -> Response:
    if _wants_html(request):
        page = (
            "<!doctype html><html lang=en><meta charset=utf-8>"
            "<title>Designer not built</title>"
            "<body style='font-family:system-ui;max-width:42rem;margin:4rem auto;padding:0 1rem'>"
            f"<h1>Designer not built</h1><p>{escape(NOT_BUILT_DETAIL)}</p></body></html>"
        )
        return HTMLResponse(page, status_code=503, headers=_SECURITY_HEADERS)
    body = _problem(
        503, "Service Unavailable", NOT_BUILT_CODE, NOT_BUILT_DETAIL, str(request.url.path)
    )
    return JSONResponse(
        body, status_code=503, media_type="application/problem+json", headers=_SECURITY_HEADERS
    )


def _resolve(root: Path, relative: str) -> Path | None:
    """The regular file ``relative`` names inside ``root``, or None. Never escapes ``root``."""
    if not relative or "\x00" in relative or relative.startswith(("/", "\\")):
        return None
    try:
        candidate = (root / relative).resolve()
        resolved_root = root.resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(resolved_root) or not candidate.is_file():
        return None
    return candidate


def _serve_bundle_path(root: Path, request: Request, asset_path: str) -> Response:
    """Serve an asset inside ``root`` or fall back to ``index.html`` for client-side routes."""
    if not designer_built(root):
        return _not_built(request)
    found = _resolve(root, asset_path)
    if found is not None:
        headers = dict(_SECURITY_HEADERS)
        immutable = found.parent.name == "assets"
        headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if immutable else "no-cache"
        )
        return FileResponse(found, headers=headers)
    if asset_path and "." in asset_path.rsplit("/", 1)[-1]:
        body = _problem(
            404,
            "Not Found",
            NOT_FOUND_CODE,
            "No such designer asset.",
            str(request.url.path),
        )
        return JSONResponse(
            body,
            status_code=404,
            media_type="application/problem+json",
            headers=_SECURITY_HEADERS,
        )
    index = root / "index.html"
    return FileResponse(index, headers={**_SECURITY_HEADERS, "Cache-Control": "no-store"})


def _is_api_path(request: Request, asset_path: str) -> bool:
    raw_path = request.url.path
    return (
        asset_path == "api"
        or asset_path.startswith("api/")
        or raw_path == "/api"
        or raw_path.startswith("/api/")
    )


def _mount_root(app: FastAPI, root: Path) -> None:
    """Serve the unified SPA at ``/`` and client-side paths outside ``/api``."""

    @app.get("/", include_in_schema=False)
    def web_root(request: Request) -> Response:
        return _serve_bundle_path(root, request, "")

    @app.get("/{asset_path:path}", include_in_schema=False)
    def web_asset(request: Request, asset_path: str = "") -> Response:
        if _is_api_path(request, asset_path):
            raise StarletteHTTPException(status_code=404, detail="Not Found")
        return _serve_bundle_path(root, request, asset_path)


def mount_designer(
    app: FastAPI,
    *,
    static_dir: Path | None = None,
    prefix: str = DESIGNER_PREFIX,
    mount_root: bool | None = None,
) -> None:
    """Serve the unified web bundle under ``prefix`` (default ``/designer``) and ``/``.

    The directory is looked up on every request, so a bundle built while the server runs is
    picked up without a restart. When ``prefix`` is the default ``/designer`` (and ``mount_root``
    is not explicitly ``False``), ``/`` and client-side SPA routes are also mounted while
    preserving ``/designer`` compatibility and leaving ``/api/*`` untouched.
    """
    root = static_dir or default_static_dir()
    norm_prefix = "/" + prefix.strip("/")
    include_root = (norm_prefix == DESIGNER_PREFIX) if mount_root is None else mount_root

    @app.get(norm_prefix, include_in_schema=False)
    def designer_redirect() -> Response:
        return RedirectResponse(f"{norm_prefix}/", status_code=307)

    @app.get(norm_prefix + "/", include_in_schema=False)
    @app.get(norm_prefix + "/{asset_path:path}", include_in_schema=False)
    def designer_asset(request: Request, asset_path: str = "") -> Response:
        return _serve_bundle_path(root, request, asset_path)

    if include_root:
        _mount_root(app, root)


def mount_web(
    app: FastAPI,
    *,
    static_dir: Path | None = None,
    include_designer: bool = True,
) -> None:
    """Serve the unified web application at ``/`` (and ``/designer`` when enabled)."""
    root = static_dir or default_static_dir()
    if include_designer:
        mount_designer(app, static_dir=root, prefix=DESIGNER_PREFIX, mount_root=True)
    else:
        _mount_root(app, root)
