"""The role and assignment service against both stores (T48 criteria 2 to 7)."""

from __future__ import annotations

import pytest

from cyberrange.domain import (
    AuditOutcome,
    ConflictError,
    DomainValidationError,
    NotFoundError,
    PolicyDeniedError,
    Principal,
)
from cyberrange.rbac import (
    AssignmentScope,
    BuiltinRoleImmutableError,
    GrantEscalationError,
    RoleInUseError,
    RoleNotFoundError,
)

from .conftest import OTHER, TENANT, World

VIEW = ["catalog.view", "topology.view"]


def delegate(world: World, admin: Principal, name: str = "dee") -> Principal:
    """A tenant user holding a custom role that may manage and assign roles (and little else)."""
    world.service.create_role(
        admin,
        role="acme.delegate",
        description="manages roles",
        permissions=["role.view", "role.manage", "role.assign", "catalog.view", "topology.view"],
    )
    user = world.user(name)
    world.service.assign(admin, user_id=user.id, role="acme.delegate", scope=AssignmentScope.TENANT)
    return world.principal(user)


# ------------------------------------------------------------ criterion 2: built-in vs custom


def test_builtin_roles_cannot_be_defined_changed_or_deleted(world: World, admin: Principal) -> None:
    for call in (
        lambda: world.service.create_role(
            admin, role="viewer", description="", permissions=["catalog.view"]
        ),
        lambda: world.service.update_role(
            admin, role="tenant_admin", description="x", permissions=None
        ),
        lambda: world.service.delete_role(admin, role="platform_admin"),
    ):
        with pytest.raises(BuiltinRoleImmutableError) as info:
            call()
        assert info.value.code == "builtin_role_immutable"
    assert world.store.latest_roles() == ()


def test_a_custom_role_is_created_changed_versioned_and_deleted_only_when_unassigned(
    world: World, admin: Principal
) -> None:
    created = world.service.create_role(
        admin, role="acme.viewer", description="v1", permissions=["topology.view", "catalog.view"]
    )
    assert (created.version, created.permissions) == (1, ("catalog.view", "topology.view"))
    updated = world.service.update_role(
        admin, role="acme.viewer", description=None, permissions=["catalog.view"]
    )
    assert updated.version == 2 and updated.description == "v1"
    assert (
        world.service.update_role(  # no change: no new version
            admin, role="acme.viewer", description=None, permissions=["catalog.view"]
        )
        == updated
    )
    with pytest.raises(ConflictError) as info:
        world.service.update_role(
            admin, role="acme.viewer", description="x", permissions=None, expected_version=1
        )
    assert info.value.code == "version_conflict"
    versions = world.service.role_versions(admin, "acme.viewer")
    assert [v.version for v in versions] == [1, 2]

    user = world.user("val")
    assigned, new = world.service.assign(
        admin, user_id=user.id, role="acme.viewer", scope=AssignmentScope.TENANT
    )
    assert new
    with pytest.raises(RoleInUseError) as in_use:
        world.service.delete_role(admin, role="acme.viewer")
    assert in_use.value.code == "role_in_use"
    world.service.revoke(admin, assigned.id)
    world.service.delete_role(admin, role="acme.viewer")
    with pytest.raises(RoleNotFoundError):
        world.service.get_role(admin, "acme.viewer")
    recreated = world.service.create_role(
        admin, role="acme.viewer", description="", permissions=["catalog.view"]
    )
    assert recreated.version == 4  # history is kept: v1, v2, tombstone v3


def test_a_role_with_unknown_restricted_or_no_permissions_is_refused(
    world: World, admin: Principal
) -> None:
    for perms, code in (
        (["no.such.permission"], "unknown_permission"),
        (["run.approve"], "restricted_permission"),
        (["definition.approve"], "restricted_permission"),
        ([], "role_empty"),
    ):
        with pytest.raises(DomainValidationError) as info:
            world.service.create_role(admin, role="acme.bad", description="", permissions=perms)
        assert info.value.code == code
    with pytest.raises(DomainValidationError):
        world.service.create_role(admin, role="Not A Role", description="", permissions=VIEW)


# ------------------------------------------------------------------ criterion 3: scope


