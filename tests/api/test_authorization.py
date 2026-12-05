"""Acceptance 2: 401 without identity, 403 for the wrong role, 404 across tenants."""

from __future__ import annotations

import re
from typing import Any

import pytest

from cyberrange.api import Settings

from .conftest import (
    AUTHOR,
    OTHER_ADMIN,
    OTHER_TENANT,
    TENANT,
    TRAINEE,
    TRAINER,
    Who,
    World,
)
from .routes_table import PUBLIC_PATHS, ROUTES, Route


def _send(w: World, route: Route, who: Who | None, *, path: str | None = None) -> Any:
    body = route.body(w) if route.body else None
    params = route.params(w) if route.params else None
    return w.api.call(
        route.method,
        path or route.target(w),
        who,
        json=body,
        params=params,
    )


def test_table_covers_every_route_in_the_openapi_document(world: World) -> None:
    """The sweeps below are only as good as their table: it must list every route."""
    schema = world.api.client.get("/api/openapi.json").json()
    documented = {
        (method.upper(), path.removeprefix("/api/v1"))
        for path, item in schema["paths"].items()
        for method in item
    }

    def normalise(path: str) -> str:
        return re.sub(r"\{[a-z_]+\}", "{}", path)

    tabled = {(r.method, normalise(r.path)) for r in ROUTES}
    in_doc = {
        (m, normalise(p))
        for m, p in documented
        if p not in PUBLIC_PATHS
        and not p.startswith(("/poc/", "/auth/", "/users"))  # /poc: test_poc_api.py;
        # /auth and /users: tests/api/identity (they authenticate by real sessions)
    }
    # concrete ids in the table (inline-dut, tcs_...) stand for the template parameters
    concrete = {(m, re.sub(r"\{\}", "X", p)) for m, p in in_doc}
    tabled_x = {
        (m, re.sub(r"/(inline-dut|tcs_ipsBaselineHttp)\b", "/X", p).replace("{}", "X"))
        for m, p in tabled
    }
    assert concrete == tabled_x


def test_every_route_but_health_rejects_a_missing_identity(world: World) -> None:
    for route in ROUTES:
        response = _send(world, route, None)
        assert response.status_code == 401, (route.method, route.path, response.text)
        body = response.json()
        assert body["code"] == "unauthenticated" and body["status"] == 401
        assert response.headers["content-type"].startswith("application/problem+json")
    assert world.api.get("/health").status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {"X-Test-Principal": "p", "X-Test-Tenant": TENANT},  # no roles
        {"X-Test-Principal": "p", "X-Test-Tenant": TENANT, "X-Test-Roles": "superuser"},
        {"X-Test-Principal": "p", "X-Test-Tenant": TENANT, "X-Test-Roles": ""},
        {"X-Test-Principal": "bad id!", "X-Test-Tenant": TENANT, "X-Test-Roles": "trainer"},
        {"X-Test-Principal": "p", "X-Test-Roles": "trainer"},  # no tenant
        {"X-Test-Tenant": TENANT, "X-Test-Roles": "trainer"},  # no principal
    ],
)
def test_malformed_identity_is_401_and_never_echoed(world: World, headers: dict[str, str]) -> None:
    response = world.api.get("/catalog/templates", headers=headers)
    assert response.status_code == 401
    assert "superuser" not in response.text and "bad id" not in response.text


def test_default_settings_authenticate_nobody() -> None:
    from fastapi.testclient import TestClient

    from cyberrange.api import create_app

    # no identity_provider argument: sessions only, and headers mean nothing (fail closed)
    with TestClient(create_app(Settings())) as client:
        response = client.get(
            "/api/v1/catalog/templates",
            headers={
                "X-Test-Principal": "a",
                "X-Test-Tenant": TENANT,
                "X-Test-Roles": "tenant_admin",
            },
        )
        assert response.status_code == 401
        assert "x-cyberrange-identity" not in response.headers


def test_test_identity_responses_are_marked_non_production(world: World) -> None:
    response = world.api.get("/health")
    assert "NON-PRODUCTION" in response.headers["x-cyberrange-identity"]


