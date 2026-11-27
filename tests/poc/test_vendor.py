"""Acceptance 5: a vendor operator's access request for the generator, the control plane or
another tenant's resources is denied; management-zone access is time-bound."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.domain import (
    AuditOutcome,
    ControlClass,
    DomainValidationError,
    Plane,
    Principal,
    Role,
)
from cyberrange.poc import (
    CharterNotFoundError,
    VendorAccessDeniedError,
    VendorGrantStatus,
    VendorTargetRef,
    management_boundary,
    scope_violations,
)

from ._world import (
    CREATOR,
    NETWORK,
    OPERATOR,
    RESERVATION,
    SECURITY,
    TENANT,
    VENDOR,
    make_charter,
    management_topology,
    reservation_for,
    runs_fixtures,
)

IPS = ControlClass.IPS


def dut() -> VendorTargetRef:
    return VendorTargetRef(tenant=TENANT, node="dut")


def setup(world, *, shared: bool = False, **charter_overrides):
    revision = runs_fixtures.approved(management_topology(shared_with_generator=shared))
    charter = make_charter(IPS, topology=revision, **charter_overrides)
    world.open_session(IPS, charter=charter, revision=revision)
    return revision, reservation_for(members=(VENDOR,))


def ask(world, revision, reservation, targets, seconds=1800, principal=VENDOR):
    return world.vendor.request_access(
        principal=principal,
        reservation=reservation,
        revision=revision,
        targets=targets,
        duration_seconds=seconds,
    )


def approved_active(world, revision, reservation, seconds=1800):
    grant = ask(world, revision, reservation, [dut()], seconds)
    world.vendor.approve(grant.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    return world.vendor.activate(grant.id, actor=OPERATOR)


def denied_codes(world) -> list[str]:
    return [
        e.details.get("reason_code", "")
        for e in world.events()
        if e.action.startswith("vendor.access") and e.outcome is AuditOutcome.DENIED
    ]


# ---- the happy path: JIT, approved, activated, time-bound -----------------------------


def test_jit_access_to_the_dut_management_port_in_a_separate_boundary(world) -> None:
    revision, reservation = setup(world)
    grant = ask(world, revision, reservation, [dut()])
    assert grant.status is VendorGrantStatus.REQUESTED and grant.zone is Plane.MANAGEMENT
    assert grant.targets == ("dut",)
    assert grant.boundary_nodes == ("dut", "oob-dut")  # no generator, sink or control plane
    # nothing works before approval and activation
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(grant.id, "dut", actor=VENDOR)
    assert err.value.code == "vendor_access_not_active"
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.activate(grant.id, actor=OPERATOR)
    assert err.value.code == "vendor_access_not_approved"

    world.vendor.approve(grant.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    active = world.vendor.activate(grant.id, actor=OPERATOR)
    assert active.status is VendorGrantStatus.ACTIVE
    assert active.expires_at == world.clock.now() + timedelta(seconds=1800)
    assert world.vendor.activate(grant.id, actor=OPERATOR) == active  # idempotent
    assert world.vendor.check(grant.id, "dut", actor=VENDOR).id == grant.id
    assert world.vendor.get(grant.id, tenant=TENANT) == active


def test_the_requester_cannot_approve_and_only_the_security_approver_can(world) -> None:
    revision, reservation = setup(world)
    grant = ask(world, revision, reservation, [dut()])
    with pytest.raises(Exception) as err:
        world.vendor.approve(grant.id, approver=VENDOR, role=Role.SECURITY_APPROVER)
    assert err.value.code in {"approver_role_not_held", "self_approval_forbidden"}
    with pytest.raises(Exception) as err:
        world.vendor.approve(grant.id, approver=NETWORK, role=Role.NETWORK_APPROVER)
    assert err.value.code == "approver_role_not_required"
    with pytest.raises(VendorAccessDeniedError):
        world.vendor.activate(grant.id, actor=OPERATOR)


def test_access_expires_and_is_denied_afterwards(world) -> None:
    revision, reservation = setup(world)
    grant = approved_active(world, revision, reservation, 600)
    world.clock.advance(599)
    assert world.vendor.check(grant.id, "dut", actor=VENDOR)
    world.clock.advance(1)  # exactly at expiry: no access
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(grant.id, "dut", actor=VENDOR)
    assert err.value.code == "vendor_access_expired"
    assert world.vendor.get(grant.id, tenant=TENANT).status is VendorGrantStatus.EXPIRED
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(grant.id, "dut", actor=VENDOR)
    assert err.value.code == "vendor_access_expired"
    assert "vendor_access_expired" in denied_codes(world)


def test_sweep_marks_expired_grants_and_never_extends(world) -> None:
    revision, reservation = setup(world)
    grant = approved_active(world, revision, reservation, 600)
    assert world.vendor.sweep_expired(actor=OPERATOR) == ()
    world.clock.advance(601)
    (swept,) = world.vendor.sweep_expired(actor=OPERATOR)
    assert swept.id == grant.id and swept.status is VendorGrantStatus.EXPIRED


def test_duration_is_capped_by_the_charter_and_by_the_window(world) -> None:
    revision, reservation = setup(world)  # charter cap: 3600 s
    with pytest.raises(VendorAccessDeniedError) as err:
        ask(world, revision, reservation, [dut()], seconds=3601)
    assert err.value.code == "vendor_duration_exceeds_limit"
    # a reservation that ends in 10 minutes bounds the grant to those 10 minutes
    short = reservation_for(members=(VENDOR,), end=world.clock.now() + timedelta(minutes=10))
    grant = ask(world, revision, short, [dut()], seconds=3600)
    world.vendor.approve(grant.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    active = world.vendor.activate(grant.id, actor=OPERATOR)
    assert active.expires_at == world.clock.now() + timedelta(minutes=10)
    # activating after the window ended is refused
    other = ask(world, revision, short, [dut()], seconds=600)
    world.vendor.approve(other.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    world.clock.advance(11 * 60)
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.activate(other.id, actor=OPERATOR)
    assert err.value.code == "vendor_access_expired"


# ---- what a vendor must never get ----------------------------------------------------


@pytest.mark.parametrize(
    ("target", "code"),
    [
        (VendorTargetRef(tenant=TENANT, node="gen"), "vendor_target_generator"),
        (VendorTargetRef(tenant=TENANT, node="platform-ctl"), "vendor_target_control_plane"),
        (VendorTargetRef(tenant="tenant-b", node="dut"), "vendor_target_cross_tenant"),
        (VendorTargetRef(tenant="tenant-b", node="gen"), "vendor_target_cross_tenant"),
        (VendorTargetRef(tenant=TENANT, node="sink"), "vendor_target_unapproved"),
        (VendorTargetRef(tenant=TENANT, node="oob-dut"), "vendor_target_unapproved"),
        (VendorTargetRef(tenant=TENANT, node="ghost"), "vendor_target_unknown"),
    ],
)
def test_requests_for_forbidden_targets_are_denied(world, target, code) -> None:
    revision, reservation = setup(world)
    with pytest.raises(VendorAccessDeniedError) as err:
        ask(world, revision, reservation, [target])
    assert err.value.code == code
    assert code in err.value.details["codes"]
    assert world.vendor.grants_for(RESERVATION, tenant=TENANT) == ()
    assert code in denied_codes(world)


def test_one_forbidden_target_denies_the_whole_request(world) -> None:
    revision, reservation = setup(world)
    with pytest.raises(VendorAccessDeniedError) as err:
        ask(world, revision, reservation, [dut(), VendorTargetRef(tenant=TENANT, node="gen")])
    assert err.value.code == "vendor_target_generator"
    assert [v["target"] for v in err.value.details["violations"]] == ["gen"]
    assert world.vendor.grants_for(RESERVATION, tenant=TENANT) == ()


def test_a_dut_on_the_generators_management_segment_is_not_a_separate_boundary(world) -> None:
    revision, reservation = setup(world, shared=True)
    with pytest.raises(VendorAccessDeniedError) as err:
        ask(world, revision, reservation, [dut()])
    assert err.value.code == "vendor_boundary_not_separate"
    assert "gen" in err.value.details["violations"][0]["detail"]


def test_a_dut_with_no_management_attachment_cannot_be_given_management_access(world) -> None:
    topology = runs_fixtures.range_topology(IPS)  # no management plane at all
    revision = runs_fixtures.approved(topology)
    charter = make_charter(IPS, topology=revision)
    world.open_session(IPS, charter=charter, revision=revision)
    with pytest.raises(VendorAccessDeniedError) as err:
        ask(world, revision, reservation_for(members=(VENDOR,)), [dut()])
    assert err.value.code == "vendor_target_no_management_port"
    assert management_boundary(revision, "dut") == ()


def test_scope_violations_are_pure_and_listed_in_order() -> None:
    revision = runs_fixtures.approved(management_topology())
    found = scope_violations(
        revision=revision,
        dut_nodes=("dut",),
        tenant=TENANT,
        targets=[
            VendorTargetRef(tenant=TENANT, node="platform-ctl"),
            VendorTargetRef(tenant=TENANT, node="gen"),
            VendorTargetRef(tenant=TENANT, node="dut"),
        ],
    )
    assert [(v.target, v.code) for v in found] == [
        ("gen", "vendor_target_generator"),
        ("platform-ctl", "vendor_target_control_plane"),
    ]
    assert management_boundary(revision, "dut") == ("dut", "oob-dut")


def test_policy_denies_other_roles_non_members_and_time_outside_the_window(world) -> None:
    revision, reservation = setup(world)
    for principal in (CREATOR, OPERATOR, SECURITY):
        with pytest.raises(Exception) as err:
            ask(world, revision, reservation, [dut()], principal=principal)
        assert err.value.code == "policy_denied", principal.id
    stranger = Principal(id="vendor-2", tenant=TENANT, roles=(Role.VENDOR_OPERATOR,))
    with pytest.raises(Exception) as err:
        ask(world, revision, reservation, [dut()], principal=stranger)  # not a member
    assert err.value.code == "policy_denied"
    past = reservation_for(
        members=(VENDOR,),
        start=world.clock.now() - timedelta(days=2),
        end=world.clock.now() - timedelta(days=1),
    )
    with pytest.raises(Exception) as err:
        ask(world, revision, past, [dut()])
    assert err.value.code == "policy_denied"
    other_tenant = Principal(id="vendor-x", tenant="tenant-b", roles=(Role.VENDOR_OPERATOR,))
    with pytest.raises(CharterNotFoundError):  # another tenant never sees the session
        ask(world, revision, reservation, [dut()], principal=other_tenant)
    assert world.vendor.grants_for(RESERVATION, tenant=TENANT) == ()


def test_an_active_grant_covers_only_its_targets_and_its_grantee(world) -> None:
    revision, reservation = setup(world)
    grant = approved_active(world, revision, reservation)
    for target in ("gen", "sink", "platform-ctl", "oob-lab"):
        with pytest.raises(VendorAccessDeniedError) as err:
            world.vendor.check(grant.id, target, actor=VENDOR)
        assert err.value.code == "vendor_target_not_granted", target
    colleague = Principal(id="vendor-2", tenant=TENANT, roles=(Role.VENDOR_OPERATOR,))
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(grant.id, "dut", actor=colleague)
    assert err.value.code == "vendor_target_not_granted"
    stranger = Principal(id="vendor-x", tenant="tenant-b", roles=(Role.VENDOR_OPERATOR,))
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(grant.id, "dut", actor=stranger)
    assert err.value.code == "vendor_grant_not_found"


def test_access_stops_when_the_charter_stops_being_approved(world) -> None:
    revision, reservation = setup(world)
    grant = approved_active(world, revision, reservation)
    world.charters.revoke("poc_000001", actor=SECURITY, reason="withdrawn")
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(grant.id, "dut", actor=VENDOR)
    assert err.value.code == "vendor_access_not_approved"


def test_revocation_has_no_prerequisites_and_is_idempotent(world) -> None:
    revision, reservation = setup(world)
    active = approved_active(world, revision, reservation)
    pending = ask(world, revision, reservation, [dut()], 900)
    # even with the charter revoked, vendor access can still be revoked
    world.charters.revoke("poc_000001", actor=SECURITY, reason="withdrawn")
    revoked = world.vendor.revoke_all(RESERVATION, actor=OPERATOR, reason="closeout")
    assert {g.id for g in revoked} == {active.id, pending.id}
    assert all(g.status is VendorGrantStatus.REVOKED and g.revoked_by for g in revoked)
    assert world.vendor.revoke_all(RESERVATION, actor=OPERATOR, reason="closeout") == ()
    again = world.vendor.revoke(active.id, actor=OPERATOR, reason="closeout")
    assert again.revoked_at == revoked[0].revoked_at or again.status is VendorGrantStatus.REVOKED
    with pytest.raises(VendorAccessDeniedError) as err:
        world.vendor.check(active.id, "dut", actor=VENDOR)
    assert err.value.code == "vendor_access_revoked"
    with pytest.raises(DomainValidationError):
        world.vendor.revoke(active.id, actor=OPERATOR, reason="rm -rf / ; password=hunter2")


def test_every_grant_step_is_audited_with_the_session_correlation(world) -> None:
    revision, reservation = setup(world)
    grant = approved_active(world, revision, reservation)
    world.vendor.revoke(grant.id, actor=OPERATOR, reason="done")
    actions = [e.action for e in world.events() if e.action.startswith("vendor.access")]
    assert actions == [
        "vendor.access.request",
        "vendor.access.approve",
        "vendor.access.activate",
        "vendor.access.revoke",
    ]
    session = world.sessions.get(RESERVATION, tenant=TENANT)
    assert {e.correlation_id for e in world.events() if e.action.startswith("vendor.access")} == {
        session.correlation_id
    }