def test_a_role_assigned_in_one_tenant_grants_nothing_in_another(
    world: World, admin: Principal
) -> None:
    world.service.create_role(admin, role="acme.viewer", description="", permissions=VIEW)
    user = world.user("both", TENANT, OTHER)
    world.service.assign(admin, user_id=user.id, role="acme.viewer", scope=AssignmentScope.TENANT)
    assert world.source.roles_for(user, TENANT) == ("acme.viewer",)
    assert world.source.roles_for(user, OTHER) == ()
    other = Principal(id=user.id, tenant=OTHER, roles=("acme.viewer",))
    assert world.service.holds(world.principal(user), "catalog.view") is True
    assert world.service.holds(other, "catalog.view") is False  # the role does not resolve there
    assert world.source.resolve("acme.viewer", tenant=OTHER) is None


def test_a_platform_assignment_applies_in_every_tenant_of_the_user(
    world: World, admin: Principal
) -> None:
    world.service.create_role(
        admin, role="ops.viewer", description="", permissions=VIEW, platform=True
    )
    user = world.user("both", TENANT, OTHER)
    world.service.assign(admin, user_id=user.id, role="ops.viewer", scope=AssignmentScope.PLATFORM)
    assert world.source.roles_for(user, TENANT) == world.source.roles_for(user, OTHER)
    assert world.source.roles_for(user, TENANT) == ("ops.viewer",)
    assert world.source.roles_for(user, "initech") == ()  # not a member of that tenant


def test_cross_tenant_administration_needs_platform_scope(world: World, admin: Principal) -> None:
    dee = delegate(world, admin)
    victim = world.user("vic", TENANT, OTHER)
    for call in (
        lambda: world.service.assign(
            dee, user_id=victim.id, role="acme.delegate", scope=AssignmentScope.TENANT, tenant=OTHER
        ),
        lambda: world.service.assign(
            dee, user_id=victim.id, role="acme.delegate", scope=AssignmentScope.PLATFORM
        ),
        lambda: world.service.create_role(
            dee, role="acme.x", description="", permissions=["catalog.view"], platform=True
        ),
        lambda: world.service.list_assignments(dee, platform=True),
    ):
        with pytest.raises(PolicyDeniedError) as info:
            call()
        assert info.value.code == "platform_scope_required"
    # the platform administrator may do all of it
    given, _ = world.service.assign(
        admin, user_id=victim.id, role="viewer", scope=AssignmentScope.TENANT, tenant=OTHER
    )
    assert given.tenant == OTHER


def test_project_assignments_bind_membership_not_a_tenant_wide_role(
    world: World, admin: Principal
) -> None:
    user = world.user("pat")
    world.service.assign(
        admin,
        user_id=user.id,
        role="scenario_author",
        scope=AssignmentScope.PROJECT,
        project="proj-x",
    )
    assert world.source.projects_for(user, TENANT) == ("proj-x",)
    assert world.source.roles_for(user, TENANT) == ()  # fail closed: no tenant-wide role
    report = world.service.effective(admin, user.id)
    assert [a.project for a in report.project_assignments] == ["proj-x"]
    assert report.permissions == ()
    with pytest.raises(DomainValidationError):  # a project scope needs a project
        world.service.assign(admin, user_id=user.id, role="viewer", scope=AssignmentScope.PROJECT)


# --------------------------------------------------------- criterion 4: no escalation


def test_nobody_grants_a_permission_they_do_not_hold(world: World, admin: Principal) -> None:
    dee = delegate(world, admin)
    audited_before = len(world.audit.events)
    refusals = (
        # a role with a permission dee lacks
        lambda: world.service.create_role(
            dee, role="acme.big", description="", permissions=["catalog.view", "audit.view"]
        ),
        # a built-in role holding permissions dee lacks
        lambda: world.service.assign(
            dee,
            user_id=world.user("eve").id,
            role="scenario_author",
            scope=AssignmentScope.TENANT,
        ),
    )
    for call in refusals:
        with pytest.raises(GrantEscalationError) as info:
            call()
        assert info.value.code == "grant_exceeds_caller"
        assert info.value.details["permissions"]
    denied = [e for e in world.audit.events[audited_before:] if e.outcome is AuditOutcome.DENIED]
    assert len(denied) == 2 and all(e.actor == dee.id for e in denied)

    # what dee does hold can be granted, and a role can be changed down but not up
    world.service.create_role(dee, role="acme.small", description="", permissions=["catalog.view"])
    world.service.update_role(
        dee, role="acme.small", description="d", permissions=["topology.view"]
    )
    with pytest.raises(GrantEscalationError):
        world.service.update_role(
            dee, role="acme.small", description=None, permissions=["topology.view", "audit.view"]
        )
    # a role that dee cannot grow can still be shrunk by dee
    world.service.create_role(
        admin, role="acme.wide", description="", permissions=["catalog.view", "audit.view"]
    )
    shrunk = world.service.update_role(
        dee, role="acme.wide", description=None, permissions=["catalog.view"]
    )
    assert shrunk.permissions == ("catalog.view",)


