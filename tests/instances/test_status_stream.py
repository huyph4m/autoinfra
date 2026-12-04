"""Acceptance 5: per-node state for a running workflow, and the stream delivers each change."""

from __future__ import annotations

from typing import Any

from cyberrange.instances.observer import node_of
from cyberrange.workflow import StepStatus

from .conftest import OWNER, TENANT, Stack


def begin(stack: Stack) -> tuple[str, Any]:
    """Accept a launch and create its provision workflow without running it (a workflow that
    is in progress, advanced one step at a time by the test)."""
    ticket = stack.launch(OWNER)
    iid = ticket.instance.id
    plan = stack.instances._plans.get(ticket.instance.reservation_id)  # type: ignore[attr-defined]
    engine = stack.services.lifecycle._engine  # type: ignore[attr-defined]
    workflow = engine.create_provision(plan, actor=OWNER.id)
    return iid, (engine, workflow)


def states(stack: Stack, iid: str) -> dict[str, str]:
    return {n.node: n.state.value for n in stack.instances.status(TENANT, iid).nodes}


def test_status_reports_each_node_while_the_workflow_runs(stack: Stack) -> None:
    iid, (engine, workflow) = begin(stack)

    first = stack.instances.status(TENANT, iid)
    assert first.workflow is not None and first.workflow.kind == "provision"
    assert set(states(stack, iid).values()) == {"pending"}
    assert len(first.timeline) > 1

    seen: list[dict[str, str]] = []
    while not workflow.status.terminal:
        workflow = engine.tick(workflow.id)
        seen.append(states(stack, iid))

    kinds = {s for snapshot in seen for s in snapshot.values()}
    assert {"pending", "succeeded"} <= kinds  # in-between snapshots mixed the two
    assert any(len(set(snapshot.values())) > 1 for snapshot in seen)
    assert set(states(stack, iid).values()) == {"succeeded"}
    assert all(line.status == "succeeded" for line in stack.instances.status(TENANT, iid).timeline)


def test_a_failed_step_marks_its_node_failed(stack: Stack) -> None:
    iid, (_, workflow) = begin(stack)
    nodes = stack.instances.record(TENANT, iid).nodes
    steps = stack.services.workflow_store.steps(workflow.id)
    victim = next(s for s in steps if node_of(s.target, nodes) is not None)
    stack.services.workflow_store.update_step(
        victim.evolve(status=StepStatus.FAILED, error_code="boom")
    )
    failed = [n for n, state in states(stack, iid).items() if state == "failed"]
    assert failed == [node_of(victim.target, nodes)]
    last = [e for e in stack.instances.events(TENANT, iid, limit=1000) if e.kind.value == "node"]
    assert last[-1].data["to"] == "failed"


def test_the_stream_delivers_every_change_in_order(stack: Stack) -> None:
    iid, (engine, workflow) = begin(stack)
    while not workflow.status.terminal:
        workflow = engine.tick(workflow.id)

    events = stack.instances.events(TENANT, iid, limit=1000)
    seqs = [e.seq for e in events]
    assert seqs == list(range(1, len(seqs) + 1))  # gapless, ordered
    step_events = [e for e in events if e.kind.value == "step"]
    steps = stack.services.workflow_store.steps(workflow.id)
    for step in steps:  # every step reached its final status on the stream
        mine = [e.data["status"] for e in step_events if e.data["step_id"] == step.step_id]
        assert mine and mine[-1] == "succeeded"
    node_changes = [e for e in events if e.kind.value == "node"]
    final = {}
    for e in node_changes:
        final[e.data["node"]] = e.data["to"]
    assert set(final.values()) == {"succeeded"}
    assert set(final) == set(stack.instances.record(TENANT, iid).nodes)


def test_a_client_resumes_after_the_last_sequence_it_saw(stack: Stack) -> None:
    iid = stack.launched()
    everything = stack.instances.events(TENANT, iid, limit=1000)
    assert len(everything) > 3
    cut = everything[2].seq
    rest = stack.instances.events(TENANT, iid, after=cut, limit=1000)
    assert [e.seq for e in rest] == [e.seq for e in everything if e.seq > cut]
    assert stack.instances.events(TENANT, iid, after=everything[-1].seq) == ()


def test_state_transitions_are_on_the_stream(stack: Stack) -> None:
    iid = stack.launched()
    stack.instances.suspend(TENANT, iid, actor=OWNER.id)
    changes = [
        (e.data["from"], e.data["to"])
        for e in stack.instances.events(TENANT, iid, limit=1000)
        if e.kind.value == "state"
    ]
    assert changes[-1][1] == "suspended"
    assert any(to == "active" for _, to in changes)
