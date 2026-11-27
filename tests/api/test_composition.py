"""The composition root, settings, identity providers and audit paging."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import Request

from cyberrange.api import (
    DenyAllIdentityProvider,
    IdentityProvider,
    Services,
    Settings,
    TestHeaderIdentityProvider,
    build_services,
    create_app,
)
from cyberrange.api.identity import NON_PRODUCTION_HEADER
from cyberrange.domain import (
    DEFAULT_EPOCH,
    DomainValidationError,
    FixedClock,
    Principal,
    Role,
    SequentialIdFactory,
    UnauthenticatedError,
)

from .conftest import AUDITOR, AUTHOR, OTHER_ADMIN, TENANT, TRAINER, Api


def request_with(headers: dict[str, str]) -> Request:
    scope = {
        "type": "http",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
    }
    return Request(scope)


def test_settings_are_strict_and_fail_closed() -> None:
    assert Settings().identity == "none" and Settings().storage == "memory"
    assert Settings().tenant_quotas == {}  # no quota: every reservation is denied
    with pytest.raises(DomainValidationError):
        Settings(storage="sqlite")  # needs data_dir
    with pytest.raises(DomainValidationError):
        Settings(tenant_quotas={"t": {"unknown_dimension": 1}})
    with pytest.raises(DomainValidationError):
        Settings(tenant_quotas={"t": {"vcpu": -1}})
    with pytest.raises(ValueError):
        Settings(identity="oidc")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Settings(surprise=1)  # type: ignore[call-arg]


def test_settings_from_environment(tmp_path: Path) -> None:
    settings = Settings.from_env(
        {
            "CYBERRANGE_STORAGE": "sqlite",
            "CYBERRANGE_DATA_DIR": str(tmp_path),
            "CYBERRANGE_IDENTITY": "test_headers",
            "CYBERRANGE_JOB_EXECUTOR": "inline",
        }
    )
    assert settings.storage == "sqlite" and settings.data_dir == tmp_path
    assert settings.identity == "test_headers" and settings.job_executor == "inline"
    assert Settings.from_env({}) == Settings()
    with pytest.raises(ValueError):
        Settings.from_env({"CYBERRANGE_STORAGE": "oracle"})


def test_header_identity_builds_a_principal_or_fails_closed() -> None:
    provider = TestHeaderIdentityProvider()
    assert not provider.production_ready and isinstance(provider, IdentityProvider)
    principal = provider.authenticate(
        request_with(
            {
                "X-Test-Principal": "alice",
                "X-Test-Tenant": "t1",
                "X-Test-Roles": "trainer, evaluator",
                "X-Test-Projects": "p1,p2",
            }
        )
    )
    assert isinstance(principal, Principal)
    assert principal.roles == (Role.EVALUATOR, Role.TRAINER) and principal.projects == ("p1", "p2")
    for headers in (
        {},
        {"X-Test-Principal": "a", "X-Test-Tenant": "t"},
        {"X-Test-Principal": "a", "X-Test-Tenant": "t", "X-Test-Roles": "root"},
        {"X-Test-Principal": "a", "X-Test-Tenant": "t", "X-Test-Roles": " , "},
    ):
        with pytest.raises(UnauthenticatedError):
            provider.authenticate(request_with(headers))
    with pytest.raises(UnauthenticatedError):
        DenyAllIdentityProvider().authenticate(request_with({"X-Test-Principal": "a"}))


def test_a_custom_identity_provider_replaces_the_test_one(make_env: Any) -> None:
    class Fixed:
        name = "fixed"
        production_ready = True

        def authenticate(self, request: Request) -> Principal:
            if request.headers.get("authorization") != "Bearer s3cret":
                raise UnauthenticatedError("no")
            return Principal(id="svc", tenant=TENANT, roles=(Role.AUDITOR,))

        def openapi_security(self) -> dict[str, Any] | None:
            return {"Bearer": {"type": "http", "scheme": "bearer"}}

    env = make_env(identity_provider=Fixed())
    assert env.api.get("/audit", None).status_code == 401
    assert env.api.get("/audit", AUDITOR).status_code == 401  # test headers mean nothing now
    ok = env.api.get("/audit", None, headers={"Authorization": "Bearer s3cret"})
    assert ok.status_code == 200
    assert NON_PRODUCTION_HEADER.lower() not in ok.headers
    schema = env.api.client.get("/api/openapi.json").json()
    assert "Bearer" in schema["components"]["securitySchemes"]


def test_services_wire_every_package_and_close_cleanly(tmp_path: Path) -> None:
    services = build_services(
        Settings(job_executor="inline"),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    assert isinstance(services, Services)
    assert services.inventory.site_names == ("mock-1",)
    assert services.policy.ref.version and len(services.test_cases.latest()) > 10
    assert len(services.components.components()) > 5
    services.close()
    services.close()  # closing twice is harmless


def test_only_mock_sites_are_composed(tmp_path: Path) -> None:
    from cyberrange.inventory import sample_inventory_text

    path = tmp_path / "esxi.yaml"
    path.write_text(sample_inventory_text("esxi"), encoding="utf-8")
    with pytest.raises(DomainValidationError) as raised:
        build_services(Settings(inventory_file=path))
    assert raised.value.code == "unsupported_site_provider"


def test_create_app_accepts_prebuilt_services() -> None:
    services = build_services(
        Settings(identity="test_headers", job_executor="inline"),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    app = create_app(services=services)
    assert app.state.services is services
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        assert client.get("/api/v1/health").json() == {
            "status": "ok",
            "api_version": "v1",
            "policy_version": services.policy.ref.version,
        }


def test_health_needs_no_identity_and_reveals_nothing_else(api: Api) -> None:
    body = api.get("/health").json()
    assert set(body) == {"status", "api_version", "policy_version"}


def test_policy_view_is_for_governance_roles(api: Api) -> None:
    assert api.get("/policy", AUDITOR).json()["content_hash"].startswith("sha256:")
    assert api.get("/policy", TRAINER).status_code == 403


def test_audit_paging_and_filters(world: Any) -> None:
    api = world.api
    first = api.get("/audit", AUDITOR, params={"limit": 5}).json()
    assert first["count"] == 5 and first["next_after_sequence"] == first["items"][-1]["sequence"]
    second = api.get(
        "/audit", AUDITOR, params={"limit": 5, "after_sequence": first["next_after_sequence"]}
    ).json()
    assert second["items"][0]["sequence"] > first["items"][-1]["sequence"]
    run = api.get("/audit", AUDITOR, params={"subject_type": "run", "limit": 500}).json()
    assert run["items"] and {i["event"]["subject_type"] for i in run["items"]} == {"run"}
    mine = api.get("/audit", AUDITOR, params={"actor": TRAINER.id, "limit": 500}).json()
    assert mine["items"] and all(i["event"]["actor"] == TRAINER.id for i in mine["items"])
    assert api.get("/audit", AUDITOR, params={"limit": 100000}).json()["code"] == "limit_too_large"
    assert api.get("/audit", AUDITOR, params={"limit": 0}).status_code == 422
    assert api.get("/audit", AUTHOR).status_code == 403
    assert api.get("/audit", OTHER_ADMIN).json()["items"] == [] or all(
        i["event"]["tenant"] == "tenant-b" for i in api.get("/audit", OTHER_ADMIN).json()["items"]
    )


def test_audit_events_carry_no_secrets(world: Any) -> None:
    everything = world.api.get("/audit", AUDITOR, params={"limit": 500}).text
    assert "secret://" not in everything or "private" not in everything
    assert "PRIVATE KEY" not in everything
