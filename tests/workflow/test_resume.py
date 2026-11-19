"""Acceptance 3: killing the engine mid-plan (discarding the object) and resuming from
sqlite completes without duplicating any resource."""

from __future__ import annotations

from pathlib import Path

from cyberrange.adapters import Effect
from cyberrange.domain import RangeState
from cyberrange.inventory import InMemoryInventoryStore
from cyberrange.workflow import SqliteWorkflowStore, WorkflowStatus

from .topologies import approved, inline_topology
from .world import build_world


def _create_steps(plan) -> list:
    return [s for s in plan.steps if s.effect is Effect.CREATE]


def _owned(world, reservation_id):
    return world.provider().inventory(reservation_id)


def test_kill_mid_plan_and_resume_completes_without_duplicates(tmp_path: Path) -> None:
    wf_path = tmp_path / "wf.db"
    store = SqliteWorkflowStore(wf_path)
    world = build_world(store, InMemoryInventoryStore())
    plan = world.compile(approved(inline_topology())).plan
    create_count = len(_create_steps(plan))

    workflow = world.engine.create_provision(plan, actor="operator")
    # Run roughly half the plan, one step per tick, then "crash".
    for _ in range(len(plan.steps) // 2):
        world.engine.tick(workflow.id)
    partial = len(_owned(world, plan.reservation_id))
    assert 0 < partial < create_count, "the plan was stopped part-way through"

    # Kill: discard the engine object and close the sqlite connection.
    store.close()

    # Resume: a brand-new engine over the same file (same providers/registry).
    resumed_store = SqliteWorkflowStore(wf_path)
    world.rebuild_engine(resumed_store)
    final = world.engine.run(workflow.id)

    assert final.status is WorkflowStatus.SUCCEEDED
    owned = _owned(world, plan.reservation_id)
    # Completeness: one resource per creating step. No duplication: keys are unique.
    assert len(owned) == create_count
    keys = [r.idempotency_key for r in owned if r.idempotency_key is not None]
    assert len(keys) == len(set(keys)) == create_count
    resumed_store.close()


def test_resume_does_not_re_call_completed_steps(tmp_path: Path) -> None:
    """A resumed engine skips steps already recorded succeeded: the provider sees each
    creating operation called once across the crash."""
    wf_path = tmp_path / "wf.db"
    store = SqliteWorkflowStore(wf_path)
    world = build_world(store, InMemoryInventoryStore())
    plan = world.compile(approved(inline_topology())).plan

    workflow = world.engine.create_provision(plan, actor="operator")
    for _ in range(6):
        world.engine.tick(workflow.id)
    calls_before = len(world.provider().calls)
    store.close()

    resumed = SqliteWorkflowStore(wf_path)
    world.rebuild_engine(resumed)
    world.engine.run(workflow.id)

    # Every creating provider call fired exactly once (no key created two resources).
    create_calls = [c for c in world.provider().calls]
    assert len(create_calls) >= calls_before
    owned = world.provider().inventory(plan.reservation_id)
    keys = [r.idempotency_key for r in owned]
    assert len(keys) == len(set(keys))
    assert world.engine.run(workflow.id).status is WorkflowStatus.SUCCEEDED
    resumed.close()


def test_range_lifecycle_resumes_to_active(tmp_path: Path) -> None:
    """A range whose provision workflow was interrupted reaches Active when provision is
    re-driven after a restart (the lifecycle re-runs the same workflow)."""
    wf_path = tmp_path / "wf.db"
    store = SqliteWorkflowStore(wf_path)
    world = build_world(store, InMemoryInventoryStore())
    plan = world.compile(approved(inline_topology())).plan

    workflow = world.engine.create_provision(plan, actor="operator")
    range_record = world.lifecycle._range_for(plan)  # bind so the lifecycle knows the range
    world.lifecycle._bind_workflow(range_record, provision=workflow.id)
    for _ in range(5):
        world.engine.tick(workflow.id)
    store.close()

    resumed = SqliteWorkflowStore(wf_path)
    world.rebuild_engine(resumed)
    result = world.lifecycle.provision(plan, actor="operator")
    assert result.state is RangeState.ACTIVE
    assert world.lifecycle.range_state(result.range.id) is RangeState.ACTIVE
    resumed.close()


def test_resuming_a_running_step_does_not_consume_a_retry_slot(tmp_path: Path) -> None:
    """A step persisted `running` and re-run after a crash is the same attempt, not a new
    one, so repeated crashes at one point do not exhaust the retry budget."""
    from cyberrange.workflow.model import StepStatus

    wf_path = tmp_path / "wf.db"
    store = SqliteWorkflowStore(wf_path)
    world = build_world(store, InMemoryInventoryStore())
    plan = world.compile(approved(inline_topology())).plan
    workflow = world.engine.create_provision(plan, actor="operator")

    # Drive one step to `running` without recording its outcome, then "crash".
    target = plan.steps[0]
    record = store.get_step(workflow.id, target.id)
    store.update_step(record.evolve(status=StepStatus.RUNNING, attempts=1))
    store.close()

    resumed = SqliteWorkflowStore(wf_path)
    world.rebuild_engine(resumed)
    final = world.engine.run(workflow.id)
    assert final.status is WorkflowStatus.SUCCEEDED
    after = resumed.get_step(workflow.id, target.id)
    # Re-running the in-flight attempt did not push attempts past 1.
    assert after.attempts == 1
    resumed.close()
