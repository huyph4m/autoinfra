"""Engine-level behaviour: tick granularity, terminal no-ops, teardown-mode stop, and
dependency ordering."""

from __future__ import annotations

import pytest

from cyberrange.adapters.mock import FaultMode
from cyberrange.compiler import PlanStep
from cyberrange.workflow import WorkflowKind, WorkflowNotFoundError, WorkflowStatus
from cyberrange.workflow.model import StepStatus

from .topologies import approved, inline_topology, pair_topology
from .world import World


def test_tick_advances_one_step_at_a_time(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    workflow = world.engine.create_provision(plan, actor="operator")
    done_before = 0
    ticks = 0
    while world.engine.tick(workflow.id).status is not WorkflowStatus.SUCCEEDED:
        ticks += 1
        done = sum(1 for s in world.wf_store.steps(workflow.id) if s.status.done)
        assert done >= done_before  # monotonic progress
        done_before = done
        assert ticks <= len(plan.steps) + 2
    assert all(s.status is StepStatus.SUCCEEDED for s in world.wf_store.steps(workflow.id))


def test_run_on_a_terminal_workflow_is_a_no_op(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    workflow = world.engine.create_provision(plan, actor="operator")
    first = world.engine.run(workflow.id)
    created = world.provider().snapshot()
    second = world.engine.run(workflow.id)
    assert first.status is second.status is WorkflowStatus.SUCCEEDED
    assert world.provider().snapshot() == created


def test_unknown_workflow_raises(world: World) -> None:
    with pytest.raises(WorkflowNotFoundError):
        world.engine.run("wfl_404040")


def test_teardown_mode_stops_with_operator_actions_on_failure(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    world.engine.create_provision(plan, actor="operator")
    world.engine.run(world.engine.create_provision(plan, actor="operator").id)
    # Make the teardown's workload delete fail; teardown stops (no compensation to run).
    world.provider().faults.inject(
        FaultMode.FAIL,
        operation="compute.workload.delete",
        times=99,
        reservation_id=plan.reservation_id,
    )
    teardown = world.engine.create_teardown(plan, actor="operator")
    result = world.engine.run(teardown.id)
    assert result.kind is WorkflowKind.TEARDOWN
    assert result.status is WorkflowStatus.STOPPED
    assert result.operator_actions and result.residual_resource_ids


def test_steps_execute_in_dependency_order(world: World) -> None:
    """A segment is created before any port is bound to it (stage order honoured)."""
    plan = world.compile(approved(inline_topology())).plan
    world.lifecycle.provision(plan, actor="operator")
    order = [c.operation for c in world.provider().calls]
    first_segment = order.index("network.segment.create")
    first_bind = order.index("network.port.bind")
    first_power = order.index("compute.workload.power_on")
    assert first_segment < first_bind
    # A workload is created before it is powered on.
    assert order.index("compute.vm.clone") < first_power


def test_plan_steps_and_step_records_line_up(world: World) -> None:
    plan = world.compile(approved(inline_topology())).plan
    workflow = world.engine.create_provision(plan, actor="operator")
    records = world.wf_store.steps(workflow.id)
    assert [r.step_id for r in records] == [s.id for s in plan.steps]
    for record, step in zip(records, plan.steps, strict=True):
        assert isinstance(step, PlanStep)
        assert record.idempotency_key == step.idempotency_key
        assert record.operation == step.operation
