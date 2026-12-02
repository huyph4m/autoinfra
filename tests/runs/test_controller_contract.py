"""How the controller drives the T11 adapters (the contract in the ``stimulus`` docstring),
and how a stop works across threads and a restarted controller."""

from __future__ import annotations

import threading

import pytest

from cyberrange.adapters import AdapterRequest, WorkloadContext
from cyberrange.domain import RunPhase, RunState
from cyberrange.runs import EndCondition, RunController, load_run_catalog

from .conftest import OPERATOR, AllowAllPocGuardForTests, World

CASE = "tcs_ipsBaselineHttp"


@pytest.fixture
def contexts(world: World, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, WorkloadContext]]:
    """Every (operation, context) any stimulus adapter is called with."""
    seen: list[tuple[str, WorkloadContext]] = []
    for adapter in world.site.adapters:
        original = adapter.execute

        def execute(context, request: AdapterRequest, _original=original):
            seen.append((request.operation, context))
            return _original(context, request)

        monkeypatch.setattr(adapter, "execute", execute)
    return seen


def test_every_workload_context_carries_the_opaque_engine_control_reference(
    world: World, contexts: list
) -> None:
    record = world.run("tcs_bundleIpsEdr")
    assert contexts
    for _, ctx in contexts:
        ref = ctx.credentials["engine_control"].ref
        assert ref == f"secret://runs/{record.id}/engine-control"
        assert ctx.correlation_id == record.correlation_id
        assert ctx.run_id == record.id and ctx.reservation_id == record.reservation_id
        assert ctx.actor == record.identity
        assert ctx.tenant == record.tenant
    # the stored record never holds the runner credentials (only the manifest's signing-key
    # reference is a secret reference in it)
    assert "engine-control" not in record.to_json()


def test_a_settling_call_is_issued_at_every_phase_end(world: World) -> None:
    record = world.run("tcs_bundleIpsEdr")
    settles = [
        r
        for r in world.receipts(record, "stimulus.results.export")
        if r.idempotency_key not in {x.idempotency_key for x in _final_exports(world, record)}
    ]
    # one settling export per adapter per executed phase
    assert len(settles) == len(record.engines) * 4
    # T11 records a run's self-stop on the next call: every engine's ground truth says it
    # completed its planned duration (settled), none is still "running"
    for engine in record.engines:
        truth = world.package_json(record, f"ground_truth.{engine.name}.json")
        assert truth["partial"] is False
        assert truth["stop_reason"] in {"completed", "duration_budget_reached"}
        assert truth["elapsed_seconds"] == truth["planned_seconds"] == engine.duration_seconds


def _final_exports(world: World, record):
    from cyberrange.domain import derive_key

    keys = {derive_key("run", record.id, "export", e.name) for e in record.engines}
    return [
        r for r in world.receipts(record, "stimulus.results.export") if r.idempotency_key in keys
    ]


def test_stimulus_is_started_once_per_engine_at_the_start_of_the_stimulus_phase(
    world: World,
) -> None:
    record = world.run("tcs_bundleIpsEdr")
    stimulus = record.phase(RunPhase.STIMULUS)
    starts = world.receipts(record, "stimulus.run.start")
    assert {r.started_at for r in starts} == {stimulus.started_at}
    baseline = record.phase(RunPhase.BASELINE)
    assert baseline.ended_at == stimulus.started_at  # one synchronized, gap-free timeline


def test_a_stop_from_another_thread_halts_the_run(world: World) -> None:
    reached = threading.Event()
    proceed = threading.Event()

    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 30 and not reached.is_set():
            reached.set()
            assert proceed.wait(timeout=10)

    world.on_tick(hook)
    record = world.approved_run(CASE)
    result: dict = {}

    def drive() -> None:
        result["record"] = world.controller.start(record.id)

    thread = threading.Thread(target=drive)
    thread.start()
    assert reached.wait(timeout=10)
    stopped = world.controller.emergency_stop(record.id, principal=OPERATOR, reason="from outside")
    assert stopped.state is RunState.STOPPED  # the driver is mid-phase; it finishes cleanup
    proceed.set()
    thread.join(timeout=20)
    assert not thread.is_alive()
    final = result["record"]
    assert final.state is RunState.CLOSED and final.end_condition is EndCondition.STOPPED
    assert final.stop.reason == "from outside" and final.result.package_verified


