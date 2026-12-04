"""T45: request size limits are enforced before parsing, declared or streamed."""

from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from cyberrange.api import Settings
from cyberrange.api.middleware import RequestSizeLimit

from ..core.harness import API, MakeApp, Person, SessionApp

LIMIT = 2048


def small_app(make_session_app: MakeApp) -> SessionApp:
    return make_session_app(
        settings=_settings(),
    )


def _settings() -> Settings:
    from cyberrange.api.settings import BootstrapAdminSettings
    from cyberrange.identity import IdentityConfig, ScryptParams

    from ..core.harness import BOOTSTRAP_REF, ROOT_LOGIN, TENANT

    return Settings(
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1)),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant=TENANT, password_ref=BOOTSTRAP_REF
        ),
        max_request_bytes=LIMIT,
        job_executor="inline",
    )


def test_an_oversize_declared_body_is_413_before_any_parsing(make_session_app: MakeApp) -> None:
    app = small_app(make_session_app)
    root = app.people["root"]
    body = json.dumps({"login": "x1", "display_name": "d" * (LIMIT * 2)})
    response = app.client.post(
        f"{API}/users", content=body, headers={**root.headers(), "content-type": "application/json"}
    )
    assert response.status_code == 413, response.text
    problem = response.json()
    assert problem["code"] == "request_too_large" and problem["details"]["max_bytes"] == LIMIT
    assert response.headers["content-type"].startswith("application/problem+json")
    assert not any(u["login"] == "x1" for u in app.get("/users", root).json()["items"])


def test_a_streamed_body_without_a_length_cannot_dodge_the_limit(make_session_app: MakeApp) -> None:
    app = small_app(make_session_app)
    root = app.people["root"]

    def chunks() -> Any:
        for _ in range(8):
            yield b'{"login": "streamed", "display_name": "' + b"d" * 600 + b'"}'

    response = app.client.post(
        f"{API}/users",
        content=chunks(),
        headers={**root.headers(), "content-type": "application/json"},
    )
    assert response.status_code == 413 and response.json()["code"] == "request_too_large"


def test_a_body_within_the_limit_is_served_and_a_bad_length_is_refused(
    make_session_app: MakeApp,
) -> None:
    app = small_app(make_session_app)
    root = app.people["root"]
    assert app.post("/users", root, {"login": "okay", "display_name": "ok"}).status_code == 201
    bad = app.client.post(
        f"{API}/users",
        content=b"{}",
        headers={**root.headers(), "content-length": "abc", "content-type": "application/json"},
    )
    assert bad.status_code in (400, 413)


def test_a_path_prefix_can_raise_its_own_limit(make_session_app: MakeApp) -> None:
    app = small_app(make_session_app)
    root: Person = app.people["root"]
    big = {"login": "bigone", "display_name": "d" * (LIMIT * 2)}
    assert app.post("/users", root, big).status_code == 413
    app.client.app.state.body_limit_overrides[f"{API}/users"] = LIMIT * 8  # type: ignore[attr-defined]
    now = app.post("/users", root, big)
    assert now.status_code == 422 and now.json()["code"] == "request_invalid"  # parsed, not 413


def test_responses_carry_the_fixed_security_headers(sapp: SessionApp, root: Person) -> None:
    response = sapp.get("/auth/me", root)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert RequestSizeLimit and TestClient
