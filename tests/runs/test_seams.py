"""The simulated backends behind the controller's seams, and fail-closed request checks."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.adapters.mock import MockProvider
from cyberrange.adapters.testing import SITE
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    PolicyDeniedError,
    RunPhase,
    SafetyClass,
    SequentialIdFactory,
)
from cyberrange.evidence import ArtifactKind, GroundTruthRecord
from cyberrange.runs import (
    InMemoryRunIdentityService,
    ProbeScope,
    RecordingSourceIsolator,
    SimulatedRangeProbe,
    SourceRef,
)
from cyberrange.stimulus import plant_range_node

from .conftest import World

HASH = "sha256:" + "a" * 64


def make_scope(**overrides) -> ProbeScope:
    data = {
        "run_id": "run_000001",
        "reservation_id": "res_000001",
        "tenant": "tenant-a",
        "correlation_id": "cor_000001",
        "targets": ("sink",),
        "sources": (
            SourceRef(source="flow", kind=ArtifactKind.TELEMETRY),
            SourceRef(source="ips_alert", kind=ArtifactKind.DUT_EVIDENCE),
        ),
        "topology_hash": HASH,
    }
    data.update(overrides)
    return ProbeScope(**data)


def test_probe_fault_windows_follow_the_clock() -> None:
    clock = FixedClock(DEFAULT_EPOCH)
    probe = SimulatedRangeProbe(clock=clock)
    scope = make_scope()
    t0 = clock.now()
    probe.outage("flow", t0 + timedelta(seconds=10), t0 + timedelta(seconds=20))
    probe.drift("ips_alert", 4.5, t0 + timedelta(seconds=10), t0 + timedelta(seconds=20))
    probe.path_violation(
        "gen", "203.0.113.9", t0 + timedelta(seconds=10), t0 + timedelta(seconds=20)
    )
    probe.config_drift("sha256:" + "b" * 64, t0 + timedelta(seconds=10), t0 + timedelta(seconds=20))
    probe.target_outage("sink", t0 + timedelta(seconds=10), t0 + timedelta(seconds=20))

    def snapshot():
        return (
            sorted(s for s, _ in probe.telemetry_sources(scope)),
            max(d.drift_seconds for d in probe.clock_drift(scope)),
            len(probe.path_violations(scope)),
            probe.deployed_topology_hash(scope),
            all(r.healthy for r in probe.target_health(scope)),
        )

    assert snapshot() == (["flow", "ips_alert"], 0.0, 0, HASH, True)
    clock.advance(15)
    assert snapshot() == (["ips_alert"], 4.5, 1, "sha256:" + "b" * 64, False)
    clock.advance(10)
    assert snapshot() == (["flow", "ips_alert"], 0.0, 0, HASH, True)  # windows are half-open


def test_probe_reads_target_health_from_provider_inventory() -> None:
    ids = SequentialIdFactory()
    provider = MockProvider(site=SITE, ids=ids)
    probe = SimulatedRangeProbe(clock=FixedClock(DEFAULT_EPOCH), provider=provider)
    scope = make_scope(targets=("sink", "ghost"))
    node = plant_range_node(provider, "res_000001", "sink", tenant="tenant-a")
    readings = {r.target: r.healthy for r in probe.target_health(scope)}
    assert readings == {"sink": True, "ghost": False}  # a target that is not there is unhealthy
    provider.replace(node.evolve(running=False))
    assert {r.target: r.healthy for r in probe.target_health(scope)}["sink"] is False


def test_probe_observations_are_deterministic_and_never_precede_the_stimulus() -> None:
    clock = FixedClock(DEFAULT_EPOCH)
    scope = make_scope()
    truth = [
        GroundTruthRecord(
            stimulus_id=f"s-{i}",
            phase=RunPhase.STIMULUS,
            sent_at=clock.now() + timedelta(seconds=i),
            expect_detect=i % 2 == 0,
        )
        for i in range(4)
    ]
    first = SimulatedRangeProbe(clock=clock, seed=3).dut_observations(scope, truth)
    again = SimulatedRangeProbe(clock=clock, seed=3).dut_observations(scope, truth)
    other = SimulatedRangeProbe(clock=clock, seed=4).dut_observations(scope, truth)
    assert first == again and first != other
    assert [o.observation.stimulus_id for o in first] == ["s-0", "s-2"]  # benign: no alert
    sent = {t.stimulus_id: t.sent_at for t in truth}
    assert all(o.observation.observed_at >= sent[o.observation.stimulus_id] for o in first)


def test_identity_service_issues_references_only_and_revokes_idempotently() -> None:
    service = InMemoryRunIdentityService()
    a = service.issue(run_id="run_000001", tenant="tenant-a", reservation_id="res_000001")
    assert a == service.issue(run_id="run_000001", tenant="tenant-a", reservation_id="res_000001")
    assert a.credentials["engine_control"].ref == "secret://runs/run_000001/engine-control"
    assert not service.is_revoked(a.name)
    service.revoke(a.name, reason="first")
    service.revoke(a.name, reason="second")
    assert service.is_revoked(a.name) and service.revoked[a.name] == "first"


def test_source_isolator_records_sorted_unique_nodes() -> None:
    isolator = RecordingSourceIsolator()
    receipt = isolator.isolate(
        reservation_id="res_000001",
        tenant="tenant-a",
        nodes=["gen2", "gen1", "gen2"],
        correlation_id="cor_000001",
        reason="path violation",
    )
    assert receipt.nodes == ("gen1", "gen2") and isolator.receipts == [receipt]


def test_a_prohibited_plan_can_never_become_a_run(world: World) -> None:
    plan = world.plan("tcs_ipsBaselineHttp")
    prohibited = plan.evolve(safety_class=SafetyClass.PROHIBITED)
    with pytest.raises(PolicyDeniedError) as err:
        world.controller.request_run(world.request(prohibited))
    assert err.value.code == "prohibited_safety_class"
    assert world.controller.list_runs() == ()
    assert world.approvals.store is not None


def test_a_run_outside_its_schedule_window_cannot_start(world: World) -> None:
    from cyberrange.runs import RunPreconditionError

    future = world.clock.now() + timedelta(hours=2)
    record = world.approved_run("tcs_ipsBaselineHttp", starts_at=future)
    with pytest.raises(RunPreconditionError) as early:
        world.controller.start(record.id)
    assert early.value.code == "run_window_closed"
    assert world.controller.get(record.id).engines == ()
