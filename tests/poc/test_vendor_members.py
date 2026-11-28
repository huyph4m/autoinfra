"""T31 item 5: ``VendorAccessService.record_member`` at service level."""

from __future__ import annotations

import pytest

from cyberrange.domain import AccessKind, AuditOutcome, PolicyDeniedError, Role
from cyberrange.poc import VendorAccessDeniedError

from ._world import (
    CREATOR,
    OPERATOR,
    OTHER_TENANT,
    SECURITY,
    TENANT,
    VENDOR,
    make_charter,
    management_topology,
    reservation_for,
    runs_fixtures,
)
from .test_vendor import IPS, ask, dut


def opened(world):
    revision = runs_fixtures.approved(management_topology())
    world.open_session(IPS, charter=make_charter(IPS, topology=revision), revision=revision)
    return revision, reservation_for()  # nobody is a member yet


def record(world, reservation, *, actor=SECURITY, principal=VENDOR.id, targets=("dut",)):
    return world.vendor.record_member(
        actor=actor, reservation=reservation, principal=principal, targets=targets
    )


def codes(world) -> list[str]:
    return [
        e.details.get("reason_code", "")
        for e in world.events()
        if e.action == "vendor.member.record" and e.outcome is AuditOutcome.DENIED
    ]


def test_a_recorded_member_makes_the_vendor_request_possible(world) -> None:
    revision, reservation = opened(world)
    with pytest.raises(PolicyDeniedError):  # not a member: the policy refuses
        ask(world, revision, reservation, [dut()])
    member = record(world, reservation)
    assert member.principal == VENDOR.id and member.targets == ("dut",) and member.active
    overlaid = world.vendor.with_members(reservation)
    assert [(g.principal, g.kind, g.role) for g in overlaid.access_grants] == [
        (VENDOR.id, AccessKind.VENDOR_MANAGEMENT, Role.VENDOR_OPERATOR)
    ]
    assert reservation.access_grants == ()  # nothing stored widens
    assert ask(world, revision, reservation, [dut()]).principal == VENDOR.id
    assert [e for e in world.events() if e.action == "vendor.member.record"]


def test_recording_twice_is_one_record_and_other_targets_conflict(world) -> None:
    _, reservation = opened(world)
    first = record(world, reservation)
    assert record(world, reservation).id == first.id
    assert len(world.vendor.members_for(reservation.id, tenant=TENANT)) == 1
    with pytest.raises(VendorAccessDeniedError) as err:
        record(world, reservation, targets=("dut", "gen"))
    assert err.value.code in ("vendor_member_conflict", "vendor_member_targets_unapproved")


def test_the_service_refuses_non_approvers_self_strangers_and_wide_targets(world) -> None:
    _, reservation = opened(world)
    with pytest.raises(PolicyDeniedError):
        record(world, reservation, actor=CREATOR)  # a trainer is not an approver
    with pytest.raises(PolicyDeniedError):
        record(world, reservation, actor=OPERATOR)
    me = SECURITY.evolve(id=VENDOR.id)
    with pytest.raises(VendorAccessDeniedError) as err:
        record(world, reservation, actor=me)
    assert err.value.code == "vendor_member_self_recorded"
    with pytest.raises(VendorAccessDeniedError) as err:
        record(world, reservation, principal="vendor-9")
    assert err.value.code == "vendor_member_not_named"
    for targets in (("gen",), ("dut", "gen"), ()):
        with pytest.raises(VendorAccessDeniedError) as err:
            record(world, reservation, targets=targets)
        assert err.value.code == "vendor_member_targets_unapproved"
    assert len(codes(world)) == 5
    assert world.vendor.members_for(reservation.id, tenant=TENANT) == ()


def test_the_service_is_tenant_scoped(world) -> None:
    _, reservation = opened(world)
    foreign = SECURITY.evolve(tenant=OTHER_TENANT.tenant, id="sec-b")
    with pytest.raises(VendorAccessDeniedError) as err:
        record(world, reservation, actor=foreign)
    assert err.value.code == "vendor_grant_not_found"
    assert world.vendor.members_for(reservation.id, tenant=TENANT) == ()


def test_revoke_all_ends_members_and_closes_recording(world) -> None:
    _, reservation = opened(world)
    member = record(world, reservation)
    world.vendor.revoke_all(reservation.id, actor=OPERATOR, reason="closeout")
    ended = world.vendor.members_for(reservation.id, tenant=TENANT)
    assert [m.id for m in ended] == [member.id] and not ended[0].active
    assert world.vendor.with_members(reservation).access_grants == ()


def _open_with(world, **charter_overrides):
    revision = runs_fixtures.approved(management_topology())
    world.open_session(
        IPS, charter=make_charter(IPS, topology=revision, **charter_overrides), revision=revision
    )
    return reservation_for()


def test_membership_is_checked_against_the_charters_vendor_operator_list_not_agreed_by(
    world,
) -> None:
    """T32 item 6: ``vendor.operators`` is the approved roster. Signing the fail-mode
    agreement (``agreed_by``) names nobody for vendor access."""
    from cyberrange.poc.models import VendorAccessTerms

    # vendor-1 signed the agreement but is not listed as an operator: refused
    reservation = _open_with(world, vendor=VendorAccessTerms(max_access_seconds=3600))
    with pytest.raises(VendorAccessDeniedError) as err:
        record(world, reservation)
    assert err.value.code == "vendor_member_not_named"
    assert "vendor_member_not_named" in codes(world)
    assert world.vendor.members_for(reservation.id, tenant=TENANT) == ()


def test_an_operator_who_did_not_sign_the_agreement_can_be_recorded(world) -> None:
    from cyberrange.poc import DutAgreements
    from cyberrange.poc.models import BypassTest, FailMode, VendorAccessTerms

    agreements = DutAgreements(
        fail_mode=FailMode.FAIL_CLOSED,
        agreed_by=("poc-lead",),  # the vendor did not sign
        bypass_test=BypassTest(
            path="hw-bypass", induced_failure="power_loss", expected=FailMode.FAIL_CLOSED
        ),
    )
    reservation = _open_with(
        world,
        agreements=agreements,
        vendor=VendorAccessTerms(max_access_seconds=3600, operators=(VENDOR.id,)),
    )
    assert record(world, reservation).principal == VENDOR.id
    with pytest.raises(VendorAccessDeniedError) as err:  # a signer who is not an operator
        record(world, reservation, principal="poc-lead")
    assert err.value.code == "vendor_member_not_named"


def test_the_vendor_operator_list_is_part_of_the_approved_charter_content() -> None:
    """Changing the roster changes the charter hash, so approvers approve it with the rest."""
    from cyberrange.domain import canonical_hash
    from cyberrange.poc.models import VendorAccessTerms

    base = make_charter(IPS)
    other = make_charter(IPS, vendor=VendorAccessTerms(max_access_seconds=3600, operators=("x",)))
    assert canonical_hash(base.to_data()) != canonical_hash(other.to_data())
    assert (
        make_charter(IPS, vendor=VendorAccessTerms(max_access_seconds=3600)).vendor.operators == ()
    )
    assert VendorAccessTerms(operators=("b", "a", "a")).operators == ("a", "b")
