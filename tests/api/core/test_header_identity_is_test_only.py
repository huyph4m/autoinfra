"""T45 acceptance 7: the header identity cannot be switched on outside the test suite."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.domain import DomainValidationError

HEADERS = {
    "X-Test-Principal": "mallory",
    "X-Test-Tenant": "acme",
    "X-Test-Roles": "tenant_admin,range_operator,auditor",
}


def test_settings_cannot_select_a_header_identity() -> None:
    assert Settings().identity == "none" and Settings(identity="none").identity == "none"
    for value in ("test_headers", "oidc", "headers", ""):
        with pytest.raises(ValueError):
            Settings(identity=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", ["test_headers", "anything"])
def test_the_retired_environment_variable_is_refused_not_ignored(value: str) -> None:
    with pytest.raises(DomainValidationError) as raised:
        Settings.from_env({"CYBERRANGE_IDENTITY": value})
    assert raised.value.code == "identity_setting_retired"
    assert Settings.from_env({"CYBERRANGE_IDENTITY": ""}) == Settings.from_env({})
    assert Settings.from_env({"CYBERRANGE_IDENTITY": "none"}) == Settings.from_env({})


def test_a_default_app_ignores_test_headers_on_every_route() -> None:
    app = create_app(Settings(job_executor="inline"))
    with TestClient(app) as client:
        for path in ("/api/v1/policy", "/api/v1/audit", "/api/v1/reservations", "/api/v1/users"):
            response = client.get(path, headers=HEADERS)
            assert response.status_code == 401, path
        assert "x-cyberrange-identity" not in client.get("/api/v1/policy", headers=HEADERS).headers
        schema = client.get("/api/openapi.json").json()
        assert set(schema["components"]["securitySchemes"]) == {"BearerToken", "SessionCookie"}


def test_the_provider_is_only_reachable_as_an_explicit_argument(make_env: Any) -> None:
    # the test fixtures pass it as a Python argument; the marker header shows it is active
    env = make_env()
    ok = env.api.client.get(
        "/api/v1/audit",
        headers={
            "X-Test-Principal": "a-1",
            "X-Test-Tenant": "tenant-a",
            "X-Test-Roles": "auditor",
        },
    )
    assert ok.status_code == 200 and "non-production" in ok.headers["x-cyberrange-identity"].lower()


def test_production_modules_do_not_import_the_test_identity() -> None:
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[3] / "src" / "cyberrange"
    offenders: list[str] = []
    for path in root.rglob("*.py"):
        if path.name == "testing.py" and path.parent.name == "api":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""] + [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(
                n == "cyberrange.api.testing" or n.startswith("cyberrange.api.testing.")
                for n in names
            ):
                offenders.append(str(path.relative_to(root)))
    assert offenders == []
