"""Store behaviour shared by the in-memory and sqlite implementations: round-trips,
idempotent lookup, insert/update guards and durable reopen."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.domain import ConflictError, InvariantViolationError
from cyberrange.workflow import (
    SqliteWorkflowStore,
    WorkflowKind,
    WorkflowStatus,
)
from cyberrange.workflow.model import StepStatus

from .conftest import Backend
from .topologies import approved, inline_topology
from .world import World


def _provisioned(world: World):
    plan = world.compile(approved(inline_topology())).plan
    result = world.lifecycle.provision(plan, actor="operator")
    return plan, result


def test_workflow_and_steps_round_trip(world: World) -> None:
    plan, result = _provisioned(world)
    workflow = world.wf_store.get_workflow(result.workflow.id)
    assert workflow is not None and workflow.status is WorkflowStatus.SUCCEEDED
    steps = world.wf_store.steps(workflow.id)
    assert steps and all(s.status is StepStatus.SUCCEEDED for s in steps)
    # The plan is persisted and reloads identically.
    assert world.wf_store.load_plan(workflow.id).compute_hash() == plan.compute_hash()


def test_find_workflow_by_reservation_and_kind(world: World) -> None:
    _, result = _provisioned(world)
    found = world.wf_store.find_workflow(
        reservation_id=result.workflow.reservation_id, kind=WorkflowKind.PROVISION
    )
    assert found is not None and found.id == result.workflow.id
    assert (
        world.wf_store.find_workflow(
            reservation_id=result.workflow.reservation_id, kind=WorkflowKind.TEARDOWN
        )
        is None
    )


def test_duplicate_workflow_id_is_refused(world: World) -> None:
    _, result = _provisioned(world)
    workflow = world.wf_store.get_workflow(result.workflow.id)
    plan = world.wf_store.load_plan(result.workflow.id)
    with pytest.raises(ConflictError):
        world.wf_store.create_workflow(workflow, plan, ())


def test_update_missing_records_raise(world: World) -> None:
    _provisioned(world)
    ranges = world.wf_store.list_ranges()
    bogus = ranges[0].evolve(id="rng_999999")
    with pytest.raises(InvariantViolationError):
        world.wf_store.update_range(bogus)


def test_range_and_transitions_round_trip(world: World) -> None:
    _, result = _provisioned(world)
    stored = world.wf_store.get_range(result.range.id)
    assert stored is not None and stored.checkpoint is not None
    history = world.wf_store.transitions(result.range.id)
    assert [t.to_state for t in history][-1] == "active"
    # Sequences are gap-free and in order.
    assert [t.sequence for t in history] == list(range(1, len(history) + 1))


def test_sqlite_store_survives_reopen(tmp_path: Path) -> None:
    from cyberrange.inventory import InMemoryInventoryStore

    from .world import build_world

    path = tmp_path / "wf.db"
    store = SqliteWorkflowStore(path)
    world = build_world(store, InMemoryInventoryStore())
    _, result = _provisioned(world)
    workflow_id = result.workflow.id
    range_id = result.range.id
    store.close()

    reopened = SqliteWorkflowStore(path)
    assert reopened.get_workflow(workflow_id).status is WorkflowStatus.SUCCEEDED
    assert len(reopened.steps(workflow_id)) > 0
    assert reopened.get_range(range_id).checkpoint is not None
    assert reopened.transitions(range_id)[-1].to_state == "active"
    reopened.close()


def test_backends_agree(backend: Backend) -> None:
    """The same sequence yields the same observable workflow/step states on both stores."""
    world = backend.world()
    _, result = _provisioned(world)
    steps = world.wf_store.steps(result.workflow.id)
    assert {s.status for s in steps} == {StepStatus.SUCCEEDED}
