"""T45 acceptance 4 and 1: every route is authorised, router discovery needs no registration.

`unprotected_routes` walks every registered route and reports the ones whose dependency tree
holds no authorising dependency and that are not explicitly public. The same function is shown
to fail on a route that has neither.
"""

from __future__ import annotations

import re
import sys
import textwrap
from collections.abc import Iterable
from pathlib import Path

import pytest
from fastapi import APIRouter, Depends
from fastapi.routing import APIRoute

from cyberrange.api import create_app
from cyberrange.api.app import API_PREFIX, PUBLIC_PATHS
from cyberrange.api.context import gate, get_principal, get_session, is_authorizing, public
from cyberrange.api.routers import RouterDiscoveryError, discover_routers

from .harness import API, SessionApp

ALLOWED_PUBLIC = frozenset(
    {
        ("GET", "/health"),
        ("POST", "/auth/sign-in"),
        ("POST", "/auth/accept-invitation"),
        ("POST", "/auth/complete-reset"),
    }
)
"""The only routes that may need no identity. Adding one is a reviewed change to this list."""


def _calls(dependant) -> Iterable:  # type: ignore[no-untyped-def]
    yield dependant.call
    for sub in dependant.dependencies:
        yield from _calls(sub)


def unprotected_routes(routers: Iterable[APIRouter], prefix: str = "") -> list[str]:
    bad: list[str] = []
    for router in routers:
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            calls = list(_calls(route.dependant))
            authorised = any(c is not None and is_authorizing(c) for c in calls)
            is_public = public in calls
            for method in sorted(route.methods or ()):
                key = (method, route.path)
                if is_public:
                    if key not in ALLOWED_PUBLIC:
                        bad.append(f"{method} {prefix}{route.path}: public but not allowed")
                elif not authorised:
                    bad.append(f"{method} {prefix}{route.path}: no authorisation dependency")
                elif authorised and is_public:
                    bad.append(f"{method} {prefix}{route.path}: both public and authorised")
    return bad


def test_every_registered_route_has_an_authorisation_dependency_or_is_allowed_public() -> None:
    routers = discover_routers()
    assert sum(len(r.routes) for r in routers) > 80  # the walk saw the real API
    assert unprotected_routes(routers) == []


def test_the_walk_fails_for_a_route_without_authorisation() -> None:
    open_router = APIRouter()

    @open_router.get("/oops")
    def oops() -> dict[str, str]:
        return {"leak": "yes"}

    @open_router.get("/sneaky-public")
    def sneaky(_p: None = Depends(public)) -> dict[str, str]:
        return {}

    protected = APIRouter()

    @protected.get("/fine")
    def fine(_g: object = Depends(gate)) -> dict[str, str]:
        return {}

    found = unprotected_routes([open_router, protected])
    assert any("/oops" in f and "no authorisation" in f for f in found)
    assert any("/sneaky-public" in f and "not allowed" in f for f in found)
    assert not any("/fine" in f for f in found)


def test_the_markers_are_on_the_real_dependencies() -> None:
    assert all(is_authorizing(d) for d in (get_principal, get_session, gate))
    assert not is_authorizing(public)


def test_the_documented_public_routes_are_exactly_the_allowed_ones() -> None:
    assert {p.removeprefix(API_PREFIX) for p in PUBLIC_PATHS} == {p for _, p in ALLOWED_PUBLIC}


def test_every_non_public_route_is_401_without_a_credential(sapp: SessionApp) -> None:
    checked = 0
    for router in discover_routers():
        for route in router.routes:
            if not isinstance(route, APIRoute) or route.path in {p for _, p in ALLOWED_PUBLIC}:
                continue
            path = re.sub(r"\{[^}]+\}", "x", route.path)
            for method in sorted(route.methods or ()):
                response = sapp.client.request(method, f"{API}{path}")
                assert response.status_code == 401, (method, path, response.status_code)
                assert response.json()["code"] == "unauthenticated"
                checked += 1
    assert checked > 80


# --------------------------------------------------------------------- router discovery


def test_a_router_module_is_served_without_editing_anything_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cyberrange.api.routers as package

    (tmp_path / "zz_demo_feature.py").write_text(
        textwrap.dedent(
            """
            from fastapi import APIRouter
            from cyberrange.api.context import GateDep

            router = APIRouter(tags=["demo"])

            @router.get("/zz-demo")
            def demo(g: GateDep) -> dict[str, str]:
                return {"served": "yes", "caller": g.principal.id}
            """
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(package, "__path__", [*package.__path__, str(tmp_path)])
    try:
        from fastapi.testclient import TestClient

        from cyberrange.api.testing import TestHeaderIdentityProvider

        app = create_app(identity_provider=TestHeaderIdentityProvider())
        with TestClient(app) as client:
            headers = {
                "X-Test-Principal": "demo-user",
                "X-Test-Tenant": "acme",
                "X-Test-Roles": "auditor",
            }
            served = client.get(f"{API}/zz-demo", headers=headers)
            assert served.status_code == 200 and served.json()["served"] == "yes"
            assert client.get(f"{API}/zz-demo").status_code == 401  # and it is authenticated
            assert f"{API}/zz-demo" in client.get("/api/openapi.json").json()["paths"]
    finally:
        sys.modules.pop("cyberrange.api.routers.zz_demo_feature", None)


def test_a_module_without_a_router_fails_closed_at_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cyberrange.api.routers as package

    (tmp_path / "zz_broken.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "_helper.py").write_text("x = 1\n", encoding="utf-8")  # helpers are skipped
    monkeypatch.setattr(package, "__path__", [*package.__path__, str(tmp_path)])
    try:
        with pytest.raises(RouterDiscoveryError):
            discover_routers()
    finally:
        sys.modules.pop("cyberrange.api.routers.zz_broken", None)
        sys.modules.pop("cyberrange.api.routers._helper", None)


def test_discovery_is_deterministic_and_finds_the_shipped_routers() -> None:
    first = discover_routers()
    assert first == discover_routers()
    paths = {r.path for router in first for r in router.routes if isinstance(r, APIRoute)}
    assert {"/health", "/auth/sign-in", "/users", "/reservations", "/poc/charters"} <= paths
