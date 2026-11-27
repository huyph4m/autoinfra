"""The API application serves the designer at /designer (T17 + T16 wiring)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from cyberrange.api import create_app
from cyberrange.api.settings import Settings


def test_create_app_mounts_the_designer_outside_the_api_schema() -> None:
    app = create_app(Settings())
    client = TestClient(app)
    response = client.get("/designer/", headers={"accept": "application/json"})
    # built bundle -> 200 app shell; no bundle -> 503 designer_not_built; never 404
    assert response.status_code in (200, 503)
    if response.status_code == 503:
        assert response.json()["code"] == "designer_not_built"
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert not any(path.startswith("/designer") for path in app.openapi()["paths"])


def test_api_responses_carry_no_designer_csp() -> None:
    client = TestClient(create_app(Settings()))
    assert "content-security-policy" not in client.get("/api/v1/health").headers
