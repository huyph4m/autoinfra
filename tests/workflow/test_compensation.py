"""Acceptance 2: for a fault injected at each plan step in turn, the workflow compensates
and leaves zero resources, or stops with explicit operator actions listing exactly what
remains (safety invariants 3 and 4; plan §9)."""

from __future__ import annotations

from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import RangeState
from cyberrange.workflow import WorkflowStatus

from .conftest import Backend
from .topologies import approved, inline_topology, pair_topology
from .world import World


def _nth_for_step(plan, index: int) -> int:
    op = plan.steps[index].operation
    return 1 + sum(1 for j in range(index) if plan.steps[j].operation == op)


def test_fault_at_each_step_compensates_to_zero(backend: Backend) -> None:
    reference = backend.world().compile(approved(inline_topology())).plan
    step_count = len(reference.steps)

    for index in range(step_count):
        world = backend.world()
        plan = world.compile(approved(inline_topology())).plan
        op = plan.steps[index].operation
        world.provider().faults.inject(
            FaultMode.FAIL,
            operation=op,
            nth=_nth_for_step(plan, index),
            times=5,
            reservation_id=plan.reservation_id,
        )

        result = world.lifecycle.provision(plan, actor="operator")
        owned = world.provider().inventory(plan.reservation_id)

        assert result.state is RangeState.INVALID, f"step {index} ({op})"
        if result.workflow.status is WorkflowStatus.COMPENSATED:
            assert owned == (), f"step {index} ({op}) should leave zero resources"
            # A full rollback also releases the reservation's allocations.
            assert world.allocations.list(reservation_id=plan.reservation_id) == ()
        else:
            assert result.workflow.status is WorkflowStatus.STOPPED, f"step {index} ({op})"
            assert result.workflow.operator_actions
            assert set(result.workflow.residual_resource_ids) == {r.id for r in owned}


def test_compensation_that_cannot_finish_stops_with_operator_actions(world: World) -> None:
    """When rollback itself cannot remove everything, the workflow stops in a safe state
    and names exactly what remains (plan §9 "surface a clear operator action")."""
    plan = world.compile(approved(pair_topology())).plan
    # Fail a bootstrap step to trigger compensation, and make the segment's rollback fail.
    world.provider().faults.inject(
        FaultMode.FAIL,
        operation="compute.workload.power_on",
        times=5,
        reservation_id=plan.reservation_id,
    )
    world.provider().faults.inject(
        FaultMode.FAIL_ON_CLEANUP,
        operation="network.segment.delete",
        times=9,
        reservation_id=plan.reservation_id,
    )

    result = world.lifecycle.provision(plan, actor="operator")

    assert result.state is RangeState.INVALID
    assert result.workflow.status is WorkflowStatus.STOPPED
    owned = world.provider().inventory(plan.reservation_id)
    assert owned, "a residual segment remains"
    assert set(result.workflow.residual_resource_ids) == {r.id for r in owned}
    # The operator action names the residual resource(s) and the compensation that failed.
    actions = result.workflow.operator_actions
    assert actions and any(a.resource_ids for a in actions)
    assert all(r.kind == "segment" for r in owned)


def test_a_failed_provision_never_touches_another_reservation(world: World) -> None:
    """Compensation acts only on the failing reservation's resources (invariant 3)."""
    # Provision one range fully.
    plan_a = world.compile(approved(pair_topology())).plan
    world.lifecycle.provision(plan_a, actor="operator")
    keep = world.provider().snapshot()

    # A second range fails mid-provision and rolls back.
    plan_b = world.compile(
        approved(pair_topology(), revision_id="rev_t13b", topology_id="top_t13b")
    ).plan
    world.provider().faults.inject(
        FaultMode.FAIL,
        operation="network.port.bind",
        times=5,
        reservation_id=plan_b.reservation_id,
    )
    result = world.lifecycle.provision(plan_b, actor="operator")

    assert result.state is RangeState.INVALID
    assert world.provider().inventory(plan_b.reservation_id) == ()
    # Range A's resources are untouched.
    for rid, resource in keep.items():
        assert world.provider().find(rid) == resource