def test_a_restarted_controller_can_stop_and_finish_an_orphaned_run(world: World) -> None:
    """Stop and cleanup work from the stored record alone (no in-memory state needed)."""
    reached = threading.Event()
    proceed = threading.Event()

    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 30 and not reached.is_set():
            reached.set()
            assert proceed.wait(timeout=10)  # the original driver is stuck here

    world.on_tick(hook)
    record = world.approved_run(CASE)
    thread = threading.Thread(target=world.controller.start, args=(record.id,))
    thread.start()
    assert reached.wait(timeout=10)

    restarted = RunController(
        store=world.store,
        adapters=world.site.adapters,
        catalog=load_run_catalog(clock=world.clock, ids=world.ids),
        policy=world.policy,
        approvals=world.approvals,
        signer=world.signer,
        artifacts=world.artifacts,
        audit=world.audit,
        probe=world.probe,
        identities=world.identities,
        isolator=world.isolator,
        provider=world.provider,
        clock=world.clock,
        ids=world.ids,
        package_root=world.package_root,
        poc_guard=AllowAllPocGuardForTests(),
    )
    closed = restarted.emergency_stop(record.id, principal=OPERATOR, reason="after restart")
    assert closed.state is RunState.CLOSED and closed.end_condition is EndCondition.STOPPED
    assert closed.result.package_verified
    assert world.site.trex.provider_inventory(record.reservation_id) == ()
    proceed.set()
    thread.join(timeout=20)
    assert not thread.is_alive()
    # the stale driver changed nothing about the closed run's outcome
    again = world.controller.get(record.id)
    assert again.state is RunState.CLOSED and again.stop.reason == "after restart"
    assert again.result == closed.result


def test_the_audit_trail_records_the_whole_lifecycle_under_the_correlation_id(
    world: World,
) -> None:
    record = world.run(CASE)
    actions = [r.event.action for r in world.audit.query(subject_id=record.id)]
    for expected in (
        "run.request",
        "run.approval.attach",
        "run.approve",
        "run.start",
        "run.state.change",
        "run.evidence.collect",
        "run.score",
        "run.cleanup",
        "run.close",
    ):
        assert expected in actions
    changes = [
        r.event.details["to"]
        for r in world.audit.query(subject_id=record.id, action="run.state.change")
    ]
    assert changes == [t.to_state for t in record.history]
    assert world.audit.verify_chain().ok


def test_a_transient_adapter_failure_is_retried_with_the_same_key_within_budget(
    world: World,
) -> None:
    from cyberrange.adapters.mock import FaultMode

    world.provider.faults.inject(FaultMode.FAIL, operation="stimulus.engine.attach", times=2)
    record = world.run(CASE)
    assert record.result.validity.value == "valid" and record.failures == ()
    attaches = [c for c in world.provider.calls if c.operation == "stimulus.engine.attach"]
    assert len(attaches) == 3  # two injected failures, then success: within max_attempts
    assert len({c.idempotency_key for c in attaches}) == 1  # the same key every time
    assert world.clock.sleeps.count(1.0) >= 2  # the manifest's backoff between attempts
    assert len(world.receipts(record, "stimulus.engine.attach")) == 1  # one engine, not three
    retries = world.audit.query(subject_id=record.id, action="run.adapter.retry")
    assert len(retries) == 2


def test_retries_stop_at_the_budget_and_the_run_fails_closed(world: World) -> None:
    from cyberrange.adapters.mock import FaultMode

    world.provider.faults.inject(FaultMode.FAIL, operation="stimulus.engine.attach", times=99)
    record = world.run(CASE)
    attaches = [c for c in world.provider.calls if c.operation == "stimulus.engine.attach"]
    assert len(attaches) == 3  # the manifest's max_attempts, no more
    assert record.state is RunState.CLOSED and record.end_condition is EndCondition.INVALID
    assert [f.code for f in record.failures][:1] == ["adapter_call_failed"]
    assert record.failures[0].step == "provision"
    assert record.engines == () and world.receipts(record, "stimulus.run.start") == []
    assert record.result.package_verified and record.result.validity.value == "failed"


def test_a_denied_stop_is_audited(world: World) -> None:
    from cyberrange.domain import AuditOutcome, PolicyDeniedError

    from .conftest import OUTSIDER

    record = world.approved_run(CASE)
    with pytest.raises(PolicyDeniedError):
        world.controller.emergency_stop(record.id, principal=OUTSIDER, reason="no")
    (denied,) = world.audit.query(subject_id=record.id, action="run.emergency_stop")
    assert denied.event.outcome is AuditOutcome.DENIED and denied.event.actor == OUTSIDER.id
