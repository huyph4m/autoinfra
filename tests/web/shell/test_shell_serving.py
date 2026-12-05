"""Serving of the unified web shell at ``/`` and ``/designer`` (task T49, amendment A3)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cyberrange.api import create_app
from cyberrange.api.settings import Settings
from cyberrange.web import (
    NOT_BUILT_CODE,
    WEB_CSP,
    mount_designer,
    mount_web,
    web_built,
)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(
        "<!doctype html><html lang='en'><title>Cyber Range</title><div id=app></div></html>",
        encoding="utf-8",
    )
    (root / "assets" / "index-shell.js").write_text("console.log('shell')", encoding="utf-8")
    (root / "assets" / "index-shell.css").write_text(":root{--bg:#f5f4f8}", encoding="utf-8")
    (root / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>", encoding="utf-8")
    return root


def make_client(static_dir: Path) -> TestClient:
    app = FastAPI()
    mount_web(app, static_dir=static_dir)
    return TestClient(app, follow_redirects=False)


def test_serves_unified_shell_at_root_and_client_routes(bundle: Path) -> None:
    assert web_built(bundle)
    client = make_client(bundle)
    for route in (
        "/",
        "/index.html",
        "/sign-in",
        "/dashboard",
        "/scenarios",
        "/scenarios/scn_000001",
        "/instances",
        "/knowledge",
        "/operations/runs",
        "/admin/users",
    ):
        response = client.get(route)
        assert response.status_code == 200, route
        assert "<div id=app>" in response.text
        assert response.headers["content-security-policy"] == WEB_CSP
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["referrer-policy"] == "no-referrer"
        if route != "/index.html":
            assert response.headers["cache-control"] == "no-store"


def test_designer_compatibility_routes_remain_served(bundle: Path) -> None:
    client = make_client(bundle)
    redirect = client.get("/designer")
    assert redirect.status_code == 307
    assert redirect.headers["location"] == "/designer/"
    for route in ("/designer/", "/designer/revision/rev_000001"):
        response = client.get(route)
        assert response.status_code == 200
        assert "<div id=app>" in response.text
        assert response.headers["content-security-policy"] == WEB_CSP


def test_root_assets_and_missing_assets_behave_fail_closed(bundle: Path) -> None:
    client = make_client(bundle)
    js = client.get("/assets/index-shell.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert js.headers["cache-control"] == "public, max-age=31536000, immutable"

    css = client.get("/assets/index-shell.css")
    assert css.status_code == 200
    assert "css" in css.headers["content-type"]
    assert "immutable" in css.headers["cache-control"]

    icon = client.get("/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["cache-control"] == "no-cache"

    missing = client.get("/assets/missing.js")
    assert missing.status_code == 404
    assert missing.headers["content-type"].startswith("application/problem+json")
    assert missing.json()["code"] == "designer_asset_not_found"


def test_root_not_built_returns_503_problem_and_readable_html(tmp_path: Path) -> None:
    client = make_client(tmp_path / "unbuilt")
    json_resp = client.get("/", headers={"Accept": "application/json"})
    assert json_resp.status_code == 503
    assert json_resp.headers["content-type"].startswith("application/problem+json")
    assert json_resp.json()["code"] == NOT_BUILT_CODE

    html_resp = client.get("/sign-in", headers={"Accept": "text/html"})
    assert html_resp.status_code == 503
    assert html_resp.headers["content-type"].startswith("text/html")
    assert "npm run build" in html_resp.text


def test_traversal_absolute_paths_and_symlinked_dirs_never_escape_bundle(
    bundle: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    secret_file = outside / "secret.txt"
    secret_file.write_text("PLANTED-MARKER-SECRET-991", encoding="utf-8")

    try:
        os.symlink(outside, bundle / "linked_dir")
        os.symlink(secret_file, bundle / "linked_secret.txt")
    except OSError:  # pragma: no cover - platform without symlinks
        pytest.skip("symlinks unavailable")

    client = make_client(bundle)
    probes = (
        "/..%2foutside%2fsecret.txt",
        "/%2e%2e/outside/secret.txt",
        "//etc/passwd",
        "/%2fetc%2fpasswd",
        "/linked_secret.txt",
        "/linked_dir/secret.txt",
        "/designer/linked_dir/secret.txt",
        "/designer//etc/passwd",
    )
    for path in probes:
        response = client.get(path)
        assert "PLANTED-MARKER-SECRET-991" not in response.text, path
        assert "root:" not in response.text, path


def test_api_routes_and_unknown_api_paths_are_never_swallowed_by_spa(
    monkeypatch: pytest.MonkeyPatch, bundle: Path
) -> None:
    import cyberrange.web.designer as web_mod

    monkeypatch.setattr(web_mod, "default_static_dir", lambda: bundle)
    app = create_app(Settings())
    client = TestClient(app, follow_redirects=False)

    # Root and SPA paths serve the web shell with strict self-only CSP
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "<div id=app>" in root_resp.text
    assert "default-src 'none'" in root_resp.headers["content-security-policy"]
    assert "http" not in root_resp.headers["content-security-policy"]

    # API health and OpenAPI remain untouched without static CSP
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert "content-security-policy" not in health.headers

    # Unknown /api/* paths still answer 404 route_not_found problem JSON, never index.html
    unknown_api = client.get("/api/v1/does-not-exist", headers={"Accept": "text/html"})
    assert unknown_api.status_code == 404
    assert unknown_api.headers["content-type"].startswith("application/problem+json")
    assert unknown_api.json()["code"] == "route_not_found"
    assert "content-security-policy" not in unknown_api.headers

    bare_api = client.get("/api/unknown")
    assert bare_api.status_code == 404
    assert bare_api.json()["code"] == "route_not_found"

    # Web routes are excluded from OpenAPI schema
    schema_paths = set(app.openapi()["paths"])
    assert "/" not in schema_paths
    assert all(p.startswith("/api/v1/") for p in schema_paths)


def test_mount_web_without_designer_omits_designer_redirect(bundle: Path) -> None:
    app = FastAPI()
    mount_web(app, static_dir=bundle, include_designer=False)
    client = TestClient(app, follow_redirects=False)
    assert client.get("/").status_code == 200
    # /designer is treated as a normal SPA client route rather than a 307 redirect
    assert client.get("/designer").status_code == 200


def test_mount_designer_explicit_non_root(bundle: Path) -> None:
    app = FastAPI()
    mount_designer(app, static_dir=bundle, mount_root=False)
    client = TestClient(app, follow_redirects=False)
    assert client.get("/designer/").status_code == 200
    assert client.get("/").status_code == 404