def test_a_delegate_cannot_assign_itself_more_than_it_holds(world: World, admin: Principal) -> None:
    dee = delegate(world, admin)
    with pytest.raises(GrantEscalationError):
        world.service.assign(dee, user_id=dee.id, role="tenant_admin", scope=AssignmentScope.TENANT)


def test_platform_administration_is_never_an_assignment(world: World, admin: Principal) -> None:
    user = world.user("pam")
    with pytest.raises(ConflictError) as info:
        world.service.assign(
            admin, user_id=user.id, role="platform_admin", scope=AssignmentScope.PLATFORM
        )
    assert info.value.code == "platform_admin_by_flag"


def test_an_approver_role_is_not_assignable_by_someone_who_lacks_its_powers(
    world: World, admin: Principal
) -> None:
    user = world.user("sec")
    for role in ("security_approver", "range_operator", "tenant_admin"):
        with pytest.raises(GrantEscalationError):
            world.service.assign(admin, user_id=user.id, role=role, scope=AssignmentScope.TENANT)
    # a holder of the approver powers (and of role.assign) can pass them on
    holder = world.user("holder")
    world.seed(holder, "tenant_admin")
    world.seed(holder, "security_approver")
    given, new = world.service.assign(
        world.principal(holder),
        user_id=user.id,
        role="security_approver",
        scope=AssignmentScope.TENANT,
    )
    assert new and given.role == "security_approver"


def test_a_user_the_caller_cannot_see_is_the_same_404_as_an_unknown_one(
    world: World, admin: Principal
) -> None:
    dee = delegate(world, admin)
    elsewhere = world.user("far", OTHER)
    boss = world.user("boss2", TENANT, platform_admin=True)
    for user_id in (elsewhere.id, boss.id, "usr_nobody", "not-a-user"):
        with pytest.raises(NotFoundError) as info:
            world.service.assign(
                dee, user_id=user_id, role="acme.delegate", scope=AssignmentScope.TENANT
            )
        assert (info.value.code, info.value.message) == ("user_not_found", "user not found")
        with pytest.raises(NotFoundError):
            world.service.effective(dee, user_id)


# ------------------------------------------------------------------ criterion 5: explain


def test_the_effective_query_names_the_assignment_and_role_per_permission(
    world: World, admin: Principal
) -> None:
    world.service.create_role(
        admin, role="acme.viewer", description="", permissions=["catalog.view", "topology.view"]
    )
    user = world.user("eff")
    first, _ = world.service.assign(
        admin, user_id=user.id, role="acme.viewer", scope=AssignmentScope.TENANT
    )
    second, _ = world.service.assign(
        admin, user_id=user.id, role="viewer", scope=AssignmentScope.TENANT
    )
    report = world.service.effective(admin, user.id)
    by_permission = {p.permission: p for p in report.permissions}
    catalog = by_permission["catalog.view"]
    assert {(g.role, g.assignment_id) for g in catalog.grants} == {
        ("acme.viewer", first.id),
        ("viewer", second.id),
    }
    assert [(g.role, g.assignment_id) for g in by_permission["testcase.view"].grants] == [
        ("viewer", second.id)
    ]
    assert world.service.effective(admin, user.id) == report  # identical input, identical output
    # the platform administrator's flag is reported as its own source
    boss = world.service.effective(admin, admin.id)
    grant = boss.permissions[0].grants[0]
    assert (grant.role, grant.scope, grant.assignment_id) == (
        "platform_admin",
        "platform_admin_flag",
        None,
    )


def test_range_role_permissions_are_reported_as_conditional(world: World, admin: Principal) -> None:
    user = world.user("tra")
    world.seed(user, "trainee")
    report = world.service.effective(admin, user.id)
    by_permission = {p.permission: p for p in report.permissions}
    assert by_permission["range.view"].conditional is False
    assert by_permission["range.connect"].conditional is True


# ----------------------------------------------------- criterion 6: approver powers


