"""T48 criteria 1 and 6 at the permission level: the catalog is exactly what is referenced, and
what a role grants is computed from the bundle."""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import APIRouter, Depends
from fastapi.routing import APIRoute

from cyberrange.api.routers import discover_routers
from cyberrange.catalog.registry import PERMISSION_APPROVE, PERMISSION_MANAGE
from cyberrange.domain import PlatformRole, Role
from cyberrange.policy import PERMISSION_CATALOG, PolicyEngine, permission_for
from cyberrange.policy.actions import RANGE_ACCESS_ACTIONS
from cyberrange.policy.catalog import (
    SECRET_WRITE,
    VIRTUALIZATION_MANAGE,
    VIRTUALIZATION_VIEW,
)
from cyberrange.rbac import (
    ACCESS_PERMISSIONS,
    builtin_grants,
    required_permission,
    requires_permission,
    unheld,
)

BUNDLE = PolicyEngine.default().bundle


def _calls(dependant) -> Iterable:  # type: ignore[no-untyped-def]
    yield dependant.call
    for sub in dependant.dependencies:
        yield from _calls(sub)


def route_permissions(routers: Iterable[APIRouter]) -> dict[str, set[str]]:
    """Route -> catalog permissions its dependencies require."""
    found: dict[str, set[str]] = {}
    for router in routers:
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue
            needed = {p for c in _calls(route.dependant) if c and (p := required_permission(c))}
            for method in sorted(route.methods or ()):
                found[f"{method} {route.path}"] = needed
    return found


def test_the_catalog_lists_every_referenced_permission_and_nothing_else() -> None:
    from_bundle = {permission_for(a) for rule in BUNDLE.authorization for a in rule.actions}
    from_routes = {p for needed in route_permissions(discover_routers()).values() for p in needed}
    from_registry = {PERMISSION_MANAGE, PERMISSION_APPROVE}  # enforced by the definition registry
    # Forward-declared by T70 (A4.8) so T72 (/secrets) and T75 (/virtualization) do not edit
    # policy/catalog.py; T70's own settings.view and settings.manage come through from_routes.
    from_revision3_forward = {VIRTUALIZATION_VIEW, VIRTUALIZATION_MANAGE, SECRET_WRITE}
    referenced = from_bundle | from_routes | from_registry | from_revision3_forward
    service_enforced = {p for p, spec in PERMISSION_CATALOG.items() if spec.action is None}
    assert set(PERMISSION_CATALOG) == referenced
    assert service_enforced == referenced - from_bundle
    assert all(spec.description.strip() and spec.area for spec in PERMISSION_CATALOG.values())


def test_no_registered_route_requires_a_permission_the_catalog_lacks() -> None:
    needs = route_permissions(discover_routers())
    marked = {route: p for route, p in needs.items() if p}
    assert len(marked) >= 14  # the rbac routes and the user administration routes
    assert {p for ps in marked.values() for p in ps} <= set(PERMISSION_CATALOG)
    # every rbac route declares its permission (the caller's own view is a session route
    # under /auth, like /auth/me)
    assert [r for r, p in needs.items() if "/rbac" in r and not p] == []
    assert needs["GET /auth/me/effective-permissions"] == set()
    assert {p for r, ps in marked.items() if "/users" in r and "/rbac" not in r for p in ps} == {
        "user.manage"
    }


def test_the_walk_fails_for_a_route_requiring_an_unknown_permission() -> None:
    def dep() -> None:
        return None

    requires_permission(dep, "ghost.permission")
    router = APIRouter()

    @router.get("/ghost")
    def ghost(_: None = Depends(dep)) -> dict[str, str]:
        return {}

    needed = {p for ps in route_permissions([router]).values() for p in ps}
    assert needed == {"ghost.permission"}
    assert not needed <= set(PERMISSION_CATALOG)


def test_platform_roles_hold_exactly_their_catalog_permissions() -> None:
    for role in PlatformRole:
        grants = builtin_grants(role.value, BUNDLE)
        assert grants is not None and grants.conditional == frozenset()
    admin = builtin_grants("platform_admin", BUNDLE)
    assert admin is not None
    assert {"user.manage", "role.view", "role.manage", "role.assign"} <= admin.permissions


def test_range_roles_are_derived_from_the_bundle_with_access_permissions_conditional() -> None:
    trainee = builtin_grants("trainee", BUNDLE)
    assert trainee is not None
    assert trainee.permissions == {"range.view", "reservation.view", "run.view"}
    assert "range.connect" in trainee.conditional
    assert {permission_for(a) for a in RANGE_ACCESS_ACTIONS} == ACCESS_PERMISSIONS
    admin = builtin_grants(Role.TENANT_ADMIN.value, BUNDLE)
    assert admin is not None and {"user.manage", "role.assign", "role.view"} <= admin.permissions
    assert builtin_grants("acme.custom", BUNDLE) is None


def test_unheld_ignores_conditional_access_permissions() -> None:
    held = frozenset({"catalog.view"})
    assert unheld(["catalog.view", "audit.view", "range.connect"], held) == ("audit.view",)