def test_a_principal_without_the_role_is_forbidden_on_every_route(world: World) -> None:
    """A tenant member with no role that grants anything is 403 everywhere (never 200)."""
    for route in ROUTES:
        if route.filtered_list:
            continue
        response = _send(world, route, TRAINEE)
        body = response.json()
        if route.view_gated:  # invariant 16: the answer a missing instance gets
            assert response.status_code == 404, (route.method, route.path, response.text)
            assert body["code"] == "instance_not_found" and body["details"] == {}
            continue
        assert response.status_code == 403, (route.method, route.path, response.text)
        assert body["code"] == "policy_denied" and body["status"] == 403
        assert body["details"]["rule_ids"]


def test_lists_show_a_member_only_what_policy_allows(world: World) -> None:
    for path in ("/reservations", "/ranges", "/runs"):
        response = world.api.get(path, TRAINEE)
        assert response.status_code == 200 and response.json()["items"] == []
    owner = world.api.get("/reservations", TRAINER).json()
    assert {r["id"] for r in owner["items"]} >= {world.ids["reservation"]}


def test_denials_are_audited(world: World) -> None:
    world.api.get("/policy", TRAINEE)
    events = world.services.audit.query(
        tenant=TENANT, actor=TRAINEE.id, action="policy.authorization"
    )
    assert events and events[-1].event.outcome.value == "denied"
    assert events[-1].event.details["rule_ids"]


def test_other_tenants_resources_are_not_found_on_every_route(world: World) -> None:
    """A tenant administrator of tenant-b, holding every oversight role, gets 404 for each
    resource of tenant-a: never 403, never data."""
    for route in ROUTES:
        if not route.resource:
            continue
        response = _send(world, route, OTHER_ADMIN)
        assert response.status_code == 404, (route.method, route.path, response.text)
        body = response.json()
        assert body["code"].endswith("_not_found") and body["details"] == {}


def test_a_foreign_resource_looks_exactly_like_a_missing_one(world: World) -> None:
    pairs = {
        "/revisions/{}": ("rev_000001", "rev_999999"),
        "/reservations/{}": ("res_000001", "res_999999"),
        "/ranges/{}": ("rng_000001", "rng_999999"),
        "/runs/{}": ("run_000001", "run_999999"),
        "/jobs/{}": (world.ids["job"], "op_999999"),
        "/access-grants/{}/config": (world.ids["grant"], "grt_999999"),
    }
    for template, (real, absent) in pairs.items():
        foreign = world.api.get(template.format(real), OTHER_ADMIN)
        missing = world.api.get(template.format(absent), OTHER_ADMIN)
        assert foreign.status_code == missing.status_code == 404
        normalised = foreign.text.replace(real, "ID").replace(foreign.json()["instance"], "I")
        other = missing.text.replace(absent, "ID").replace(missing.json()["instance"], "I")
        assert normalised == other, template


def test_cross_tenant_probes_are_audited_without_leaking(world: World) -> None:
    world.api.get(f"/reservations/{world.ids['reservation']}", OTHER_ADMIN)
    probes = world.services.audit.query(tenant=OTHER_TENANT, action="api.cross_tenant_access")
    assert probes and probes[-1].event.actor == OTHER_ADMIN.id
    # the owner tenant's trail does not learn the prober's identity or tenant
    assert not world.services.audit.query(tenant=TENANT, action="api.cross_tenant_access")


def test_a_tenant_never_sees_another_tenants_audit_events(world: World) -> None:
    mine = world.api.get("/audit", OTHER_ADMIN, params={"limit": 500}).json()
    assert all(i["event"]["tenant"] == OTHER_TENANT for i in mine["items"])
    # a tenant filter in the query string is not a parameter at all: refused, never obeyed
    forced = world.api.get("/audit", OTHER_ADMIN, params={"tenant": TENANT, "limit": 500})
    assert forced.status_code == 422 and forced.json()["code"] == "unknown_parameter"
    for item in mine["items"]:
        assert world.ids["reservation"] not in str(item)


def test_a_topology_document_for_another_tenant_is_refused(world: World) -> None:
    document = dict(world.document, tenant=OTHER_TENANT)
    response = world.api.post("/topologies", AUTHOR, {"topology": document})
    assert response.status_code == 403 and response.json()["code"] == "tenant_mismatch"