def test_a_custom_role_never_approves_or_stands_in_for_an_approver(
    world: World, admin: Principal
) -> None:
    from pydantic import ValidationError

    from cyberrange.domain import FixedClock, RecordingAuditSink, SafetyClass, SequentialIdFactory
    from cyberrange.policy import (
        Action,
        Approval,
        ApprovalService,
        Effect,
        InMemoryApprovalStore,
        ResourceContext,
        permission_for,
    )
    from cyberrange.policy.catalog import restricted_permissions

    # a custom role with every permission the catalog lets a custom role hold
    grantable = sorted(p for p in world.service.held(admin) if p not in restricted_permissions())
    world.service.create_role(admin, role="acme.everything", description="", permissions=grantable)
    # ... can never include an approver-grade permission
    for restricted in sorted(restricted_permissions()):
        with pytest.raises(DomainValidationError) as info:
            world.service.create_role(
                admin, role=f"acme.r{len(restricted)}", description="", permissions=[restricted]
            )
        assert info.value.code == "restricted_permission"
    # the engine denies every approver-grade action to a holder of that role
    holder = Principal(id="usr_big", tenant=TENANT, roles=("acme.everything",))
    resource = ResourceContext(tenant=TENANT, resource_type="x", resource_id="x")
    approvals = [a for a in Action if permission_for(a) in restricted_permissions()]
    assert approvals
    for action in approvals:
        decision = world.engine.authorize(holder, action, resource, at=world.clock.now())
        assert decision.effect is Effect.DENY, action
    # an approval cannot be given in a custom role: not by the service, not by the model
    clock = FixedClock(world.clock.now())
    service = ApprovalService(
        store=InMemoryApprovalStore(),
        bundle=world.engine.bundle,
        clock=clock,
        ids=SequentialIdFactory(),
        audit=RecordingAuditSink(),
    )
    requester = Principal(id="usr_req", tenant=TENANT, roles=("trainer",))
    request = service.request(
        requester=requester,
        subject_type="run_manifest",
        subject_id="run_1",
        subject_hash="sha256:" + "1" * 64,
        correlation_id="cor_1",
        safety_class=SafetyClass.CONTROLLED_VALIDATION,
    )
    for role in request.required_roles:
        with pytest.raises(PolicyDeniedError) as info:
            service.approve(
                request.id, approver=holder, role=role, subject_hash=request.subject_hash
            )
        assert info.value.code == "approver_role_not_held"
    with pytest.raises(ValidationError):
        Approval(
            id="apr_1",
            request_id=request.id,
            tenant=TENANT,
            approver="usr_big",
            approver_role="acme.everything",
            subject_hash=request.subject_hash,
            decided_at=clock.now(),
            expires_at=clock.now(),
        )
    # prohibited content cannot even be put up for approval, whoever asks
    with pytest.raises(PolicyDeniedError):
        service.request(
            requester=holder,
            subject_type="run_manifest",
            subject_id="run_2",
            subject_hash="sha256:" + "2" * 64,
            correlation_id="cor_2",
            safety_class=SafetyClass.PROHIBITED,
        )


# ------------------------------------------------------------------ criterion 7: audit


def test_every_change_is_audited_with_actor_target_and_role_hashes(
    world: World, admin: Principal
) -> None:
    created = world.service.create_role(
        admin, role="acme.viewer", description="", permissions=["catalog.view"]
    )
    updated = world.service.update_role(
        admin, role="acme.viewer", description=None, permissions=["catalog.view", "topology.view"]
    )
    user = world.user("aud")
    assignment, _ = world.service.assign(
        admin, user_id=user.id, role="acme.viewer", scope=AssignmentScope.TENANT
    )
    world.service.revoke(admin, assignment.id)
    world.service.delete_role(admin, role="acme.viewer")
    events = {e.action: e for e in world.audit.events if e.action.startswith("rbac.")}
    assert list(events) == [
        "rbac.role_create",
        "rbac.role_update",
        "rbac.assignment_create",
        "rbac.assignment_revoke",
        "rbac.role_delete",
    ]
    assert all(e.actor == admin.id and e.outcome is AuditOutcome.SUCCESS for e in events.values())
    create, update = events["rbac.role_create"], events["rbac.role_update"]
    assert (create.subject_id, create.details["hash_before"]) == ("acme.viewer", None)
    assert create.details["hash_after"] == created.content_hash
    assert update.details["hash_before"] == created.content_hash
    assert update.details["hash_after"] == updated.content_hash != created.content_hash
    assert update.details["assignees"] == 0 and list(update.details["permissions_added"]) == [
        "topology.view"
    ]
    grant = events["rbac.assignment_create"]
    assert grant.subject_id == assignment.id and grant.details["user_id"] == user.id
    assert grant.details["role_hash"] == updated.content_hash
    assert events["rbac.assignment_revoke"].details["role_hash"] == updated.content_hash
    assert events["rbac.role_delete"].details["hash_before"] == updated.content_hash


