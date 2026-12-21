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


def test_status_reports_ordered_stages_and_every_topology_component_while_provisioning(
    stack: Stack,
) -> None:
    iid, (engine, workflow) = begin(stack)

    first = stack.instances.status(TENANT, iid)
    assert first.stages
    # Canonical PlanStage order: segments before compute before bootstrap before readiness
    stage_names = [st.stage for st in first.stages]
    assert [st.order for st in first.stages] == list(range(1, len(stage_names) + 1))
    assert stage_names.index("segments") < stage_names.index("compute")
    assert stage_names.index("compute") < stage_names.index("bootstrap")
    assert stage_names.index("bootstrap") < stage_names.index("readiness")
    assert all(st.status == "pending" for st in first.stages)

    # Every topology node AND non-node provisioning component (readiness, links) is tracked
    comp_ids = {c.id for c in first.components}
    expected_nodes = set(stack.instances.record(TENANT, iid).nodes)
    assert expected_nodes <= comp_ids
    assert any(c.kind == "readiness" for c in first.components)
    # Every timeline step is mapped to a known component
    assert all(line.component_id in comp_ids for line in first.timeline)
    assert all(line.family is not None for line in first.timeline)

    node_comps = [c for c in first.components if c.kind == "node"]
    assert all(
        c.node_type is not None and c.role is not None and c.plane is not None for c in node_comps
    )
    assert all(c.progress_percent == 0 for c in node_comps)

    saw_partial_stage = False
    while not workflow.status.terminal:
        workflow = engine.tick(workflow.id)
        snap = stack.instances.status(TENANT, iid)
        stage_states = {st.status for st in snap.stages}
        if "running" in stage_states or ("succeeded" in stage_states and "pending" in stage_states):
            saw_partial_stage = True

    assert saw_partial_stage

    done = stack.instances.status(TENANT, iid)
    assert all(st.status == "succeeded" and st.succeeded == st.steps for st in done.stages)
    for comp in done.components:
        assert comp.state.value == "succeeded"
        assert comp.progress_percent == 100
        assert comp.succeeded == comp.steps
        assert comp.stages
        assert all(st.status == "succeeded" for st in comp.stages)
        assert comp.current_stage == comp.stages[-1].stage

    # Stream step events carry stage (and target when present)
    step_events = [
        e for e in stack.instances.events(TENANT, iid, limit=1000) if e.kind.value == "step"
    ]
    assert step_events
    assert all("stage" in e.data for e in step_events)
    assert any("target" in e.data for e in step_events)


def test_component_stage_failure_surfaces_error_code_and_operator_action(stack: Stack) -> None:
    iid, (_, workflow) = begin(stack)
    nodes = stack.instances.record(TENANT, iid).nodes
    steps = stack.services.workflow_store.steps(workflow.id)
    victim = next(s for s in steps if node_of(s.target, nodes) is not None)
    victim_node = node_of(victim.target, nodes)
    assert victim_node is not None

    stack.services.workflow_store.update_step(
        victim.evolve(
            status=StepStatus.FAILED,
            error_code="vm_clone_failed",
            operator_action="Verify vCenter datastore free space",
        )
    )

    snap = stack.instances.status(TENANT, iid)
    comp = next(c for c in snap.components if c.id == victim_node)
    assert comp.state.value == "failed"
    assert comp.current_stage == victim.stage
    assert comp.current_operation == victim.operation
    assert comp.error_code == "vm_clone_failed"
    assert comp.operator_action == "Verify vCenter datastore free space"

    comp_stage = next(st for st in comp.stages if st.stage == victim.stage)
    assert comp_stage.status == "failed"
    assert comp_stage.error_code == "vm_clone_failed"

    overall_stage = next(st for st in snap.stages if st.stage == victim.stage)
    assert overall_stage.status == "failed"
    assert overall_stage.error_code == "vm_clone_failed"

    node_row = next(n for n in snap.nodes if n.node == victim_node)
    assert node_row.current_stage == victim.stage
    assert node_row.error_code == "vm_clone_failed"


def test_teardown_stages_and_no_secret_leak_in_component_monitoring(stack: Stack) -> None:
    iid = stack.launched()
    stack.instances.teardown(TENANT, iid, actor=OWNER.id, reason="closeout")

    snap = stack.instances.status(TENANT, iid)
    assert snap.workflow is not None and snap.workflow.kind == "teardown"
    assert snap.stages
    stage_names = [st.stage for st in snap.stages]
    assert "remove_workloads" in stage_names
    assert "release_networks" in stage_names
    assert stage_names.index("remove_workloads") < stage_names.index("release_networks")
    assert all(st.status == "succeeded" for st in snap.stages)
    assert snap.components
    # Ensure no raw secret markers appear anywhere in projected monitoring records
    rendered = repr(snap)
    assert "BEGIN PRIVATE KEY" not in rendered
    assert "BEGIN OPENSSH PRIVATE KEY" not in rendered
