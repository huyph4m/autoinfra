"""Static serving of the built designer bundle under ``/designer``.

Fail-closed file serving: only regular files that resolve inside the bundle directory are
served; anything else is a 404 problem document, never a directory listing and never a path
outside the bundle. Unknown extension-less paths fall back to ``index.html`` so the
single-page app owns its client-side routes. Routes are excluded from the OpenAPI schema.
"""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

DESIGNER_PREFIX = "/designer"
NOT_BUILT_CODE = "designer_not_built"
NOT_FOUND_CODE = "designer_asset_not_found"

DESIGNER_CSP = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self'",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    )
)
"""No external origin is allowed for anything: the bundle is self-contained (plan A2)."""

NOT_BUILT_DETAIL = (
    "The topology designer has not been built. Build it with `npm ci && npm run build` in "
    "frontend/ (output goes to src/cyberrange/web/static/), then reload this page. "
    "The REST API under /api/v1 is unaffected."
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
    if not relative or "\x00" in relative:
        return None
    try:
        candidate = (root / relative).resolve()
        resolved_root = root.resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(resolved_root) or not candidate.is_file():
        return None
    return candidate


def mount_designer(
    app: FastAPI, *, static_dir: Path | None = None, prefix: str = DESIGNER_PREFIX
) -> None:
    """Serve the designer bundle at ``prefix`` (default ``/designer``).

    The directory is looked up on every request, so a bundle built while the server runs is
    picked up without a restart. ``prefix`` must match the bundle's Vite ``base``.
    """
    root = static_dir or default_static_dir()
    prefix = "/" + prefix.strip("/")

    @app.get(prefix, include_in_schema=False)
    def designer_redirect() -> Response:
        return RedirectResponse(f"{prefix}/", status_code=307)

    @app.get(prefix + "/", include_in_schema=False)
    @app.get(prefix + "/{asset_path:path}", include_in_schema=False)
    def designer_asset(request: Request, asset_path: str = "") -> Response:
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