def test_a_revoked_assignment_stops_granting_on_the_next_lookup(
    world: World, admin: Principal
) -> None:
    world.service.create_role(
        admin, role="acme.viewer", description="", permissions=["catalog.view"]
    )
    user = world.user("rev")
    assignment, _ = world.service.assign(
        admin, user_id=user.id, role="acme.viewer", scope=AssignmentScope.TENANT
    )
    assert world.service.holds(world.principal(user), "catalog.view")
    world.service.revoke(admin, assignment.id)
    assert world.source.roles_for(user, TENANT) == ()
    # a revoked assignment is gone for the revoker too, and cannot be revoked twice
    with pytest.raises(NotFoundError):
        world.service.revoke(admin, assignment.id)


def test_repeating_an_active_binding_returns_the_same_assignment(
    world: World, admin: Principal
) -> None:
    user = world.user("dup")
    first, new = world.service.assign(
        admin, user_id=user.id, role="viewer", scope=AssignmentScope.TENANT
    )
    again, new_again = world.service.assign(
        admin, user_id=user.id, role="viewer", scope=AssignmentScope.TENANT
    )
    assert (new, new_again, again) == (True, False, first)
    assert len(world.store.assignments()) == 1
    assignment_events = [e for e in world.audit.events if e.action == "rbac.assignment_create"]
    assert len(assignment_events) == 1


def test_tenant_roles_of_two_tenants_may_share_a_name_and_never_cross(
    world: World, admin: Principal
) -> None:
    world.service.create_role(admin, role="ops.lead", description="a", permissions=["catalog.view"])
    in_other = Principal(id=admin.id, tenant=OTHER, roles=admin.roles)
    world.service.create_role(
        in_other, role="ops.lead", description="b", permissions=["topology.view"]
    )
    assert world.source.resolve("ops.lead", tenant=TENANT).permissions == ("catalog.view",)  # type: ignore[union-attr]
    assert world.source.resolve("ops.lead", tenant=OTHER).permissions == ("topology.view",)  # type: ignore[union-attr]
    assert world.service.get_role(admin, "ops.lead").tenant == TENANT
    # a platform-wide role may not be shadowed by a tenant's role of that name either
    with pytest.raises(ConflictError) as clash:
        world.service.create_role(
            admin, role="ops.lead", description="", permissions=["catalog.view"], platform=True
        )
    assert clash.value.code == "role_exists"
    # a tenant role may not shadow a platform-wide one
    world.service.create_role(
        admin, role="shared.role", description="", permissions=["catalog.view"], platform=True
    )
    with pytest.raises(ConflictError) as info:
        world.service.create_role(
            admin, role="shared.role", description="", permissions=["catalog.view"]
        )
    assert info.value.code == "role_exists"


def test_a_self_assigned_custom_role_with_range_access_permissions_grants_nothing_outside_a_window(
    world: World, admin: Principal
) -> None:
    from datetime import timedelta

    from cyberrange.domain import DEFAULT_EPOCH, Reservation, TimeWindow
    from cyberrange.policy import Action, Effect, ResourceContext

    dee = delegate(world, admin)
    access = ["range.connect", "range.reset", "run.create", "run.start", "access.request"]
    world.service.create_role(dee, role="acme.access", description="", permissions=access)
    world.service.assign(dee, user_id=dee.id, role="acme.access", scope=AssignmentScope.TENANT)
    holder = world.principal(world.people["dee"])
    assert "acme.access" in holder.roles
    at = world.clock.now()
    past = Reservation.parse(
        {
            "id": "res_1",
            "tenant": TENANT,
            "owner": "someone-else",
            "window": TimeWindow(
                start=DEFAULT_EPOCH - timedelta(hours=9), end=DEFAULT_EPOCH - timedelta(hours=1)
            ),
            "correlation_id": "cor_1",
            "created_at": DEFAULT_EPOCH,
        }
    )
    none = ResourceContext(tenant=TENANT, resource_type="range", resource_id="rng_1")
    expired = ResourceContext(
        tenant=TENANT, resource_type="range", resource_id="rng_1", reservation=past
    )
    actions = (
        Action.RANGE_CONNECT,
        Action.RANGE_RESET,
        Action.RUN_CREATE,
        Action.RUN_START,
        Action.ACCESS_REQUEST,
    )
    for action in actions:
        for resource in (none, expired):
            decision = world.engine.authorize(holder, action, resource, at=at)
            assert decision.effect is Effect.DENY, (action, resource.reservation)
