"""Reservation service: locks, capacity, quotas, idempotency, approval, expiry, release."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.domain import (
    ApprovalStatus,
    AuditOutcome,
    ConflictError,
    DomainValidationError,
    IdempotencyConflictError,
    NotFoundError,
    PolicyDeniedError,
    QuotaRequest,
    ResourceKind,
)
from cyberrange.inventory import (
    AllocationKind,
    AllocationRequest,
    DynamicQuotaLimits,
    NoApprovalRequired,
    RequireApproval,
    ReservationService,
    ReservationState,
    StaticQuotaLimits,
)

from .conftest import BASE, Env, StoreFactory, build_env, request, window

DUT_1 = {"kind": "physical_dut", "resource_id": "dut-1"}
GP_1 = {"kind": "generator_port", "resource_id": "gp-1"}
LAB_24 = {"kind": "subnet", "purpose": "lan", "plane": "lab_data", "prefix_length": 24}


def _snapshot(env: Env) -> tuple[Any, ...]:
    """Everything the store holds, for 'nothing changed' assertions."""
    return (
        env.reservations.list(),
        env.allocations.list(include_released=True),
    )


# ---------------------------------------------------------------- AC1: exclusive locks


@pytest.mark.parametrize("claim", [DUT_1, GP_1])
def test_overlapping_exclusive_claim_conflicts_naming_holder(env: Env, claim: dict) -> None:
    first = env.reservations.reserve(request(resources=[claim]), actor="alice").record
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(
            request(owner="bob", tenant="tenant-b", window=window(2, 6), resources=[claim]),
            actor="bob",
        )
    assert err.value.code == "lock_conflict"
    assert err.value.details["holder"] == first.id
    assert first.id in str(err.value)
    assert err.value.details["resource"] == claim["resource_id"]


@pytest.mark.parametrize("claim", [DUT_1, GP_1])
def test_non_overlapping_windows_both_succeed(env: Env, claim: dict) -> None:
    a = env.reservations.reserve(request(window=window(0, 4), resources=[claim]), actor="a")
    # half-open windows: [4, 8) touches [0, 4) but does not overlap it
    b = env.reservations.reserve(request(window=window(4, 8), resources=[claim]), actor="b")
    assert a.record.id != b.record.id
    assert all(r.is_held for r in env.reservations.list())


def test_dut_lock_covers_its_appliance_interfaces(env: Env) -> None:
    held = env.reservations.reserve(request(resources=[DUT_1]), actor="a").record
    iface = {"kind": "appliance_interface", "resource_id": "dut-1-e1"}
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(request(window=window(1, 2), resources=[iface]), actor="b")
    assert err.value.details["holder"] == held.id
    # and the reverse direction
    env.reservations.release(held.id, actor="a")
    by_iface = env.reservations.reserve(request(resources=[iface]), actor="a").record
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(request(window=window(1, 2), resources=[DUT_1]), actor="b")
    assert err.value.details["holder"] == by_iface.id
    # a different DUT is unaffected
    env.reservations.reserve(
        request(resources=[{"kind": "physical_dut", "resource_id": "dut-2"}]), actor="c"
    )


def test_grace_period_extends_lock_occupancy(env: Env) -> None:
    env.reservations.reserve(
        request(window=window(0, 4), resources=[DUT_1], expiry={"grace_seconds": 3600}),
        actor="a",
    )
    with pytest.raises(ConflictError):
        env.reservations.reserve(request(window=window(4.5, 6), resources=[DUT_1]), actor="b")
    env.reservations.reserve(request(window=window(5, 6), resources=[DUT_1]), actor="b")


def test_licence_seats_are_counted(env: Env) -> None:
    two_seats = {"kind": "license", "resource_id": "lic-2"}
    env.reservations.reserve(request(resources=[two_seats]), actor="a")
    env.reservations.reserve(request(window=window(1, 3), resources=[two_seats]), actor="b")
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(request(window=window(2, 3), resources=[two_seats]), actor="c")
    assert err.value.code == "license_seats_exhausted"
    # a window overlapping only one holder still has a seat
    env.reservations.reserve(request(window=window(3, 5), resources=[two_seats]), actor="d")


def test_unknown_resource_and_site_are_rejected(env: Env) -> None:
    with pytest.raises(NotFoundError) as err:
        env.reservations.reserve(
            request(resources=[{"kind": "physical_dut", "resource_id": "ghost"}]), actor="a"
        )
    assert err.value.code == "resource_not_found"
    with pytest.raises(NotFoundError) as err:
        env.reservations.reserve(request(site="nowhere"), actor="a")
    assert err.value.code == "site_not_found"
    # a resource of another kind with that id does not count
    with pytest.raises(NotFoundError):
        env.reservations.reserve(
            request(resources=[{"kind": "generator_port", "resource_id": "dut-1"}]), actor="a"
        )
    assert env.reservations.list() == ()


def test_maintenance_and_past_windows_are_rejected(env: Env) -> None:
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(request(window=window(24 * 10 + 1, 24 * 10 + 2)), actor="a")
    assert err.value.code == "site_maintenance"
    env.clock.set(BASE + timedelta(hours=10))
    with pytest.raises(DomainValidationError) as err:
        env.reservations.reserve(request(window=window(0, 4)), actor="a")
    assert err.value.code == "window_in_past"


def test_site_capacity_accounts_across_overlapping_windows(env: Env) -> None:
    # capacity 16 vCPU. Two 8-vCPU reservations that do not overlap each other but both
    # overlap [0, 8) leave room for 8 more at any instant.
    env.reservations.reserve(request(window=window(0, 4), compute={"vcpu": 8}), actor="a")
    env.reservations.reserve(request(window=window(4, 8), compute={"vcpu": 8}), actor="a")
    env.reservations.reserve(request(window=window(0, 8), compute={"vcpu": 8}), actor="a")
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(request(window=window(3, 5), compute={"vcpu": 1}), actor="a")
    assert err.value.code == "capacity_exceeded"
    assert err.value.details["dimensions"] == ["vcpu"]
    # outside every window the full capacity is free
    env.reservations.reserve(request(window=window(8, 9), compute={"vcpu": 16}), actor="a")
    avail = env.reservations.availability("site-a", window(1, 2))
    assert avail.free_capacity.vcpu == 0
    assert env.reservations.availability("site-a", window(9, 10)).free_capacity.vcpu == 16


def test_capacity_is_per_site(env: Env) -> None:
    env.reservations.reserve(request(compute={"vcpu": 16}), actor="a")
    env.reservations.reserve(request(site="site-b", compute={"vcpu": 8}), actor="a")
    with pytest.raises(ConflictError):
        env.reservations.reserve(request(site="site-b", compute={"vcpu": 1}), actor="a")


def test_availability_reports_free_resources(env: Env) -> None:
    env.reservations.reserve(
        request(resources=[DUT_1, {"kind": "license", "resource_id": "lic-2"}]), actor="a"
    )
    avail = env.reservations.availability("site-a", window(1, 2))
    assert not avail.is_free(ResourceKind.PHYSICAL_DUT, "dut-1")
    assert not avail.is_free(ResourceKind.APPLIANCE_INTERFACE, "dut-1-e1")
    assert avail.is_free(ResourceKind.PHYSICAL_DUT, "dut-2")
    assert avail.free_license_seats["lic-2"] == 1
    assert avail.free_license_seats["lic-1"] == 1
    assert not avail.maintenance_conflict
    later = env.reservations.availability("site-a", window(5, 6))
    assert later.is_free(ResourceKind.PHYSICAL_DUT, "dut-1")
    assert env.reservations.availability(
        "site-a", window(24 * 10, 24 * 10 + 1)
    ).maintenance_conflict


# ------------------------------------------------------------------ AC3: idempotency


def test_same_key_same_request_returns_same_reservation(env: Env) -> None:
    req = request(resources=[DUT_1], allocations=[LAB_24], idempotency_key="op-1")
    first = env.reservations.reserve(req, actor="alice")
    before = _snapshot(env)
    events = len(env.audit.events)
    again = env.reservations.reserve(req, actor="alice")
    assert again.created is False and first.created is True
    assert again.record == first.record
    assert again.allocations == first.allocations
    assert _snapshot(env) == before
    assert len(env.audit.events) == events
    # a retry with a fresh correlation ID is still the same request
    retry = env.reservations.reserve(req.evolve(correlation_id="cor_retry1"), actor="alice")
    assert retry.record.id == first.record.id
    assert _snapshot(env) == before


def test_same_key_after_release_returns_existing_operation(env: Env) -> None:
    req = request(compute={"vcpu": 2}, idempotency_key="op-2")
    first = env.reservations.reserve(req, actor="alice").record
    env.reservations.release(first.id, actor="alice")
    again = env.reservations.reserve(req, actor="alice")
    assert again.record.id == first.id
    assert again.record.state is ReservationState.RELEASED
    assert len(env.reservations.list()) == 1


def test_same_key_different_payload_is_rejected(env: Env) -> None:
    env.reservations.reserve(request(compute={"vcpu": 2}, idempotency_key="op-3"), actor="a")
    before = _snapshot(env)
    with pytest.raises(IdempotencyConflictError) as err:
        env.reservations.reserve(request(compute={"vcpu": 3}, idempotency_key="op-3"), actor="a")
    assert err.value.code == "idempotency_conflict"
    assert _snapshot(env) == before
    denied = env.audit.find(action="reservation.create", outcome=AuditOutcome.FAILURE)
    assert denied and denied[-1].details["error"] == "idempotency_conflict"


def test_idempotency_keys_are_scoped_per_tenant(env: Env) -> None:
    a = env.reservations.reserve(request(idempotency_key="shared-key"), actor="a").record
    b = env.reservations.reserve(
        request(tenant="tenant-b", window=window(5, 6), idempotency_key="shared-key"), actor="b"
    ).record
    assert a.id != b.id


# --------------------------------------------------------- AC5: quota and atomicity


def test_quota_excess_is_rejected_before_any_allocation(env: Env) -> None:
    with pytest.raises(PolicyDeniedError) as err:
        env.reservations.reserve(
            request(
                tenant="tenant-small",
                compute={"vcpu": 5},
                resources=[DUT_1],
                allocations=[LAB_24],
            ),
            actor="small",
        )
    assert err.value.code == "quota_exceeded"
    assert err.value.details["dimensions"] == ["vcpu"]
    assert env.reservations.list() == ()
    assert env.allocations.list(include_released=True) == ()
    # the DUT and subnet are still free for someone else
    ok = env.reservations.reserve(request(resources=[DUT_1], allocations=[LAB_24]), actor="a")
    assert ok.allocations[0].value == "10.0.0.0/24"
    (denied,) = env.audit.find(outcome=AuditOutcome.DENIED)
    assert denied.tenant == "tenant-small" and denied.details["error"] == "quota_exceeded"


def test_quota_counts_concurrent_usage_and_derived_counts(env: Env) -> None:
    small: dict[str, Any] = {"tenant": "tenant-small"}
    env.reservations.reserve(request(**small, compute={"vcpu": 3}, window=window(0, 2)), actor="s")
    with pytest.raises(PolicyDeniedError):
        env.reservations.reserve(
            request(**small, compute={"vcpu": 2}, window=window(1, 3)), actor="s"
        )
    env.reservations.reserve(request(**small, compute={"vcpu": 4}, window=window(2, 3)), actor="s")
    # DUT count comes from the claims: limit 1
    env.reservations.reserve(request(**small, window=window(5, 6), resources=[DUT_1]), actor="s")
    with pytest.raises(PolicyDeniedError) as err:
        env.reservations.reserve(
            request(
                **small,
                window=window(5, 6),
                resources=[{"kind": "physical_dut", "resource_id": "dut-2"}],
            ),
            actor="s",
        )
    assert err.value.details["dimensions"] == ["physical_duts"]


def test_undefined_quota_and_project_quota_fail_closed(env: Env) -> None:
    with pytest.raises(PolicyDeniedError) as err:
        env.reservations.reserve(request(tenant="tenant-unknown"), actor="x")
    assert err.value.code == "quota_undefined"
    env.reservations.reserve(request(project="proj-tight", compute={"vcpu": 2}), actor="a")
    with pytest.raises(PolicyDeniedError) as err:
        env.reservations.reserve(request(project="proj-tight", compute={"vcpu": 1}), actor="a")
    assert err.value.details["scope"] == "project"
    # other projects of the tenant are not limited by it
    env.reservations.reserve(request(project="proj-other", compute={"vcpu": 1}), actor="a")


def test_failed_reservation_leaves_no_partial_locks_or_allocations(env: Env) -> None:
    # Exhaust VLANs so the last allocation of the request fails after the locks, the
    # capacity and the first allocations have been staged.
    env.reservations.reserve(
        request(
            window=window(20, 21),
            allocations=[{"kind": "vlan", "purpose": f"v{i}"} for i in range(4)],
        ),
        actor="a",
    )
    before = _snapshot(env)
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(
            request(
                resources=[DUT_1, GP_1],
                compute={"vcpu": 4},
                allocations=[LAB_24, {"kind": "vlan", "purpose": "seg"}],
            ),
            actor="a",
        )
    assert err.value.code == "vlan_pool_exhausted"
    assert _snapshot(env) == before
    # nothing of it remains: the DUT, port, capacity and subnet are all free
    avail = env.reservations.availability("site-a", window(0, 4))
    assert avail.is_free(ResourceKind.PHYSICAL_DUT, "dut-1")
    assert avail.is_free(ResourceKind.GENERATOR_PORT, "gp-1")
    assert avail.free_capacity.vcpu == 16
    again = env.reservations.reserve(
        request(resources=[DUT_1, GP_1], allocations=[LAB_24]), actor="a"
    )
    assert again.allocations[0].value == "10.0.0.0/24"


def test_failed_lock_after_good_claims_leaves_nothing(env: Env) -> None:
    holder = env.reservations.reserve(request(resources=[GP_1]), actor="a").record
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(request(resources=[DUT_1, GP_1]), actor="b")
    assert err.value.details["holder"] == holder.id
    assert [r.id for r in env.reservations.list()] == [holder.id]
    assert env.reservations.availability("site-a", window(0, 4)).is_free(
        ResourceKind.PHYSICAL_DUT, "dut-1"
    )


# ------------------------------------------------------ AC6: release and expiry free


def _two_reservations(env: Env) -> tuple[Any, Any]:
    mine = env.reservations.reserve(
        request(
            resources=[DUT_1, {"kind": "license", "resource_id": "lic-1"}],
            compute={"vcpu": 10},
            allocations=[
                LAB_24,
                {"kind": "vlan", "purpose": "seg"},
                {"kind": "vrf", "purpose": "core"},
                {"kind": "dns_name", "purpose": "web", "label": "web"},
                {"kind": "vxlan", "purpose": "ovl"},
            ],
        ),
        actor="a",
    )
    other = env.reservations.reserve(
        request(
            tenant="tenant-b",
            owner="bob",
            resources=[GP_1],
            compute={"vcpu": 2},
            allocations=[LAB_24, {"kind": "vlan", "purpose": "seg"}],
        ),
        actor="b",
    )
    return mine, other


def _assert_only_mine_freed(env: Env, mine: Any, other: Any) -> None:
    assert env.allocations.list(reservation_id=mine.record.id) == ()
    assert env.allocations.list(reservation_id=other.record.id) == other.allocations
    released = env.allocations.list(reservation_id=mine.record.id, include_released=True)
    assert {a.id for a in released} == {a.id for a in mine.allocations}
    assert all(a.released_at is not None for a in released)
    avail = env.reservations.availability("site-a", window(0, 4))
    assert avail.is_free(ResourceKind.PHYSICAL_DUT, "dut-1")
    assert avail.free_license_seats["lic-1"] == 1
    assert not avail.is_free(ResourceKind.GENERATOR_PORT, "gp-1")
    assert avail.free_capacity.vcpu == 14
    # the freed values are reusable, and the other reservation's are not
    reuse = env.reservations.reserve(
        request(
            resources=[DUT_1],
            allocations=[LAB_24, {"kind": "vlan", "purpose": "seg"}],
        ),
        actor="c",
    )
    values = {a.kind: a.value for a in reuse.allocations}
    mine_values = {a.kind: a.value for a in mine.allocations}
    assert values[AllocationKind.SUBNET] == mine_values[AllocationKind.SUBNET]
    assert values[AllocationKind.VLAN] == mine_values[AllocationKind.VLAN]


def test_release_frees_every_lock_and_allocation_and_only_those(env: Env) -> None:
    mine, other = _two_reservations(env)
    closed = env.reservations.release(mine.record.id, actor="alice")
    assert closed.state is ReservationState.RELEASED and closed.closed_at is not None
    assert env.reservations.get(other.record.id).is_held
    _assert_only_mine_freed(env, mine, other)
    (event,) = env.audit.find(action="reservation.release")
    assert event.correlation_id == mine.record.reservation.correlation_id
    assert len(event.details["released_allocations"]) == 5


def test_double_release_is_an_error(env: Env) -> None:
    rec = env.reservations.reserve(request(), actor="a").record
    env.reservations.release(rec.id, actor="a")
    with pytest.raises(ConflictError) as err:
        env.reservations.release(rec.id, actor="a")
    assert err.value.code == "reservation_closed"
    with pytest.raises(NotFoundError):
        env.reservations.release("res_missing", actor="a")


def test_expiry_frees_every_lock_and_allocation_and_only_those(env: Env) -> None:
    mine, other = _two_reservations(env)
    env.clock.set(BASE + timedelta(hours=3, minutes=59))
    assert env.reservations.expire_due() == ()
    env.clock.set(BASE + timedelta(hours=4))
    expired = env.reservations.expire_due()
    # both windows end at hour 4, so both expire; selectivity is test_expiry_is_selective
    assert {r.id for r in expired} == {mine.record.id, other.record.id}
    assert env.allocations.list() == ()
    assert env.reservations.availability("site-a", window(0, 4)).free_capacity.vcpu == 16


def test_expiry_is_selective(store_factory: StoreFactory) -> None:
    env = build_env(store_factory())
    mine, _ = _two_reservations(env)
    other = env.reservations.reserve(
        request(
            tenant="tenant-b",
            window=window(0, 8),
            resources=[{"kind": "physical_dut", "resource_id": "dut-2"}],
            allocations=[{"kind": "vrf", "purpose": "keep"}],
        ),
        actor="b",
    )
    env.clock.set(BASE + timedelta(hours=4))
    expired = env.reservations.expire_due()
    assert mine.record.id in {r.id for r in expired}
    assert other.record.id not in {r.id for r in expired}
    record = env.reservations.get(mine.record.id)
    assert record.state is ReservationState.EXPIRED
    assert record.reservation.approval_status is ApprovalStatus.EXPIRED
    assert env.allocations.list(reservation_id=mine.record.id) == ()
    assert env.allocations.list(reservation_id=other.record.id) == other.allocations
    assert env.reservations.get(other.record.id).is_held
    assert env.reservations.expire_due() == ()  # idempotent
    assert env.audit.find(action="reservation.expire", subject_id=mine.record.id)


def test_expire_due_only_expires_the_listed_reservations(store_factory: StoreFactory) -> None:
    env = build_env(store_factory())
    mine, _ = _two_reservations(env)
    other = env.reservations.reserve(
        request(
            tenant="tenant-b",
            window=window(0, 4),
            resources=[{"kind": "physical_dut", "resource_id": "dut-2"}],
            allocations=[{"kind": "vrf", "purpose": "keep"}],
        ),
        actor="b",
    )
    env.clock.set(BASE + timedelta(hours=4))
    # both are due, but only the listed one may be expired
    expired = env.reservations.expire_due(only=[mine.record.id])
    assert [r.id for r in expired] == [mine.record.id]
    assert env.reservations.get(other.record.id).is_held
    assert env.allocations.list(reservation_id=other.record.id) == other.allocations
    # an empty list expires nothing
    assert env.reservations.expire_due(only=[]) == ()
    assert [r.id for r in env.reservations.expire_due(only=[other.record.id])] == [other.record.id]


def test_expire_due_never_expires_a_listed_reservation_that_is_not_due(env: Env) -> None:
    future = env.reservations.reserve(
        request(window=window(0, 8), allocations=[LAB_24]), actor="a"
    ).record
    env.clock.set(BASE + timedelta(hours=4))
    assert env.reservations.expire_due(only=[future.id]) == ()
    assert env.reservations.get(future.id).is_held


def test_grace_period_delays_expiry(env: Env) -> None:
    rec = env.reservations.reserve(
        request(expiry={"grace_seconds": 600}, allocations=[LAB_24]), actor="a"
    ).record
    env.clock.set(BASE + timedelta(hours=4, minutes=5))
    assert env.reservations.expire_due() == ()
    env.clock.set(BASE + timedelta(hours=4, minutes=10))
    assert [r.id for r in env.reservations.expire_due()] == [rec.id]


# --------------------------------------------------------------- approval lifecycle


@pytest.fixture
def gated(store_factory: StoreFactory) -> Env:
    return build_env(store_factory(), approvals=RequireApproval())


def test_pending_reservation_holds_locks_until_approved_or_rejected(gated: Env) -> None:
    rec = gated.reservations.reserve(request(resources=[DUT_1]), actor="a").record
    assert rec.reservation.approval_status is ApprovalStatus.PENDING
    assert rec.approval_deadline is not None
    with pytest.raises(ConflictError):
        gated.reservations.reserve(request(resources=[DUT_1]), actor="b")
    approved = gated.reservations.approve(rec.id, actor="approver")
    assert approved.reservation.approval_status is ApprovalStatus.APPROVED
    assert approved.reservation.is_active_at(BASE + timedelta(hours=1))
    with pytest.raises(ConflictError) as err:
        gated.reservations.approve(rec.id, actor="approver")
    assert err.value.code == "invalid_approval_state"
    with pytest.raises(ConflictError):
        gated.reservations.reject(rec.id, actor="approver", reason="late")
    revoked = gated.reservations.revoke(rec.id, actor="approver", reason="security")
    assert revoked.state is ReservationState.REVOKED
    assert revoked.reservation.approval_status is ApprovalStatus.REVOKED
    gated.reservations.reserve(request(resources=[DUT_1]), actor="b")


def test_reject_frees_resources(gated: Env) -> None:
    rec = gated.reservations.reserve(
        request(resources=[DUT_1], allocations=[LAB_24]), actor="a"
    ).record
    rejected = gated.reservations.reject(rec.id, actor="approver", reason="no")
    assert rejected.state is ReservationState.REJECTED
    assert gated.allocations.list() == ()
    assert gated.reservations.availability("site-a", window(0, 4)).is_free(
        ResourceKind.PHYSICAL_DUT, "dut-1"
    )
    assert gated.audit.find(action="reservation.reject", subject_id=rec.id)


def test_unapproved_reservation_expires_at_approval_deadline(gated: Env) -> None:
    long = request(window=window(0, 24 * 5), resources=[DUT_1])
    rec = gated.reservations.reserve(long, actor="a").record
    # created at DEFAULT_EPOCH with the default 24h approval timeout: deadline is BASE
    assert rec.approval_deadline == BASE
    gated.clock.set(BASE - timedelta(seconds=1))
    assert gated.reservations.expire_due() == ()
    gated.clock.set(BASE)
    with pytest.raises(ConflictError) as err:
        gated.reservations.approve(rec.id, actor="approver")
    assert err.value.code == "reservation_expired"
    (expired,) = gated.reservations.expire_due()
    assert expired.close_reason == "approval deadline passed"
    assert expired.reservation.approval_status is ApprovalStatus.EXPIRED


# ------------------------------------------------------------------------ extension


def test_extend_rechecks_conflicts_and_counts_extensions(env: Env) -> None:
    rec = env.reservations.reserve(
        request(resources=[DUT_1], expiry={"max_extensions": 1}), actor="a"
    ).record
    blocker = env.reservations.reserve(
        request(window=window(6, 8), resources=[DUT_1]), actor="b"
    ).record
    with pytest.raises(ConflictError) as err:
        env.reservations.extend(rec.id, new_end=BASE + timedelta(hours=7), actor="a")
    assert err.value.details["holder"] == blocker.id
    assert env.reservations.get(rec.id) == rec  # unchanged
    extended = env.reservations.extend(rec.id, new_end=BASE + timedelta(hours=6), actor="a")
    assert extended.reservation.window.end == BASE + timedelta(hours=6)
    assert extended.reservation.locks[0].window.end == BASE + timedelta(hours=6)
    assert extended.extensions == 1
    with pytest.raises(PolicyDeniedError) as err:
        env.reservations.extend(rec.id, new_end=BASE + timedelta(hours=6, minutes=30), actor="a")
    assert err.value.code == "extension_limit"


def test_extend_must_be_later_and_approved(gated: Env) -> None:
    rec = gated.reservations.reserve(request(expiry={"max_extensions": 2}), actor="a").record
    with pytest.raises(ConflictError):
        gated.reservations.extend(rec.id, new_end=BASE + timedelta(hours=5), actor="a")
    gated.reservations.approve(rec.id, actor="approver")
    with pytest.raises(DomainValidationError):
        gated.reservations.extend(rec.id, new_end=BASE + timedelta(hours=3), actor="a")


# -------------------------------------------------------------------- audit, reads


def test_state_changes_are_audited_with_correlation_id(gated: Env) -> None:
    res = gated.reservations.reserve(
        request(correlation_id="cor_abc", resources=[DUT_1], allocations=[LAB_24]), actor="alice"
    )
    rec = res.record
    assert rec.reservation.correlation_id == "cor_abc"
    gated.reservations.approve(rec.id, actor="approver")
    gated.allocations.allocate(
        rec.id, [AllocationRequest(kind=AllocationKind.VLAN, purpose="x")], actor="alice"
    )
    gated.reservations.release(rec.id, actor="alice")
    actions = [e.action for e in gated.audit.find(correlation_id="cor_abc")]
    assert actions == [
        "reservation.create",
        "reservation.approve",
        "allocation.allocate",
        "reservation.release",
    ]
    create = gated.audit.find(action="reservation.create")[0]
    assert create.actor == "alice" and create.tenant == "tenant-a"
    assert create.details["locks"] == ({"kind": "physical_dut", "resource": "dut-1"},)


def test_get_is_tenant_scoped(env: Env) -> None:
    rec = env.reservations.reserve(request(), actor="a").record
    assert env.reservations.get(rec.id, tenant="tenant-a") == rec
    with pytest.raises(NotFoundError):
        env.reservations.get(rec.id, tenant="tenant-b")
    assert env.reservations.list(tenant="tenant-b") == ()
    assert env.reservations.list(site="site-a", state=ReservationState.HELD) == (rec,)


def test_request_parsing_fails_closed() -> None:
    with pytest.raises(DomainValidationError):
        request(resources=[DUT_1, DUT_1])
    with pytest.raises(DomainValidationError):
        request(surprise=True)
    with pytest.raises(DomainValidationError):
        request(allocations=[LAB_24, LAB_24])


def test_access_grants_count_toward_quota_and_shared_accounts_are_refused(env: Env) -> None:
    grant = {
        "principal": "trainee-1",
        "role": "trainee",
        "kind": "user_vpn",
        "protocol": "wireguard",
        "targets": ["jump"],
    }
    rec = env.reservations.reserve(request(access_grants=[grant]), actor="a").record
    assert rec.reservation.quota.access_grants == 1
    with pytest.raises(DomainValidationError) as err:
        env.reservations.reserve(
            request(window=window(5, 6), access_grants=[grant, dict(grant, targets=["web"])]),
            actor="a",
        )
    assert "duplicate_access_grant" in {e["type"] for e in err.value.details["errors"]}
    assert len(env.reservations.list()) == 1
    with pytest.raises(PolicyDeniedError) as err:
        env.reservations.reserve(request(tenant="tenant-small", access_grants=[grant]), actor="s")
    assert err.value.details["dimensions"] == ["access_grants"]


# ---------------------------------------- rework round 1: review findings and nits


def test_appliance_interface_claims_count_toward_the_dut_quota(store_factory: StoreFactory) -> None:
    # Finding 2: a tenant with zero DUT quota must not occupy a DUT through an interface.
    store = store_factory()
    env = build_env(store)
    quotas = StaticQuotaLimits(
        {"tenant-a": QuotaRequest(vcpu=1000, memory_mb=1000, storage_gb=1000, physical_duts=0)}
    )
    svc = ReservationService(
        inventory=env.inventory,
        store=store,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        quotas=quotas,
        approvals=NoApprovalRequired(),
    )
    with pytest.raises(PolicyDeniedError) as err:
        svc.reserve(request(resources=[DUT_1]), actor="x")
    assert err.value.details["dimensions"] == ["physical_duts"]

    iface = {"kind": "appliance_interface", "resource_id": "dut-1-e1"}
    with pytest.raises(PolicyDeniedError) as err:
        svc.reserve(request(resources=[iface]), actor="x")
    assert err.value.details["dimensions"] == ["physical_duts"]
    assert err.value.details["requested"]["physical_duts"] == 1
    # nothing was locked, so the DUT is still free under a quota that allows it
    assert svc.list() == ()
    env.reservations.reserve(request(resources=[iface]), actor="a")


def test_distinct_duts_touched_by_interfaces_set_the_dut_quota(store_factory: StoreFactory) -> None:
    # The DUT is charged exactly once: a one-DUT quota still admits its interface claim.
    store = store_factory()
    env = build_env(store)
    quotas = StaticQuotaLimits(
        {"tenant-a": QuotaRequest(vcpu=1000, memory_mb=1000, storage_gb=1000, physical_duts=1)}
    )
    svc = ReservationService(
        inventory=env.inventory,
        store=store,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        quotas=quotas,
        approvals=NoApprovalRequired(),
    )
    rec = svc.reserve(
        request(resources=[{"kind": "appliance_interface", "resource_id": "dut-1-e1"}]),
        actor="a",
    ).record
    assert rec.reservation.quota.physical_duts == 1


@pytest.mark.parametrize("reason", ["password=hunter2", "-----BEGIN RSA PRIVATE KEY-----"])
def test_secret_shaped_close_reason_is_rejected_and_nothing_changes(env: Env, reason: str) -> None:
    # Finding 3: a forbidden reason must never reach storage; the failure is audited.
    rec = env.reservations.reserve(request(allocations=[LAB_24]), actor="a").record
    before = _snapshot(env)
    with pytest.raises(DomainValidationError) as err:
        env.reservations.release(rec.id, actor="a", reason=reason)
    assert err.value.code in {"secret_value_forbidden", "provider_command_forbidden"}
    assert "hunter2" not in str(err.value.details) and "hunter2" not in str(err.value)

    reread = env.reservations.get(rec.id)
    assert reread.is_held and reread.close_reason is None
    assert _snapshot(env) == before

    (failed,) = env.audit.find(action="reservation.release", outcome=AuditOutcome.FAILURE)
    assert failed.details["error"] == err.value.code
    assert "hunter2" not in str(failed.details)

    # a clean reason still releases
    released = env.reservations.release(rec.id, actor="a")
    assert released.state is ReservationState.RELEASED


def test_secret_shaped_reject_reason_is_refused(env: Env) -> None:
    gated = build_env(env.store, approvals=RequireApproval(), clock=env.clock, ids=env.ids)
    rec = gated.reservations.reserve(request(resources=[DUT_1]), actor="a").record
    with pytest.raises(DomainValidationError):
        gated.reservations.reject(rec.id, actor="sec", reason="enable secret 0 cisco123")
    assert gated.reservations.get(rec.id).is_held
    assert gated.reservations.get(rec.id).reservation.approval_status is ApprovalStatus.PENDING


def test_maintenance_check_includes_the_grace_period(env: Env) -> None:
    # Nit 6: a window whose grace runs into a maintenance window is rejected, like the
    # licence check. Maintenance at [BASE+10d, BASE+11d); this window ends just before it
    # but its one-hour grace reaches in.
    start = 24 * 10 - 1
    with pytest.raises(ConflictError) as err:
        env.reservations.reserve(
            request(window=window(start, 24 * 10), expiry={"grace_seconds": 7200}),
            actor="a",
        )
    assert err.value.code == "site_maintenance"
    # without the grace reaching in, the same window is fine
    env.reservations.reserve(request(window=window(start, 24 * 10)), actor="a")


def test_windows_that_start_in_the_past_are_rejected(env: Env) -> None:
    # Nit 7: creation requires a future window (per the module docstring).
    env.clock.set(BASE + timedelta(hours=2))
    with pytest.raises(DomainValidationError) as err:
        env.reservations.reserve(request(window=window(0, 6)), actor="a")  # started at BASE+0
    assert err.value.code == "window_in_past"
    assert env.reservations.list() == ()
    # a window that starts now or later is accepted
    env.reservations.reserve(request(window=window(2, 6)), actor="a")


def test_release_guards_against_the_wrong_reservation(env: Env) -> None:
    # Added guard (nit 4): expected_reservation_id refuses releasing another run's allocation.
    a = env.reservations.reserve(request(allocations=[LAB_24]), actor="a")
    (alloc,) = a.allocations
    with pytest.raises(ConflictError) as err:
        env.allocations.release(alloc.id, actor="a", expected_reservation_id="res_other1")
    assert err.value.code == "allocation_reservation_mismatch"
    assert env.allocations.get(alloc.id).is_live
    # the correct reservation id releases it
    done = env.allocations.release(alloc.id, actor="a", expected_reservation_id=a.record.id)
    assert not done.is_live


def test_dynamic_quota_limits_applies_live_changes_without_revoking_held_reservations(
    store_factory: StoreFactory,
) -> None:
    current = {"tenants": {"acme": QuotaRequest(vcpu=6, memory_mb=8192, storage_gb=100)}}
    fallback = StaticQuotaLimits(
        {"fallback-tenant": QuotaRequest(vcpu=4, memory_mb=8192, storage_gb=100)}
    )
    dynamic = DynamicQuotaLimits(lambda: current["tenants"], fallback=fallback)
    base_env = build_env(store_factory())
    svc = ReservationService(
        inventory=base_env.inventory,
        store=base_env.store,
        clock=base_env.clock,
        ids=base_env.ids,
        audit=base_env.audit,
        quotas=dynamic,
        approvals=NoApprovalRequired(),
    )

    # Fallback tenant is denied while explicit tenant_quotas is non-empty; unlisted is denied
    with pytest.raises(PolicyDeniedError) as err_unlisted:
        svc.reserve(request(tenant="globex", compute={"vcpu": 1}), actor="g")
    assert err_unlisted.value.code == "quota_undefined"

    held = svc.reserve(request(tenant="acme", compute={"vcpu": 5}), actor="a").record
    assert held.state is ReservationState.HELD

    # Lowering quota below held usage does NOT revoke held reservation, and blocks next request
    current["tenants"] = {"acme": QuotaRequest(vcpu=2, memory_mb=8192, storage_gb=100)}
    assert svc.get(held.id).state is ReservationState.HELD
    with pytest.raises(PolicyDeniedError) as err_over:
        svc.reserve(request(tenant="acme", compute={"vcpu": 1}), actor="a")
    assert err_over.value.code == "quota_exceeded"

    # Empty configured quotas fall back to fallback bundle limits
    current["tenants"] = {}
    assert svc.reserve(request(tenant="fallback-tenant", compute={"vcpu": 2}), actor="f").created
