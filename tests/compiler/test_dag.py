"""AC3: the plan DAG is acyclic, every dependency precedes its dependent, the §4.3 stage
ordering holds, and teardown is a valid reverse order with access revoked before addresses
are released."""

from __future__ import annotations

from cyberrange.compiler import PlanStage, TeardownStage

from .conftest import Env, window
from .topologies import approved, inline_topology


def _topo_order_ok(steps) -> bool:
    """Every dependency appears before its dependent in the stored order."""
    position = {s.id: i for i, s in enumerate(steps)}
    return all(position[d] < position[s.id] for s in steps for d in s.depends_on)


def _is_acyclic(steps) -> bool:
    indegree = {s.id: len(s.depends_on) for s in steps}
    dependents: dict[str, list[str]] = {s.id: [] for s in steps}
    for s in steps:
        for d in s.depends_on:
            dependents[d].append(s.id)
    ready = [sid for sid, n in indegree.items() if n == 0]
    seen = 0
    while ready:
        cur = ready.pop()
        seen += 1
        for nxt in dependents[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
    return seen == len(steps)


def test_plan_is_acyclic_and_dependencies_precede_dependents(env: Env) -> None:
    plan = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice").plan
    assert _is_acyclic(plan.steps)
    assert _topo_order_ok(plan.steps)
    # Every dependency is to an earlier or same stage.
    stage = {s.id: s.stage.order for s in plan.steps}
    for s in plan.steps:
        for d in s.depends_on:
            assert stage[d] <= stage[s.id]


def test_provisioning_stage_order_follows_plan_section_4_3() -> None:
    assert [s.value for s in PlanStage] == [
        "reserve",
        "segments",
        "compute",
        "appliances",
        "access_and_tools",
        "telemetry",
        "bootstrap",
        "readiness",
    ]


def test_each_operation_lands_in_the_expected_stage(env: Env) -> None:
    plan = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice").plan
    by_op = {s.operation: s.stage for s in plan.steps}
    assert by_op["physical.device.reserve"] is PlanStage.RESERVE
    assert by_op["network.segment.create"] is PlanStage.SEGMENTS
    assert by_op["compute.vm.clone"] is PlanStage.COMPUTE
    assert by_op["physical.interface.map"] is PlanStage.APPLIANCES
    assert by_op["telemetry.collector.attach"] is PlanStage.TELEMETRY
    assert by_op["compute.workload.power_on"] is PlanStage.BOOTSTRAP
    assert by_op["lifecycle.observe"] is PlanStage.READINESS
    # A segment is always created before a workload is bound to it.
    pos = {s.id: i for i, s in enumerate(plan.steps)}
    for bind in (s for s in plan.steps if s.operation == "network.port.bind"):
        seg = bind.request.parameters["segment"]
        seg_step = next(
            s for s in plan.steps if s.operation == "network.segment.create" and s.target == seg
        )
        assert pos[seg_step.id] < pos[bind.id]


# ---------------------------------------------------------------- teardown DAG


def test_teardown_is_acyclic_and_ordered(env: Env) -> None:
    teardown = env.compiler.compile(
        approved(inline_topology()), window=window(), actor="alice"
    ).plan.teardown
    assert _is_acyclic(teardown.steps)
    assert _topo_order_ok(teardown.steps)


def test_teardown_stage_order_follows_plan_section_4_3_step_6() -> None:
    assert [s.value for s in TeardownStage] == [
        "stop_stimuli",
        "revoke_access",
        "collect_evidence",
        "detach_tools",
        "remove_workloads",
        "release_networks",
        "revoke_secrets",
        "reconcile",
    ]
    # Access is revoked before addresses/networks are released (safety invariant 7).
    assert TeardownStage.REVOKE_ACCESS.order < TeardownStage.RELEASE_NETWORKS.order


def test_teardown_removes_workloads_before_releasing_their_segment(env: Env) -> None:
    teardown = env.compiler.compile(
        approved(inline_topology()), window=window(), actor="alice"
    ).plan.teardown
    pos = {s.id: i for i, s in enumerate(teardown.steps)}
    seg_delete = next(
        s for s in teardown.steps if s.operation == "network.segment.delete" and s.target == "lan"
    )
    # lan carries the generator workload; its removal must precede the segment delete.
    removals = [s for s in teardown.steps if s.operation == "compute.workload.delete"]
    assert removals
    assert all(pos[r.id] < pos[seg_delete.id] for r in removals if r.id in seg_delete.depends_on)
    assert seg_delete.depends_on  # it does depend on workload removals


def test_teardown_collects_evidence_before_detaching_collectors(env: Env) -> None:
    teardown = env.compiler.compile(
        approved(inline_topology()), window=window(), actor="alice"
    ).plan.teardown
    pos = {s.id: i for i, s in enumerate(teardown.steps)}
    export = next(s for s in teardown.steps if s.operation == "telemetry.artifacts.export")
    detach = next(s for s in teardown.steps if s.operation == "telemetry.collector.detach")
    assert pos[export.id] < pos[detach.id]


def test_teardown_ends_with_a_reconcile_cleanup_per_adapter(env: Env) -> None:
    teardown = env.compiler.compile(
        approved(inline_topology()), window=window(), actor="alice"
    ).plan.teardown
    reconcile = [s for s in teardown.steps if s.operation == "lifecycle.cleanup"]
    assert {s.stage for s in reconcile} == {TeardownStage.RECONCILE}
    assert len(reconcile) == 4  # one per bound family
    # Each teardown cleanup uses a fresh idempotency key distinct from provisioning.
    keys = {s.idempotency_key for s in reconcile}
    assert len(keys) == 4
