"""The API-side serving of the designer bundle (T17): works without a built bundle."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from cyberrange.web import (
    DESIGNER_CSP,
    NOT_BUILT_CODE,
    default_static_dir,
    designer_built,
    mount_designer,
)


def make_client(static_dir: Path) -> TestClient:
    app = FastAPI()
    mount_designer(app, static_dir=static_dir)
    return TestClient(app, follow_redirects=False)


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    root = tmp_path / "static"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>Designer</title><div id=app></div>")
    (root / "assets" / "index-abc.js").write_text("console.log('designer')")
    (root / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    return root


def test_not_built_is_a_clear_problem_document(tmp_path: Path) -> None:
    client = make_client(tmp_path / "missing")
    for path in ("/designer/", "/designer/some/route", "/designer/assets/x.js"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.headers["content-type"].startswith("application/problem+json")
        body = response.json()
        assert body["code"] == NOT_BUILT_CODE
        assert body["status"] == 503
        assert "npm run build" in body["detail"]
        assert "frontend/" in body["detail"]


def test_not_built_gives_browsers_a_readable_page(tmp_path: Path) -> None:
    client = make_client(tmp_path / "missing")
    response = client.get("/designer/", headers={"Accept": "text/html,application/xhtml+xml"})
    assert response.status_code == 503
    assert response.headers["content-type"].startswith("text/html")
    assert "Designer not built" in response.text
    assert "npm ci" in response.text


def test_empty_directory_counts_as_not_built(tmp_path: Path) -> None:
    root = tmp_path / "static"
    root.mkdir()
    assert not designer_built(root)
    assert make_client(root).get("/designer/").status_code == 503


def test_serves_the_built_app(bundle: Path) -> None:
    client = make_client(bundle)
    assert designer_built(bundle)
    for path in ("/designer/", "/designer/index.html"):
        response = client.get(path)
        assert response.status_code == 200
        assert "<div id=app>" in response.text
    assert client.get("/designer").status_code == 307
    assert client.get("/designer").headers["location"] == "/designer/"


def test_assets_have_types_and_cache_policy(bundle: Path) -> None:
    client = make_client(bundle)
    js = client.get("/designer/assets/index-abc.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert "immutable" in js.headers["cache-control"]
    icon = client.get("/designer/favicon.svg")
    assert icon.status_code == 200
    assert icon.headers["cache-control"] == "no-cache"
    assert client.get("/designer/").headers["cache-control"] == "no-store"


def test_single_page_fallback_for_client_routes_only(bundle: Path) -> None:
    client = make_client(bundle)
    assert "<div id=app>" in client.get("/designer/revision/rev_1").text
    missing = client.get("/designer/assets/nope.js")
    assert missing.status_code == 404
    assert missing.json()["code"] == "designer_asset_not_found"


def test_never_serves_files_outside_the_bundle(bundle: Path, tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_text("top secret")
    client = make_client(bundle)
    for path in (
        "/designer/..%2fsecret.txt",
        "/designer/%2e%2e/secret.txt",
        "/designer/assets/..%2f..%2fsecret.txt",
        "/designer/..%5csecret.txt",
    ):
        response = client.get(path)
        assert "top secret" not in response.text, path
    with_symlink = bundle / "leak.txt"
    try:
        os.symlink(tmp_path / "secret.txt", with_symlink)
    except OSError:  # pragma: no cover - platform without symlinks
        pytest.skip("symlinks unavailable")
    response = client.get("/designer/leak.txt")
    assert "top secret" not in response.text
    assert response.status_code == 404


def test_directories_are_not_listed(bundle: Path) -> None:
    response = make_client(bundle).get("/designer/assets")
    assert "index-abc" not in response.text
    assert "<div id=app>" in response.text  # falls back to the app shell, no listing


def test_every_response_carries_a_self_only_content_security_policy(bundle: Path) -> None:
    client = make_client(bundle)
    for response in (
        client.get("/designer/"),
        client.get("/designer/assets/index-abc.js"),
        client.get("/designer/assets/nope.js"),
        make_client(bundle.parent / "none").get("/designer/"),
    ):
        assert response.headers["content-security-policy"] == DESIGNER_CSP
        assert response.headers["x-content-type-options"] == "nosniff"
    assert "http" not in DESIGNER_CSP  # no external origin is allowed for anything
    assert "default-src 'none'" in DESIGNER_CSP
    assert "connect-src 'self'" in DESIGNER_CSP


def test_picks_up_a_bundle_built_after_startup(tmp_path: Path) -> None:
    root = tmp_path / "static"
    client = make_client(root)
    assert client.get("/designer/").status_code == 503
    root.mkdir()
    (root / "index.html").write_text("<title>built</title>")
    assert client.get("/designer/").status_code == 200


def test_routes_are_not_part_of_the_openapi_schema(bundle: Path) -> None:
    app = FastAPI()
    mount_designer(app, static_dir=bundle)
    assert not [p for p in app.openapi()["paths"] if p.startswith("/designer")]


def test_custom_prefix(bundle: Path) -> None:
    app = FastAPI()
    mount_designer(app, static_dir=bundle, prefix="/ui/")
    client = TestClient(app)
    assert client.get("/ui/").status_code == 200
    assert client.get("/designer/").status_code == 404


def test_default_static_dir_is_the_git_ignored_build_output() -> None:
    assert default_static_dir().name == "static"
    assert default_static_dir().parent.name == "web"
