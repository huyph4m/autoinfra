"""Acceptance 4: submitting the same provision request twice yields one workflow and one
resource set (safety invariant 4)."""

from __future__ import annotations

from cyberrange.domain import RangeState
from cyberrange.workflow import WorkflowKind, WorkflowStatus

from .topologies import approved, inline_topology
from .world import World


def test_second_provision_reuses_the_workflow_and_allocates_nothing(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan

    first = world.lifecycle.provision(plan, actor="operator")
    inventory_after_first = world.provider().snapshot()

    second = world.lifecycle.provision(plan, actor="operator")

    assert first.workflow.id == second.workflow.id, "one workflow, not two"
    assert second.state is RangeState.ACTIVE
    assert second.range.id == first.range.id, "one range"
    # Exactly one provision workflow exists for the reservation.
    assert (
        len([w for w in world.wf_store.list_workflows() if w.kind is WorkflowKind.PROVISION]) == 1
    )
    # No second resource set: provider inventory is byte-for-byte unchanged.
    assert world.provider().snapshot() == inventory_after_first


def test_engine_create_provision_is_idempotent(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    a = world.engine.create_provision(plan, actor="operator")
    b = world.engine.create_provision(plan, actor="operator", idempotency_key="k-99")
    assert a.id == b.id
    world.engine.run(a.id)
    created = len(world.provider().inventory(plan.reservation_id))
    # Running the same workflow again performs no further side effects.
    world.engine.run(a.id)
    assert len(world.provider().inventory(plan.reservation_id)) == created


def test_every_step_runs_exactly_once_on_the_provider(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    result = world.lifecycle.provision(plan, actor="operator")
    assert result.workflow.status is WorkflowStatus.SUCCEEDED
    # Each creating idempotency key maps to at most one provider resource.
    by_key: dict[str, int] = {}
    for resource in world.provider().inventory(plan.reservation_id):
        if resource.idempotency_key is not None:
            by_key[resource.idempotency_key] = by_key.get(resource.idempotency_key, 0) + 1
    assert by_key and all(count == 1 for count in by_key.values())
