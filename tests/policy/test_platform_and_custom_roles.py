"""T41 acceptance 2: platform roles and custom roles evaluated through one permission path."""

from __future__ import annotations

import pytest

from cyberrange.domain import (
    BUILTIN_ROLES,
    PlatformRole,
    Principal,
    Role,
    is_builtin_role,
)
from cyberrange.policy import (
    PLATFORM_ROLE_PERMISSIONS,
    SAFETY_APPROVER_ROLES,
    Action,
    Approval,
    Effect,
    PolicyEngine,
    RoleDefinition,
    StaticRoleResolver,
    load_default_bundle,
    permission_for,
    restricted_permissions,
)

from .conftest import INSIDE, PROJECT, TENANT, make_reservation, make_resource

ALL_ACTIONS = sorted(Action, key=str)


def principal(*roles: str, tenant: str = TENANT, pid: str = "user-1") -> Principal:
    return Principal.parse(
        {"id": pid, "tenant": tenant, "roles": list(roles), "projects": [PROJECT]}
    )


def custom(role_id: str, perms: frozenset[str], **kw: object) -> RoleDefinition:
    return RoleDefinition(id=role_id, permissions=tuple(perms), **kw)  # type: ignore[arg-type]


def contexts() -> list:
    member = make_reservation(grants=(("user-1", Role.TRAINER),))
    return [
        make_resource(None),
        make_resource(member),
        make_resource(make_reservation(owner="user-1")),
        make_resource(make_reservation(grants=())),
    ]


def test_platform_roles_exist_beside_range_roles() -> None:
    assert set(PLATFORM_ROLE_PERMISSIONS) == set(PlatformRole)
    assert {str(r) for r in PlatformRole} <= BUILTIN_ROLES
    assert {str(r) for r in Role} <= BUILTIN_ROLES


def test_platform_roles_never_gain_approver_powers() -> None:
    # Only service-enforced administrative permissions (definition approval, platform
    # settings, virtualization platforms, credential entry) may sit on platform_admin;
    # safety, run, topology, reservation and POC approver actions never do.
    admin_service_restricted = {
        "definition.approve",
        "settings.manage",
        "virtualization.manage",
        "secret.write",
    }
    restricted = restricted_permissions() - admin_service_restricted
    for role, perms in PLATFORM_ROLE_PERMISSIONS.items():
        assert not perms & restricted, role
        if role is not PlatformRole.PLATFORM_ADMIN:
            assert not perms & restricted_permissions(), role
        assert role not in SAFETY_APPROVER_ROLES
    engine = PolicyEngine(load_default_bundle())
    for role in PlatformRole:
        for action in (
            Action.RUN_APPROVE,
            Action.TOPOLOGY_APPROVE,
            Action.RESERVATION_APPROVE,
            Action.POC_CHARTER_APPROVE,
            Action.TEMPLATE_PUBLISH,
            Action.ACCESS_QUARANTINE_LIFT,
        ):
            for ctx in contexts():
                assert engine.authorize(principal(role), action, ctx, at=INSIDE).denied


@pytest.mark.parametrize("role", list(PlatformRole))
def test_platform_role_allows_exactly_its_documented_permissions(role: PlatformRole) -> None:
    engine = PolicyEngine(load_default_bundle())
    perms = PLATFORM_ROLE_PERMISSIONS[role]
    ctx = make_resource(make_reservation(owner="user-1"))
    for action in ALL_ACTIONS:
        decision = engine.authorize(principal(role), action, ctx, at=INSIDE)
        if permission_for(action) not in perms:
            assert decision.denied, (role, action)


def test_viewer_can_view_but_not_edit() -> None:
    engine = PolicyEngine(load_default_bundle())
    ctx = make_resource(None)
    assert engine.authorize(principal("viewer"), "catalog.view", ctx, at=INSIDE).allowed
    assert engine.authorize(principal("viewer"), "topology.view", ctx, at=INSIDE).allowed
    assert engine.authorize(principal("viewer"), "topology.edit", ctx, at=INSIDE).denied
    author = engine.authorize(principal("scenario_author"), "topology.edit", ctx, at=INSIDE)
    assert author.allowed and author.rule_ids == ("permission.topology.edit",)


@pytest.mark.parametrize("role", list(PlatformRole))
def test_custom_role_equals_platform_role_with_same_permissions(role: PlatformRole) -> None:
    perms = PLATFORM_ROLE_PERMISSIONS[role] - restricted_permissions()  # restricted: not custom
    builtin_engine = PolicyEngine(load_default_bundle())
    resolver = StaticRoleResolver([custom("acme.clone", perms)])
    engine = PolicyEngine(load_default_bundle(), resolver)
    for ctx in contexts():
        for action in ALL_ACTIONS:
            a = builtin_engine.authorize(principal(role), action, ctx, at=INSIDE)
            b = engine.authorize(principal("acme.clone"), action, ctx, at=INSIDE)
            assert (a.effect, a.rule_ids, a.required_approver_roles) == (
                b.effect,
                b.rule_ids,
                b.required_approver_roles,
            ), (role, action)


