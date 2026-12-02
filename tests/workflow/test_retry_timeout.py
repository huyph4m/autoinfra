"""Acceptance 5: retries stop at the budget; a step timeout triggers compensation
(plan §9 "retry only within budget, execute approved compensation")."""

from __future__ import annotations

from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import RangeState
from cyberrange.workflow import StepStatus, WorkflowKind, WorkflowStatus

from .topologies import approved, pair_topology
from .world import World

SEGMENT_OP = "network.segment.create"


def _calls(world: World, operation: str) -> int:
    return sum(1 for c in world.provider().calls if c.operation == operation)


def _step_record(world: World, workflow_id: str, operation: str):
    return next(s for s in world.wf_store.steps(workflow_id) if s.operation == operation)


def test_retries_stop_at_the_budget(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    budget = next(s.retry_max_attempts for s in plan.steps if s.operation == SEGMENT_OP)
    assert budget == 3
    world.provider().faults.inject(
        FaultMode.FAIL, operation=SEGMENT_OP, times=99, reservation_id=plan.reservation_id
    )

    result = world.lifecycle.provision(plan, actor="operator")

    assert result.state is RangeState.INVALID
    assert result.workflow.status is WorkflowStatus.COMPENSATED
    # The segment op was attempted exactly `budget` times, then the engine gave up.
    assert _calls(world, SEGMENT_OP) == budget
    # It backed off between attempts (budget - 1 sleeps of the manifest backoff).
    assert world.clock.sleeps.count(1.0) >= budget - 1
    assert world.provider().inventory(plan.reservation_id) == ()
    failed = _step_record(world, result.workflow.id, SEGMENT_OP)
    assert failed.status is StepStatus.FAILED and failed.attempts == budget


def test_step_timeout_triggers_compensation(world: World) -> None:
    plan = world.compile(approved(pair_topology())).plan
    world.provider().faults.inject(
        FaultMode.TIMEOUT, operation=SEGMENT_OP, times=99, reservation_id=plan.reservation_id
    )

    result = world.lifecycle.provision(plan, actor="operator")

    assert result.state is RangeState.INVALID
    assert result.workflow.status is WorkflowStatus.COMPENSATED
    # The step timed out on every attempt up to the budget, then compensation removed the
    # resource the timed-out call had actually created -> zero resources remain.
    assert _calls(world, SEGMENT_OP) == 3
    failed = _step_record(world, result.workflow.id, SEGMENT_OP)
    assert failed.status is StepStatus.COMPENSATED
    assert world.provider().inventory(plan.reservation_id) == ()


def test_single_timeout_recovers_on_retry_without_duplicating(world: World) -> None:
    """One timeout, then a clean retry on the same key completes the work once."""
    plan = world.compile(approved(pair_topology())).plan
    world.provider().faults.inject(
        FaultMode.TIMEOUT, operation=SEGMENT_OP, times=1, reservation_id=plan.reservation_id
    )
    workflow = world.engine.create_provision(plan, actor="operator")
    final = world.engine.run(workflow.id)
    assert final.status is WorkflowStatus.SUCCEEDED
    segments = [r for r in world.provider().inventory(plan.reservation_id) if r.kind == "segment"]
    assert len(segments) == 1, "the retried create did not duplicate the segment"
    assert workflow.kind is WorkflowKind.PROVISION


def test_non_retryable_failure_is_attempted_once(world: World) -> None:
    """A non-retryable receipt (a rejection) is not retried: one attempt, then compensate."""
    plan = world.compile(approved(pair_topology())).plan
    seg = next(s for s in plan.steps if s.operation == SEGMENT_OP)
    # Pre-create a conflicting resource of the same name so the create is REJECTED
    # (resource_conflict, retryable=False) rather than a retryable provider error.
    world.provider().add(
        kind="segment",
        name=seg.target,
        reservation_id=plan.reservation_id,
        idempotency_key="pre-existing",
    )

    result = world.lifecycle.provision(plan, actor="operator")

    assert result.state is RangeState.INVALID
    record = _step_record(world, result.workflow.id, SEGMENT_OP)
    assert record.status is StepStatus.FAILED
    assert record.attempts == 1, "a non-retryable failure is attempted exactly once"
    assert record.error_code == "resource_conflict"
    assert _calls(world, SEGMENT_OP) == 1
    assert world.clock.sleeps == (), "no back-off for a non-retryable failure"
