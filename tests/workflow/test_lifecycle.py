"""Range lifecycle: reset, expiry, access-revocation ordering and input screening."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

import pytest

from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import DomainValidationError, RangeState
from cyberrange.inventory import ReservationState

from .conftest import Backend
from .topologies import approved, inline_topology, pair_topology
from .world import World


def test_reset_reverts_workloads_and_returns_to_active(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    assert provisioned.state is RangeState.ACTIVE
    before = len([c for c in world.provider().calls if c.operation == "compute.workload.revert"])

    world.lifecycle.reset(provisioned.range.id, actor="operator")

    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ACTIVE
    reverts = [c for c in world.provider().calls if c.operation == "compute.workload.revert"]
    assert len(reverts) - before == len(provisioned.range.checkpoint.workloads)


def test_reset_requires_an_active_range(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    world.lifecycle.teardown(provisioned.range.id, actor="operator")
    with pytest.raises(Exception) as exc:
        world.lifecycle.reset(provisioned.range.id, actor="operator")
    assert "range_not_active" in str(exc.value) or "not active" in str(exc.value)


def test_expiry_tears_down_the_range(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")

    # Advance past the reservation window and grace, then run the expiry sweep.
    world.clock.advance(delta=timedelta(days=2))
    results = world.lifecycle.expire_due(actor="system")

    assert len(results) == 1
    assert results[0].state is RangeState.ARCHIVED
    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ARCHIVED
    assert world.provider().inventory(plan.reservation_id) == ()
    assert world.reservations.get(plan.reservation_id).state is ReservationState.EXPIRED
    assert world.allocations.list(reservation_id=plan.reservation_id) == ()


def test_expiry_is_a_no_op_when_nothing_is_due(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    world.lifecycle.provision(plan, actor="operator")
    assert world.lifecycle.expire_due(actor="system") == ()


def test_access_is_revoked_before_the_reservation_frees_addresses(backend: Backend) -> None:
    class RecordingRevoker:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def revoke(self, *, reservation_id: str, correlation_id: str, actor: str) -> Sequence[str]:
            self.calls.append(reservation_id)
            return ("grt_mock",)

    revoker = RecordingRevoker()
    world = backend.world(access_revoker=revoker)
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")

    world.lifecycle.teardown(provisioned.range.id, actor="operator")

    assert revoker.calls == [plan.reservation_id], "access was revoked exactly once"
    actions = [e.action for e in world.audit.events]
    # The access revocation is audited before the reservation release frees addresses
    # (safety invariant 7): revoke access before releasing addresses.
    assert actions.index("range.access.revoke") < actions.index("reservation.release")


@pytest.mark.parametrize("actor", ["bad actor!", "", "a@b"])
def test_malformed_actor_is_rejected_before_any_state_change(world: World, actor: str) -> None:
    plan = world.compile(approved(pair_topology())).plan
    before = world.provider().snapshot()
    with pytest.raises(DomainValidationError):
        world.lifecycle.provision(plan, actor=actor)
    assert world.provider().snapshot() == before, "no side effect on a rejected actor"
    assert world.wf_store.list_workflows() == ()


def test_secret_shaped_teardown_reason_is_rejected(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    with pytest.raises(DomainValidationError):
        world.lifecycle.teardown(provisioned.range.id, actor="operator", reason="password=hunter2")
    # The range was not torn down.
    assert world.lifecycle.range_state(provisioned.range.id) is RangeState.ACTIVE
    assert world.provider().inventory(plan.reservation_id) != ()


def test_teardown_of_an_archived_range_is_an_idempotent_no_op(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    first = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert first.state is RangeState.ARCHIVED

    again = world.lifecycle.teardown(provisioned.range.id, actor="operator")
    assert again.state is RangeState.ARCHIVED
    assert again.workflow.id == first.workflow.id
    assert world.provider().inventory(plan.reservation_id) == ()


def test_stopped_teardown_keeps_the_range_in_teardown_with_the_reservation_held(
    world: World,
) -> None:
    plan = world.compile(approved(pair_topology())).plan
    provisioned = world.lifecycle.provision(plan, actor="operator")
    world.provider().faults.inject(
        FaultMode.FAIL,
        operation="compute.workload.delete",
        times=99,
        reservation_id=plan.reservation_id,
    )
    result = world.lifecycle.teardown(provisioned.range.id, actor="operator")

    assert result.state is RangeState.TEARDOWN
    assert result.reservation_released is False
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert result.workflow.operator_actions and result.workflow.residual_resource_ids
