"""T42: suspend, resume, extend, reset and redeploy-one-node as durable operations."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.adapters import ReceiptStatus
from cyberrange.adapters.mock import FaultMode
from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    ExpiryPolicy,
    IdempotencyConflictError,
    PolicyDeniedError,
    RangeState,
)
from cyberrange.inventory import ReservationRequest, ReservationState
from cyberrange.workflow import (
    OperationError,
    OperationKind,
    StepStatus,
    WorkflowStateError,
    WorkflowStatus,
)

from .conftest import Backend
from .topologies import approved, inline_topology, pair_topology
from .world import BASE, World, window

ACTOR = "operator"


class Crash(Exception):
    """Stands in for the control plane dying mid-operation."""


def provision(world: World, topology: Any = None, *, max_extensions: int = 0, grace: int = 0):
    plan = world.compile(approved(topology or pair_topology())).plan
    if max_extensions or grace:
        _set_expiry(world, plan.reservation_id, max_extensions=max_extensions, grace=grace)
    result = world.lifecycle.provision(plan, actor=ACTOR)
    assert result.state is RangeState.ACTIVE
    return plan, result.range


def _set_expiry(world: World, reservation_id: str, *, max_extensions: int, grace: int) -> None:
    """The compiler does not pass an expiry policy through; set one on the held record."""
    store = world.reservations._store
    with store.transaction() as txn:
        record = txn.get_reservation(reservation_id)
        policy = ExpiryPolicy(max_extensions=max_extensions, grace_seconds=grace)
        txn.update_reservation(record.evolve(reservation=record.reservation.evolve(expiry=policy)))


def crash_after(world: World, ticks: int) -> None:
    ops = world.lifecycle._operations

    def drive(op, *, replayed):
        for _ in range(ticks):
            op = ops.tick(op.id)
        raise Crash

    ops._drive = drive  # type: ignore[method-assign]


def owned(world: World, reservation_id: str):
    return world.provider().inventory(reservation_id)


def calls(world: World, operation: str) -> list:
    return [c for c in world.provider().calls if c.operation == operation]


def states(world: World, range_id: str) -> list[str]:
    return [t.to_state for t in world.wf_store.transitions(range_id)]


# --------------------------------------------------------------- suspend and resume


def test_suspend_and_resume_keep_reservation_resources_and_addresses(world: World) -> None:
    plan, rng = provision(world, inline_topology())
    before = {r.id: r for r in owned(world, plan.reservation_id)}
    allocations = world.allocations.list(reservation_id=plan.reservation_id)
    reservation = world.reservations.get(plan.reservation_id)

    suspended = world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="susp-1")
    assert suspended.ok and suspended.state is RangeState.SUSPENDED
    assert len(suspended.steps) == 3  # the three VMs
    mid = {r.id: r for r in owned(world, plan.reservation_id)}
    assert set(mid) == set(before), "nothing is created or released while suspended"
    assert not any(r.running for r in mid.values() if r.kind == "vm")
    assert suspended.touched_resource_ids == ()
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    assert world.allocations.list(reservation_id=plan.reservation_id) == allocations

    resumed = world.lifecycle.resume(rng.id, actor=ACTOR, idempotency_key="res-1")
    assert resumed.ok and resumed.state is RangeState.ACTIVE
    after = {r.id: r for r in owned(world, plan.reservation_id)}
    assert set(after) == set(before), "the same resources, hence the same addresses"
    for rid, res in before.items():
        assert after[rid].attributes == res.attributes
        assert after[rid].running == res.running
    assert world.allocations.list(reservation_id=plan.reservation_id) == allocations
    assert world.reservations.get(plan.reservation_id) == reservation


def test_each_operation_walks_the_t39_states_with_one_event_per_step(world: World) -> None:
    _plan, rng = provision(world)
    base = len(states(world, rng.id))

    world.lifecycle.suspend(rng.id, actor=ACTOR)
    world.lifecycle.resume(rng.id, actor=ACTOR)
    world.lifecycle.reset(rng.id, actor=ACTOR)
    world.lifecycle.redeploy_node(rng.id, "a", actor=ACTOR)

    assert states(world, rng.id)[base:] == [
        "suspended",
        "active",
        "resetting",
        "readiness_verification",
        "active",
        "resetting",
        "readiness_verification",
        "active",
    ]
    events = world.audit.find(correlation_id=rng.correlation_id)
    state_events = [e.action for e in events if e.action.startswith("range.")]
    for state in ("suspended", "resetting"):
        n = states(world, rng.id)[base:].count(state)
        assert state_events.count(f"range.{state}") == n, "one state event per transition"
    for kind in ("suspend", "resume", "reset", "redeploy"):
        actions = [e.action for e in events if e.action.startswith(f"workflow.{kind}")]
        assert f"workflow.{kind}" in actions and f"workflow.{kind}.finish" in actions
    assert {e.correlation_id for e in events} == {rng.correlation_id}
    ops = world.lifecycle.operations(rng.id)
    assert [o.kind for o in ops] == [
        OperationKind.SUSPEND,
        OperationKind.RESUME,
        OperationKind.RESET,
        OperationKind.REDEPLOY,
    ]
    assert all(o.status is WorkflowStatus.SUCCEEDED for o in ops)


def test_suspend_requires_active_and_resume_requires_suspended(world: World) -> None:
    _, rng = provision(world)
    with pytest.raises(WorkflowStateError) as err:
        world.lifecycle.resume(rng.id, actor=ACTOR)
    assert err.value.code == "range_not_suspended"
    world.lifecycle.suspend(rng.id, actor=ACTOR)
    with pytest.raises(WorkflowStateError) as err:
        world.lifecycle.suspend(rng.id, actor=ACTOR)
    assert err.value.code == "range_not_active"
    with pytest.raises(WorkflowStateError):
        world.lifecycle.reset(rng.id, actor=ACTOR)  # a suspended range is not reset
    assert world.lifecycle.range_state(rng.id) is RangeState.SUSPENDED


def test_an_adapter_that_cannot_suspend_is_refused_before_anything_changes(world: World) -> None:
    plan, rng = provision(world)
    compute = world.sites["lab-1"].compute
    kept = tuple(
        o
        for o in compute.manifest.operations
        if o not in {"compute.workload.suspend", "compute.workload.resume"}
    )
    object.__setattr__(compute, "manifest", compute.manifest.evolve(operations=kept))
    history = len(states(world, rng.id))
    with pytest.raises(OperationError) as err:
        world.lifecycle.suspend(rng.id, actor=ACTOR)
    assert err.value.code == "operation_unsupported"
    assert world.lifecycle.range_state(rng.id) is RangeState.ACTIVE
    assert len(states(world, rng.id)) == history
    assert world.lifecycle.operations(rng.id) == ()
    assert all(r.running for r in owned(world, plan.reservation_id) if r.kind == "vm")


def test_a_failed_suspend_is_compensated_and_the_range_stays_active(world: World) -> None:
    plan, rng = provision(world, inline_topology())
    # The 2nd suspend call fails for every retry (the manifest allows 3 attempts).
    world.provider().faults.inject(
        FaultMode.FAIL, operation="compute.workload.suspend", nth=2, times=3
    )
    result = world.lifecycle.suspend(rng.id, actor=ACTOR)
    assert result.operation.status is WorkflowStatus.COMPENSATED
    assert result.state is RangeState.ACTIVE
    assert [s.status for s in result.steps].count(StepStatus.COMPENSATED) >= 1
    assert all(r.running for r in owned(world, plan.reservation_id) if r.kind == "vm")
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD
    # A fresh request (new key) now succeeds.
    assert world.lifecycle.suspend(rng.id, actor=ACTOR).state is RangeState.SUSPENDED


def test_a_suspend_that_cannot_be_rolled_back_stops_with_operator_actions(world: World) -> None:
    plan, rng = provision(world, inline_topology())
    faults = world.provider().faults
    faults.inject(FaultMode.FAIL, operation="compute.workload.suspend", nth=2, times=3)
    faults.inject(FaultMode.FAIL, operation="compute.workload.resume", times=3)
    result = world.lifecycle.suspend(rng.id, actor=ACTOR)
    assert result.operation.status is WorkflowStatus.STOPPED
    assert result.operation.operator_actions
    assert result.state is RangeState.DEGRADED
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD


# ----------------------------------------------------------------------- idempotency


def test_same_key_replays_without_side_effects(world: World) -> None:
    _, rng = provision(world)
    first = world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="k-1")
    n_calls = len(calls(world, "compute.workload.suspend"))
    n_audit = len(world.audit.events)
    second = world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="k-1")
    assert second.replayed and not first.replayed
    assert second.operation.id == first.operation.id
    assert len(calls(world, "compute.workload.suspend")) == n_calls
    assert len(world.lifecycle.operations(rng.id)) == 1
    assert len(world.audit.events) == n_audit


def test_same_key_with_different_parameters_conflicts(world: World) -> None:
    _, rng = provision(world, max_extensions=2)
    world.lifecycle.extend(
        rng.id, new_end=BASE + timedelta(hours=5), actor=ACTOR, idempotency_key="e"
    )
    with pytest.raises(IdempotencyConflictError):
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=6), actor=ACTOR, idempotency_key="e"
        )
    with pytest.raises(IdempotencyConflictError):  # the same key for another kind of request
        world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="e")


def test_a_second_operation_while_one_is_unfinished_is_refused(world: World) -> None:
    _, rng = provision(world)
    crash_after(world, 1)
    with pytest.raises(Crash):
        world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="k-1")
    with pytest.raises(ConflictError) as err:
        world.lifecycle.reset(rng.id, actor=ACTOR, idempotency_key="k-2")
    assert err.value.code == "operation_in_progress"


# ---------------------------------------------------------------------------- extend


def _blocker(world: World, *, start_h: float, end_h: float, **extra: Any):
    return world.reservations.reserve(
        ReservationRequest.parse(
            {
                "tenant": "tenant-a",
                "owner": "other",
                "site": "lab-1",
                "window": window(start_h, end_h),
                **extra,
            }
        ),
        actor="other",
    ).record


def test_extend_succeeds_and_respects_the_extension_allowance(world: World) -> None:
    plan, rng = provision(world, max_extensions=1)
    result = world.lifecycle.extend(
        rng.id, new_end=BASE + timedelta(hours=6), actor=ACTOR, idempotency_key="e1"
    )
    assert result.ok and result.state is RangeState.ACTIVE
    record = world.reservations.get(plan.reservation_id)
    assert record.reservation.window.end == BASE + timedelta(hours=6)
    assert record.extensions == 1
    with pytest.raises(PolicyDeniedError) as err:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=7), actor=ACTOR, idempotency_key="e2"
        )
    assert err.value.code == "extension_limit"
    assert world.reservations.get(plan.reservation_id) == record


def test_extend_conflict_names_the_holder_and_leaves_the_original(world: World) -> None:
    plan, rng = provision(world, inline_topology(), max_extensions=2)
    original = world.reservations.get(plan.reservation_id)
    holder = _blocker(
        world,
        start_h=5,
        end_h=8,
        resources=[{"kind": "physical_dut", "resource_id": "mock-ips-01"}],
    )
    with pytest.raises(ConflictError) as err:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=6), actor=ACTOR, idempotency_key="e1"
        )
    assert err.value.code == "lock_conflict"
    assert err.value.details["holder"] == holder.id
    assert world.reservations.get(plan.reservation_id) == original
    op = world.lifecycle.operations(rng.id)[0]
    assert op.status is WorkflowStatus.COMPENSATED and op.error_code == "lock_conflict"
    # A replay raises the same conflict and changes nothing.
    with pytest.raises(ConflictError) as again:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=6), actor=ACTOR, idempotency_key="e1"
        )
    assert again.value.details["holder"] == holder.id
    assert len(world.lifecycle.operations(rng.id)) == 1
    audited = [
        e for e in world.audit.find(correlation_id=rng.correlation_id) if "extend" in e.action
    ]
    assert any(e.outcome.value != "success" for e in audited)
    # An extension that stops short of the holder still fits.
    ok = world.lifecycle.extend(
        rng.id, new_end=BASE + timedelta(hours=4, minutes=30), actor=ACTOR, idempotency_key="e2"
    )
    assert ok.ok


def test_extend_conflict_on_capacity_names_the_holders(world: World) -> None:
    plan, rng = provision(world, max_extensions=1)
    original = world.reservations.get(plan.reservation_id)
    holder = _blocker(
        world, start_h=5, end_h=8, compute={"vcpu": 64, "memory_mb": 1024, "storage_gb": 10}
    )
    with pytest.raises(ConflictError) as err:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=6), actor=ACTOR, idempotency_key="e1"
        )
    assert err.value.code == "capacity_exceeded"
    assert err.value.details["holders"] == [holder.id]
    assert world.reservations.get(plan.reservation_id) == original


@pytest.mark.parametrize("hours", [3, 4], ids=["earlier", "equal"])
def test_an_extension_that_is_not_later_is_refused_before_anything_changes(
    world: World, hours: int
) -> None:
    plan, rng = provision(world, max_extensions=2, grace=3600)
    world.clock.set(BASE + timedelta(hours=4, minutes=10))
    world.lifecycle.expire_due(actor="system")
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    original = world.reservations.get(plan.reservation_id)
    history = len(states(world, rng.id))
    with pytest.raises(DomainValidationError) as err:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=hours), actor=ACTOR, idempotency_key="e"
        )
    assert err.value.code == "extension_not_later"
    assert world.lifecycle.operations(rng.id) == ()
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    assert len(states(world, rng.id)) == history
    assert world.reservations.get(plan.reservation_id) == original


def test_a_zero_allowance_extension_of_an_expiring_range_is_refused(world: World) -> None:
    plan, rng = provision(world, max_extensions=0, grace=3600)
    world.clock.set(BASE + timedelta(hours=4, minutes=10))
    world.lifecycle.expire_due(actor="system")
    original = world.reservations.get(plan.reservation_id)
    with pytest.raises(PolicyDeniedError) as err:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=8), actor=ACTOR, idempotency_key="e"
        )
    assert err.value.code == "extension_limit"
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    assert world.reservations.get(plan.reservation_id) == original
    assert not world.audit.find(correlation_id=rng.correlation_id, action="range.expiry.cancelled")


def test_extending_a_suspended_range_keeps_it_suspended(world: World) -> None:
    plan, rng = provision(world, max_extensions=1)
    world.lifecycle.suspend(rng.id, actor=ACTOR)
    result = world.lifecycle.extend(
        rng.id, new_end=BASE + timedelta(hours=6), actor=ACTOR, idempotency_key="e1"
    )
    assert result.ok and result.state is RangeState.SUSPENDED
    assert world.reservations.get(plan.reservation_id).reservation.window.end == (
        BASE + timedelta(hours=6)
    )


def test_extension_while_expiring_returns_to_active_and_cancels_expiry(world: World) -> None:
    plan, rng = provision(world, max_extensions=1, grace=3600)
    world.clock.set(BASE + timedelta(hours=4, minutes=10))  # window ended, grace running
    assert world.lifecycle.expire_due(actor="system") == ()
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD

    result = world.lifecycle.extend(
        rng.id, new_end=BASE + timedelta(hours=8), actor=ACTOR, idempotency_key="e1"
    )
    assert result.ok and result.state is RangeState.ACTIVE
    assert states(world, rng.id)[-2:] == ["expiring", "active"]
    events = world.audit.find(correlation_id=rng.correlation_id, action="range.expiry.cancelled")
    assert len(events) == 1

    # The old expiry no longer fires: past the old end + grace the range is untouched.
    world.clock.set(BASE + timedelta(hours=6))
    assert world.lifecycle.expire_due(actor="system") == ()
    assert world.lifecycle.range_state(rng.id) is RangeState.ACTIVE
    assert owned(world, plan.reservation_id)


def test_no_extension_once_teardown_has_started_or_grace_has_ended(world: World) -> None:
    _plan, rng = provision(world, max_extensions=2, grace=3600)
    world.clock.set(BASE + timedelta(hours=4, minutes=10))
    world.lifecycle.expire_due(actor="system")
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    world.clock.set(BASE + timedelta(hours=5, minutes=1))  # grace over: not extendable
    with pytest.raises(ConflictError) as err:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=9), actor=ACTOR, idempotency_key="late"
        )
    assert err.value.code == "reservation_expired"
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    world.lifecycle.expire_due(actor="system")
    assert world.lifecycle.range_state(rng.id) is RangeState.ARCHIVED
    with pytest.raises(WorkflowStateError) as err2:
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=9), actor=ACTOR, idempotency_key="after"
        )
    assert err2.value.code == "range_not_extendable"


def test_a_suspended_range_whose_window_ends_is_torn_down(world: World) -> None:
    plan, rng = provision(world)
    world.lifecycle.suspend(rng.id, actor=ACTOR)
    world.clock.advance(delta=timedelta(days=2))
    results = world.lifecycle.expire_due(actor="system")
    assert len(results) == 1 and results[0].state is RangeState.ARCHIVED
    assert owned(world, plan.reservation_id) == ()


def test_closing_out_a_suspended_range_tears_it_down(world: World) -> None:
    plan, rng = provision(world)
    world.lifecycle.suspend(rng.id, actor=ACTOR)
    result = world.lifecycle.teardown(rng.id, actor=ACTOR)
    assert result.state is RangeState.ARCHIVED and result.reservation_released
    assert owned(world, plan.reservation_id) == ()


# ----------------------------------------------------------------------------- reset


def test_reset_returns_the_workloads_to_their_checkpoint(world: World) -> None:
    plan, rng = provision(world)
    compute = world.sites["lab-1"].compute
    ctx = world.lifecycle._context(rng, compute)
    assert compute.configure(ctx, "grow", "a", cpu=8).ok
    assert world.provider().by_name(plan.reservation_id, "a", ("vm",)).attributes["cpu"] == 8

    result = world.lifecycle.reset_operation(rng.id, actor=ACTOR, idempotency_key="r1")
    assert result.ok and result.state is RangeState.ACTIVE
    assert world.provider().by_name(plan.reservation_id, "a", ("vm",)).attributes["cpu"] == 2
    assert [s.operation for s in result.steps] == ["compute.workload.revert"] * 2
    assert states(world, rng.id)[-3:] == ["resetting", "readiness_verification", "active"]
    assert "configuring" not in states(world, rng.id)[-3:]


def test_a_failed_reset_stops_with_operator_actions_and_marks_the_range(world: World) -> None:
    plan, rng = provision(world)
    world.provider().faults.inject(FaultMode.FAIL, operation="compute.workload.revert", times=3)
    result = world.lifecycle.reset_operation(rng.id, actor=ACTOR)
    assert result.operation.status is WorkflowStatus.STOPPED
    assert result.operation.operator_actions
    assert result.state is RangeState.INVALID
    assert world.reservations.get(plan.reservation_id).state is ReservationState.HELD


# --------------------------------------------------------------------------- redeploy


def _names(world: World, plan, node: str) -> set[str]:
    return {node, f"{node}:p0", f"{node}@ready"}


def test_redeploy_touches_only_the_named_nodes_resources(world: World) -> None:
    plan, rng = provision(world)
    before = {r.name: r for r in owned(world, plan.reservation_id)}
    result = world.lifecycle.redeploy_node(rng.id, "a", actor=ACTOR, idempotency_key="rd1")
    assert result.ok and result.state is RangeState.ACTIVE
    after = {r.name: r for r in owned(world, plan.reservation_id)}

    node_names = _names(world, plan, "a")
    assert set(after) == set(before)
    for name, res in before.items():
        if name in node_names:
            assert after[name].id != res.id, f"{name} was re-created"
        else:
            assert after[name] == res, f"{name} was not touched"
    assert after["a"].running and after["a"].attributes["power"] == "on"

    # Receipts prove it: everything created or released belongs to the node.
    adapters = {"compute": world.sites["lab-1"].compute, "network": world.sites["lab-1"].network}
    seen: set[str] = set()
    for step in result.steps:
        adapter = adapters[step.family.value]
        receipt = adapter.receipt_store.get(adapter.name, plan.reservation_id, step.idempotency_key)
        assert receipt is not None and receipt.status is ReceiptStatus.SUCCEEDED
        for ref in (*receipt.resources_created, *receipt.resources_released):
            seen.add(ref.name)
    assert seen and seen <= node_names
    assert {r.id for r in before.values() if r.name in node_names} <= set(
        result.touched_resource_ids
    )
    assert not {r.id for r in before.values() if r.name not in node_names} & set(
        result.touched_resource_ids
    )


def test_redeployed_range_still_resets_reconciles_and_tears_down_clean(world: World) -> None:
    plan, rng = provision(world)
    world.lifecycle.redeploy_node(rng.id, "b", actor=ACTOR)
    assert world.lifecycle.reconcile(rng.id).clean
    world.lifecycle.reset(rng.id, actor=ACTOR)  # the checkpoint was re-taken for the node
    assert world.lifecycle.range_state(rng.id) is RangeState.ACTIVE
    result = world.lifecycle.teardown(rng.id, actor=ACTOR)
    assert result.state is RangeState.ARCHIVED and result.reconciliation.clean
    assert owned(world, plan.reservation_id) == ()


def test_redeploy_refuses_an_unknown_node(world: World) -> None:
    _, rng = provision(world)
    with pytest.raises(OperationError) as err:
        world.lifecycle.redeploy_node(rng.id, "ghost", actor=ACTOR)
    assert err.value.code == "unknown_node"
    assert world.lifecycle.range_state(rng.id) is RangeState.ACTIVE


def test_a_failed_redeploy_is_compensated_then_can_be_retried(world: World) -> None:
    plan, rng = provision(world)
    others = {r.name: r for r in owned(world, plan.reservation_id) if not r.name.startswith("a")}
    world.provider().faults.inject(FaultMode.FAIL, operation="network.port.bind", times=3)
    failed = world.lifecycle.redeploy_node(rng.id, "a", actor=ACTOR, idempotency_key="rd1")
    assert failed.operation.status is WorkflowStatus.COMPENSATED
    assert failed.state is RangeState.DEGRADED
    names = {r.name for r in owned(world, plan.reservation_id)}
    assert not {"a", "a:p0", "a@ready"} & names, "nothing of the node is left half-built"
    assert {r.name: r for r in owned(world, plan.reservation_id)} == others

    retried = world.lifecycle.redeploy_node(rng.id, "a", actor=ACTOR, idempotency_key="rd2")
    assert retried.ok and retried.state is RangeState.ACTIVE
    assert {r.name for r in owned(world, plan.reservation_id)} == set(others) | {
        "a",
        "a:p0",
        "a@ready",
    }
    assert world.lifecycle.reconcile(rng.id).clean


# ------------------------------------------------------------------- crash and resume


@pytest.mark.parametrize("ticks", [1, 2, 3, 4])
def test_a_crash_mid_suspend_resumes_without_repeating_a_side_effect(
    backend: Backend, ticks: int
) -> None:
    world = backend.world()
    _plan, rng = provision(world, inline_topology())
    crash_after(world, ticks)
    with pytest.raises(Crash):
        world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="k")
    world.rebuild_engine(backend.reopen_workflow_store())

    result = world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="k")
    assert result.ok and result.replayed and result.state is RangeState.SUSPENDED
    assert len(calls(world, "compute.workload.suspend")) == 3
    keys = [c.idempotency_key for c in calls(world, "compute.workload.suspend")]
    assert len(set(keys)) == 3
    assert states(world, rng.id).count("suspended") == 1


@pytest.mark.parametrize("ticks", [1, 3, 5, 7, 9])
def test_a_crash_mid_redeploy_resumes_and_completes(backend: Backend, ticks: int) -> None:
    world = backend.world()
    plan, rng = provision(world)
    before = {r.name for r in owned(world, plan.reservation_id)}
    crash_after(world, ticks)
    with pytest.raises(Crash):
        world.lifecycle.redeploy_node(rng.id, "a", actor=ACTOR, idempotency_key="k")
    world.rebuild_engine(backend.reopen_workflow_store())

    (result,) = world.lifecycle.recover_operations()
    assert result.ok and result.state is RangeState.ACTIVE
    assert {r.name for r in owned(world, plan.reservation_id)} == before
    assert states(world, rng.id).count("resetting") == 1
    assert world.lifecycle.reconcile(rng.id).clean
    assert world.lifecycle.recover_operations() == ()


def test_a_crash_between_extending_and_leaving_expiring_resumes(backend: Backend) -> None:
    world = backend.world()
    plan, rng = provision(world, max_extensions=1, grace=3600)
    world.clock.set(BASE + timedelta(hours=4, minutes=10))
    world.lifecycle.expire_due(actor="system")
    crash_after(world, 1)  # the reservation is extended, the range is still Expiring
    with pytest.raises(Crash):
        world.lifecycle.extend(
            rng.id, new_end=BASE + timedelta(hours=8), actor=ACTOR, idempotency_key="k"
        )
    assert world.lifecycle.range_state(rng.id) is RangeState.EXPIRING
    world.rebuild_engine(backend.reopen_workflow_store())
    (result,) = world.lifecycle.recover_operations()
    assert result.ok and result.state is RangeState.ACTIVE
    assert world.reservations.get(plan.reservation_id).extensions == 1, "extended exactly once"


def test_a_crash_after_the_reservation_changed_but_before_the_marker_resumes(
    backend: Backend,
) -> None:
    world = backend.world()
    plan, rng = provision(world, max_extensions=1, grace=3600)
    world.clock.set(BASE + timedelta(hours=4, minutes=10))
    world.lifecycle.expire_due(actor="system")
    crash_after(world, 0)  # the operation exists; nothing has run
    new_end = BASE + timedelta(hours=8)
    with pytest.raises(Crash):
        world.lifecycle.extend(rng.id, new_end=new_end, actor=ACTOR, idempotency_key="k")
    world.reservations.extend(plan.reservation_id, new_end=new_end, actor=ACTOR)  # then it died
    world.rebuild_engine(backend.reopen_workflow_store())
    (result,) = world.lifecycle.recover_operations()
    assert result.ok and result.operation.extended and result.state is RangeState.ACTIVE
    assert world.reservations.get(plan.reservation_id).extensions == 1


# ------------------------------------------------------------------------- the store


def test_the_store_keeps_one_operation_per_range_and_key(backend: Backend) -> None:
    world = backend.world()
    _, rng = provision(world)
    world.lifecycle.suspend(rng.id, actor=ACTOR, idempotency_key="k")
    store = backend.reopen_workflow_store()
    op = store.find_operation(range_id=rng.id, idempotency_key="k")
    assert op is not None and store.get_operation(op.id) == op
    assert store.list_operations(range_id=rng.id) == (op,)
    assert store.list_operations(range_id="rng_other") == ()
    assert all(s.status is StepStatus.SUCCEEDED for s in store.steps(op.id))
    again, created = store.get_or_create_operation(op.evolve(id=op.id.replace("0", "1", 1)), ())
    assert again == op and not created