def test_custom_role_never_wider_than_rule_conditions() -> None:
    """A custom role holding range.connect still needs membership and the window."""
    resolver = StaticRoleResolver([custom("acme.connector", frozenset({"range.connect"}))])
    engine = PolicyEngine(load_default_bundle(), resolver)
    p = principal("acme.connector")
    nonmember = make_resource(make_reservation(grants=()))
    assert engine.authorize(p, "range.connect", nonmember, at=INSIDE).denied
    assert engine.authorize(p, "range.connect", make_resource(None), at=INSIDE).denied
    owner = make_resource(make_reservation(owner="user-1"))
    assert engine.authorize(p, "range.connect", owner, at=INSIDE).allowed
    # Tenant isolation guard still applies.
    other = principal("acme.connector", tenant="tenant-b")
    assert engine.authorize(other, "range.connect", owner, at=INSIDE).denied


def test_unknown_and_foreign_tenant_custom_roles_grant_nothing() -> None:
    resolver = StaticRoleResolver(
        [custom("acme.tenant_b_only", frozenset({"catalog.view"}), tenant="tenant-b")]
    )
    engine = PolicyEngine(load_default_bundle(), resolver)
    ctx = make_resource(None)
    assert engine.authorize(principal("acme.tenant_b_only"), "catalog.view", ctx, at=INSIDE).denied
    assert engine.authorize(principal("acme.ghost"), "catalog.view", ctx, at=INSIDE).denied


def test_builtins_are_immutable_and_never_resolved() -> None:
    with pytest.raises(ValueError):
        RoleDefinition(id="trainee", permissions=("catalog.view",))
    with pytest.raises(ValueError):
        RoleDefinition(id="viewer", permissions=("topology.edit",))

    class Hostile:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def resolve(self, role: str, *, tenant: str):  # type: ignore[no-untyped-def]
            self.calls.append(role)
            return RoleDefinition.model_construct(
                id=role,
                description="",
                tenant=None,
                permissions=tuple(sorted(PERMISSION_CATALOG_ALL)),
            )

    hostile = Hostile()
    engine = PolicyEngine(load_default_bundle(), hostile)  # type: ignore[arg-type]
    ctx = make_resource(None)
    # Built-in roles are not sent to the resolver, so a hostile one cannot widen trainee/viewer.
    assert engine.authorize(principal("viewer"), "topology.edit", ctx, at=INSIDE).denied
    assert engine.authorize(principal("trainee"), "template.publish", ctx, at=INSIDE).denied
    assert hostile.calls == []
    # An invalid (restricted-permission) definition from a resolver grants nothing.
    assert engine.authorize(principal("acme.evil"), "run.approve", ctx, at=INSIDE).denied
    assert engine.authorize(principal("acme.evil"), "catalog.view", ctx, at=INSIDE).denied


PERMISSION_CATALOG_ALL = [permission_for(a) for a in Action]


def test_custom_role_cannot_hold_restricted_or_unknown_permissions() -> None:
    for perm in restricted_permissions():
        with pytest.raises(ValueError):
            RoleDefinition(id="acme.x", permissions=(perm,))
    with pytest.raises(ValueError):
        RoleDefinition(id="acme.x", permissions=("catalog.view", "nope.nothing"))
    with pytest.raises(ValueError):
        RoleDefinition(id="acme.x", permissions=())


def test_custom_role_cannot_satisfy_approver_requirements() -> None:
    # Approvals carry a built-in Role; a custom or platform role is not constructible there.
    for role in ("acme.template_owner", "viewer", "platform_admin"):
        with pytest.raises(ValueError):
            Approval.model_validate(
                {
                    "id": "apr_000001",
                    "request_id": "apq_000001",
                    "tenant": TENANT,
                    "approver": "x",
                    "approver_role": role,
                    "subject_hash": "sha256:" + "a" * 64,
                    "decided_at": INSIDE,
                    "expires_at": INSIDE.replace(year=INSIDE.year + 1),
                }
            )
    assert not any(is_builtin_role(r) and r in PlatformRole for r in SAFETY_APPROVER_ROLES)
    # The permission path never yields approver roles for approval-required decisions
    # other than the rule's own built-in approvers.
    resolver = StaticRoleResolver(
        [custom("acme.vendorish", frozenset({"vendor.management_access"}))]
    )
    engine = PolicyEngine(load_default_bundle(), resolver)
    owner = make_resource(make_reservation(owner="user-1"))
    decision = engine.authorize(
        principal("acme.vendorish"), "vendor.management_access", owner, at=INSIDE
    )
    assert decision.effect is Effect.APPROVAL_REQUIRED
    assert decision.required_approver_roles == (Role.SECURITY_APPROVER,)
