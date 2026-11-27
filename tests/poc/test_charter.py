"""Charter model, approval via T03 bound to its content hash, reservation binding."""

from __future__ import annotations

import pytest

from cyberrange.domain import (
    ControlClass,
    DomainValidationError,
    PolicyDeniedError,
    Role,
    SafetyClass,
)
from cyberrange.poc import (
    ALLOWED_MODES,
    CharterConflictError,
    CharterNotApprovedError,
    CharterNotFoundError,
    DataClass,
    DataHandling,
    TopologyMode,
)

from ._world import (
    CREATOR,
    NETWORK,
    OPERATOR,
    OTHER_TENANT,
    RESERVATION,
    SECURITY,
    make_charter,
)


def test_charter_is_not_approved_until_both_approvers_approve(world) -> None:
    charter = make_charter()
    world.create(charter)
    assert not world.charters.is_approved(charter.id)
    with pytest.raises(CharterNotApprovedError) as err:
        world.charters.require_approved(charter.id)
    assert err.value.code == "charter_not_submitted"

    world.charters.submit(charter.id, principal=CREATOR)
    world.charters.approve(charter.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    assert not world.charters.is_approved(charter.id)
    with pytest.raises(CharterNotApprovedError) as err:
        world.charters.require_approved(charter.id)
    assert err.value.code == "charter_not_approved"
    assert err.value.details["required_approver_roles"] == ["network_approver"]

    world.charters.approve(charter.id, approver=NETWORK, role=Role.NETWORK_APPROVER)
    assert world.charters.require_approved(charter.id).charter == charter


def test_create_is_idempotent_and_conflicts_on_different_content(world) -> None:
    charter = make_charter()
    first = world.create(charter)
    again = world.create(charter)
    assert first == again
    other = make_charter(charter_id="poc_000002", title="different")
    with pytest.raises(CharterConflictError) as err:
        world.charters.create(other, principal=CREATOR, idempotency_key="k-poc_000001")
    assert err.value.code == "charter_idempotency_conflict"
    assert len(world.charters.charters("tenant-a")) == 1


def test_approval_is_bound_to_the_content_hash(world) -> None:
    charter = make_charter()
    world.approve_charter(charter)
    record = world.charters.require_approved(charter.id)
    # A revised charter is new content: it has its own id/hash and starts unapproved.
    revised = make_charter(charter_id="poc_000002", max_run_duration_seconds=7200)
    assert revised.compute_hash() != charter.compute_hash()
    world.create(revised)
    assert not world.charters.is_approved(revised.id)
    # Approvals for the old hash cannot be reused for the new one.
    world.charters.submit(revised.id, principal=CREATOR)
    assert not world.charters.is_approved(revised.id)
    assert record.charter_hash == charter.compute_hash()


def test_tampered_stored_charter_fails_closed(world) -> None:
    charter = make_charter()
    world.approve_charter(charter)
    record = world.charters.get(charter.id, principal=CREATOR)
    # Replace the stored charter body but keep the recorded hash: loads must refuse.
    forged = record.model_copy(update={"charter": make_charter(max_run_duration_seconds=7200)})
    world.store.replace(
        "charter", charter.id, forged, unique=f"{record.tenant}|{record.idempotency_key}"
    )
    with pytest.raises(Exception) as err:
        world.charters.require_approved(charter.id)
    assert getattr(err.value, "code", "") == "charter_hash_mismatch"


def test_rejection_revocation_and_roles(world) -> None:
    charter = make_charter()
    world.create(charter)
    world.charters.submit(charter.id, principal=CREATOR)
    # Only security/network approvers (T03 authorization) can approve.
    with pytest.raises(Exception) as err:
        world.charters.approve(charter.id, approver=OPERATOR, role=Role.RANGE_OPERATOR)
    assert err.value.code in {"policy_denied", "approver_role_not_required"}
    with pytest.raises(Exception) as err:  # the requester cannot approve their own charter
        world.charters.approve(charter.id, approver=CREATOR, role=Role.SECURITY_APPROVER)
    assert getattr(err.value, "code", "") in {"policy_denied", "approver_role_not_held"}
    world.charters.approve(charter.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    world.charters.approve(charter.id, approver=NETWORK, role=Role.NETWORK_APPROVER)
    assert world.charters.is_approved(charter.id)
    world.charters.revoke(charter.id, actor=NETWORK, reason="scope changed")
    assert not world.charters.is_approved(charter.id)
    with pytest.raises(CharterNotApprovedError):
        world.charters.require_approved(charter.id)


def test_other_tenants_never_see_a_charter(world) -> None:
    charter = make_charter()
    world.approve_charter(charter)
    with pytest.raises(CharterNotFoundError):
        world.charters.get(charter.id, principal=OTHER_TENANT)
    with pytest.raises(PolicyDeniedError):
        world.charters.create(
            make_charter(charter_id="poc_000009"), principal=OTHER_TENANT, idempotency_key="z"
        )


def test_reservation_binding_requires_approval_and_never_rebinds(world) -> None:
    charter = make_charter()
    world.create(charter)
    with pytest.raises(CharterNotApprovedError):
        world.charters.bind_reservation(charter.id, RESERVATION, actor=CREATOR)
    world.approve_charter(charter)
    binding = world.charters.bind_reservation(charter.id, RESERVATION, actor=CREATOR)
    assert world.charters.bind_reservation(charter.id, RESERVATION, actor=CREATOR) == binding
    other = make_charter(charter_id="poc_000002", title="other")
    world.approve_charter(other)
    with pytest.raises(CharterConflictError) as err:
        world.charters.bind_reservation(other.id, RESERVATION, actor=CREATOR)
    assert err.value.code == "reservation_bound_elsewhere"
    assert world.charters.approved_charter_for_reservation(RESERVATION).charter == charter
    world.charters.revoke(charter.id, actor=SECURITY, reason="withdrawn")
    with pytest.raises(CharterNotApprovedError):
        world.charters.approved_charter_for_reservation(RESERVATION)


def test_safety_rule_of_the_class_applies_to_the_charter(world) -> None:
    # live fire needs a route matrix and an active operator at the model level
    with pytest.raises(DomainValidationError):
        make_charter(safety_mode=SafetyClass.LIVE_FIRE_POC)
    # a controlled charter over the class's duration limit is denied by T03 safety
    charter = make_charter(max_run_duration_seconds=20_000)
    world.approve_charter(charter)
    record = world.charters.require_approved(charter.id)
    with pytest.raises(Exception) as err:
        world.charters.require_safe(record)
    assert err.value.code == "policy_denied"
    assert any("duration" in r for r in err.value.details["reasons"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"safety_mode": SafetyClass.STANDARD_TRAINING},
        {"safety_mode": SafetyClass.PROHIBITED},
        {"topology_mode": TopologyMode.AGENT},  # IPS cannot be an agent
        {
            "data_handling": DataHandling(
                data_class=DataClass.SANITIZED,
                evidence_retention_days=30,
                evidence_access=("a",),
            )
        },
        {"observe_first": False},
    ],
)
def test_charter_model_rejects_unsafe_combinations(overrides) -> None:
    with pytest.raises(DomainValidationError):
        make_charter(**overrides)


def test_every_control_class_has_closed_set_of_placement_modes() -> None:
    assert set(ALLOWED_MODES) == set(ControlClass)
    assert all(modes for modes in ALLOWED_MODES.values())
    # a waiver is fine when it states a reason
    assert not make_charter(observe_first=False, observe_waiver_reason="agreed").observe_first
