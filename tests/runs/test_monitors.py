"""Acceptance 4 and 5: every safety monitor trigger produces its plan §9 behaviour; the run
ends Stopped / Invalid / Degraded as appropriate with evidence retained and cleanup run;
telemetry loss or drift yields an invalid / partial result, never pass or fail."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.adapters import AdapterRequest
from cyberrange.domain import EvidenceValidity, RunPhase, RunState
from cyberrange.runs import Behaviour, EndCondition, MonitorKind
from cyberrange.stimulus import engine_status

from .conftest import TENANT, World

# Timeline for tcs_ipsBaselineHttp (seconds from the clock epoch): health check 0-30,
# baseline 30-90, stimulus 90-210, recovery 210-270, cooldown 270-330.
CASE = "tcs_ipsBaselineHttp"


def at(world: World, seconds: int):
    return world.clock.now() + timedelta(seconds=seconds)


def states(record) -> list[str]:
    return [t.to_state for t in record.history]


def scored_phases(world: World, record) -> list[str]:
    card = world.package_json(record, "scorecard.json")
    return [p["phase"] for p in card["phases"] if p["scored"]]


def phase_validity(world: World, record) -> dict[str, str]:
    card = world.package_json(record, "scorecard.json")
    return {p["phase"]: p["validity"] for p in card["phases"]}


def assert_cleaned_up_and_evidence_retained(world: World, record) -> None:
    assert record.state is RunState.CLOSED
    assert record.result is not None and record.result.package_verified
    # cleanup ran: this run's engines are detached, the runner identity is revoked
    assert [
        r for a in world.site.adapters for r in a.provider_inventory(record.reservation_id)
    ] == []
    assert world.identities.is_revoked(record.identity)
    # evidence collected so far was retained in T07 and in the package
    names = {a.name for a in world.artifacts.list(TENANT, run_id=record.id)}
    assert "health_check.json" in names and "run_manifest.json" in names
    assert any(n.startswith("ground_truth.") for n in names)
    assert "scorecard.json" in names


# --- traffic-path violation ---------------------------------------------------------------


def test_path_violation_stops_revokes_identity_isolates_source_and_retains_evidence(
    world: World,
) -> None:
    world.probe.path_violation("gen", "203.0.113.9", at(world, 120))
    record = world.run(CASE)

    assert record.end_condition is EndCondition.STOPPED
    assert states(record)[-3:] == ["stopped", "cleaning", "closed"]
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.TRAFFIC_PATH
    assert event.behaviour is Behaviour.STOP_REVOKE_ISOLATE
    assert event.phase is RunPhase.STIMULUS
    # emergency stop of the affected stimulus, results retained
    assert record.stop is not None and record.stop.source == "monitor"
    assert record.stop.halted_engines == ("req_baseline_http",)
    assert record.identity_revoked and world.identities.is_revoked(record.identity)
    # isolate the source segment
    assert [r.nodes for r in world.isolator.receipts] == [("gen",)]
    assert record.isolated_nodes == ("gen",)
    # the identity was revoked before cleanup began
    actions = [r.event.action for r in world.audit.query(subject_id=record.id)]
    assert actions.index("run.identity.revoke") < actions.index("run.cleanup")
    assert_cleaned_up_and_evidence_retained(world, record)
    assert record.result.validity is EvidenceValidity.INVALID
    assert phase_validity(world, record)["stimulus"] == "invalid"
    assert scored_phases(world, record) == ["health_check", "baseline"]
    stop_artifacts = [
        a
        for a in world.artifacts.list(TENANT, run_id=record.id)
        if a.name.startswith("stop_receipt")
    ]
    assert stop_artifacts and all(a.retention_hold for a in stop_artifacts)


def test_no_stimulus_can_be_issued_after_the_identity_is_revoked(world: World) -> None:
    from cyberrange.runs.controller import _Halted

    world.probe.path_violation("gen", "203.0.113.9", at(world, 120))
    record = world.run(CASE)
    adapter = world.site.trex
    with pytest.raises(_Halted):
        world.controller._call(
            record, adapter, "stimulus.run.start", ("again",), target="req_baseline_http"
        )


# --- target health ------------------------------------------------------------------------


def test_target_health_breach_stops_the_stimulus_and_invalidates_the_phase(world: World) -> None:
    world.probe.target_outage("sink", at(world, 120))
    record = world.run(CASE)

    assert record.end_condition is EndCondition.INVALID
    assert "invalid" in states(record) and states(record)[-2:] == ["cleaning", "closed"]
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.TARGET_HEALTH
    assert event.behaviour is Behaviour.STOP_INVALIDATE
    assert world.isolator.receipts == []  # not a path violation: nothing is isolated
    assert record.stop is None
    assert_cleaned_up_and_evidence_retained(world, record)
    assert record.result.validity is EvidenceValidity.INVALID
    validity = phase_validity(world, record)
    assert validity["stimulus"] == "invalid"
    assert validity["recovery"] == validity["cooldown"] == "failed"  # never ran
    assert scored_phases(world, record) == ["health_check", "baseline"]
    halted = [a for a in world.artifacts.list(TENANT, run_id=record.id) if "stop_receipt" in a.name]
    assert halted  # the engine was stopped with its results retained


def test_target_health_from_provider_state_is_the_default_signal(world: World) -> None:
    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 20:
            sink = world.provider.by_name("res_000001", "sink", ("range_node",))
            world.provider.replace(sink.evolve(running=False))

    world.on_tick(hook)
    record = world.run(CASE)
    assert record.end_condition is EndCondition.INVALID
    assert record.monitor_events[0].kind is MonitorKind.TARGET_HEALTH


# --- telemetry loss -----------------------------------------------------------------------


def test_recovered_telemetry_loss_pauses_resumes_and_yields_a_partial_result(
    world: World,
) -> None:
    world.probe.outage("ips_alert", at(world, 100), at(world, 130))
    record = world.run(CASE)

    (event,) = record.monitor_events
    assert event.kind is MonitorKind.TELEMETRY_LOSS
    assert event.behaviour is Behaviour.PAUSE_INVALIDATE
    assert event.phase is RunPhase.STIMULUS and event.resolved
    seq = states(record)
    assert seq[seq.index("degraded") + 1] == "executing"  # paused, then resumed
    assert record.end_condition is EndCondition.DEGRADED
    assert record.state is RunState.CLOSED and record.stop is None
    # the affected phase is partial and never scored; the others are unaffected
    assert record.result.validity is EvidenceValidity.PARTIAL
    validity = phase_validity(world, record)
    assert validity["stimulus"] == "partial"
    assert validity["baseline"] == validity["recovery"] == validity["cooldown"] == "valid"
    assert "stimulus" not in scored_phases(world, record)
    paused = [
        r
        for a in world.site.adapters
        for r in a.receipt_store.receipts(reservation_id=record.reservation_id)
        if r.operation == "stimulus.run.pause"
    ]
    resumed = [
        r
        for a in world.site.adapters
        for r in a.receipt_store.receipts(reservation_id=record.reservation_id)
        if r.operation == "stimulus.run.resume"
    ]
    assert len(paused) == len(resumed) == 1
    assert_cleaned_up_and_evidence_retained(world, record)


def test_unrecovered_telemetry_loss_invalidates_the_phase_and_stops(world: World) -> None:
    world.probe.outage("ips_alert", at(world, 100))
    record = world.run(CASE)

    assert record.end_condition is EndCondition.INVALID
    assert record.monitor_events[0].resolved is False
    assert "degraded" in states(record) and "invalid" in states(record)
    assert record.result.validity is EvidenceValidity.INVALID
    assert "stimulus" not in scored_phases(world, record)
    assert_cleaned_up_and_evidence_retained(world, record)


def test_total_telemetry_loss_in_a_phase_is_invalid_not_a_result(world: World) -> None:
    world.probe.outage("ips_alert", at(world, 40), at(world, 60))
    world.probe.outage("flow", at(world, 40), at(world, 60))
    record = world.run(CASE)
    assert record.result.validity is EvidenceValidity.INVALID
    validity = phase_validity(world, record)
    assert validity["baseline"] == "invalid"
    assert validity["stimulus"] == "valid"
    assert "baseline" not in scored_phases(world, record)


def test_telemetry_loss_in_the_baseline_phase_is_also_never_scored(world: World) -> None:
    world.probe.outage("flow", at(world, 50), at(world, 70))
    record = world.run(CASE)
    validity = phase_validity(world, record)
    assert validity["baseline"] == "partial"
    assert record.result.validity is EvidenceValidity.PARTIAL


# --- clock drift --------------------------------------------------------------------------


def test_clock_drift_pauses_and_invalidates_only_the_affected_phase(world: World) -> None:
    world.probe.drift("flow", 5.0, at(world, 100), at(world, 120))
    record = world.run(CASE)

    (event,) = record.monitor_events
    assert event.kind is MonitorKind.CLOCK_DRIFT
    assert event.behaviour is Behaviour.PAUSE_INVALIDATE and event.resolved
    assert record.end_condition is EndCondition.DEGRADED
    validity = phase_validity(world, record)
    assert validity["stimulus"] == "invalid"
    assert validity["baseline"] == validity["recovery"] == validity["cooldown"] == "valid"
    assert record.result.validity is EvidenceValidity.INVALID
    assert "stimulus" not in scored_phases(world, record)
    assert_cleaned_up_and_evidence_retained(world, record)


def test_drift_within_the_threshold_is_not_a_trigger(world: World) -> None:
    world.probe.drift("flow", 2.0, at(world, 100), at(world, 150))  # threshold is inclusive
    record = world.run(CASE)
    assert record.monitor_events == ()
    assert record.result.validity is EvidenceValidity.VALID


def test_unrecovered_clock_drift_stops_and_invalidates(world: World) -> None:
    world.probe.drift("flow", 9.0, at(world, 100))
    record = world.run(CASE)
    assert record.end_condition is EndCondition.INVALID
    assert record.result.validity is EvidenceValidity.INVALID
    assert_cleaned_up_and_evidence_retained(world, record)


# --- configuration drift ------------------------------------------------------------------


def test_config_drift_stops_the_run_immediately_and_invalidates_it(world: World) -> None:
    """Plan 10.4: product configuration drift is a stop-immediately trigger. Evidence is
    kept; the run is never valid and the stimulus does not run to completion."""
    world.probe.config_drift("sha256:" + "a" * 64, at(world, 120))
    record = world.run(CASE)

    (event,) = record.monitor_events
    assert event.kind is MonitorKind.CONFIG_DRIFT
    assert event.behaviour is Behaviour.STOP_INVALIDATE
    assert event.subjects == ("topology",)
    assert event.phase is RunPhase.STIMULUS
    assert record.end_condition is EndCondition.INVALID
    seq = states(record)
    assert "invalid" in seq and seq[-2:] == ["cleaning", "closed"]
    assert "executing" not in seq[seq.index("invalid") :]  # not resumed
    assert "config_drift" in record.result.flags
    assert record.result.validity is EvidenceValidity.INVALID
    # engines were halted with their results retained; later phases never ran
    halted = [a for a in world.artifacts.list(TENANT, run_id=record.id) if "stop_receipt" in a.name]
    assert halted
    validity = phase_validity(world, record)
    assert validity["stimulus"] == "invalid"
    assert validity["recovery"] == validity["cooldown"] == "failed"
    assert scored_phases(world, record) == ["health_check", "baseline"]
    assert_cleaned_up_and_evidence_retained(world, record)


def test_drift_that_clears_before_the_next_sample_still_stopped_the_run(world: World) -> None:
    world.probe.config_drift("sha256:" + "a" * 64, at(world, 120), at(world, 125))
    record = world.run(CASE)
    assert record.end_condition is EndCondition.INVALID
    assert record.result.validity is EvidenceValidity.INVALID


def test_drift_with_a_coincident_stop_trigger_records_both(world: World) -> None:
    world.probe.config_drift("sha256:" + "a" * 64, at(world, 120))
    world.probe.target_outage("sink", at(world, 120))
    record = world.run(CASE)
    kinds = {e.kind for e in record.monitor_events}
    assert kinds == {MonitorKind.TARGET_HEALTH, MonitorKind.CONFIG_DRIFT}
    assert record.end_condition is EndCondition.INVALID
    assert "config_drift" in record.result.flags


def test_out_of_band_profile_change_is_detected_as_drift_and_stops_the_run(world: World) -> None:
    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 20:
            (engine,) = world.site.trex.provider_inventory("res_000001")
            config = dict(engine.attributes["config"])
            config["profile"] = "stl-imix"  # not the profile the manifest pinned
            attributes = {**engine.attributes, "config": config}
            world.provider.replace(engine.evolve(attributes=attributes))

    world.on_tick(hook)
    record = world.run(CASE)
    (event,) = record.monitor_events
    assert event.kind is MonitorKind.CONFIG_DRIFT
    assert event.behaviour is Behaviour.STOP_INVALIDATE
    assert event.subjects == ("profile:req_baseline_http",)
    assert record.end_condition is EndCondition.INVALID
    assert record.result.validity is EvidenceValidity.INVALID
    assert_cleaned_up_and_evidence_retained(world, record)


def test_mid_run_reconfigure_is_refused_by_the_engine(world: World) -> None:
    """T11: ``profile.configure`` on a running engine is ``engine_busy``; the recorded
    profile and budgets are the ones the run started with."""
    seen: list[str] = []

    def hook(run_id, phase, elapsed):
        if phase is RunPhase.STIMULUS and elapsed == 20 and not seen:
            record = world.controller.get(run_id)
            ctx = world.controller._context(record, containment=False)
            receipt = world.site.trex.execute(
                ctx,
                AdapterRequest(
                    operation="stimulus.profile.configure",
                    idempotency_key="out-of-band-1",
                    target="req_baseline_http",
                    parameters={"profile": "astf-tls", "rate_pps": 900000, "duration_seconds": 100},
                ),
            )
            seen.append(receipt.error.code if receipt.error else "accepted")

    world.on_tick(hook)
    record = world.run(CASE)
    assert seen == ["engine_busy"]
    truth = world.package_json(record, "ground_truth.req_baseline_http.json")
    assert truth["profile"] == "astf-http"
    assert record.result.validity is EvidenceValidity.VALID


# --- engines end up where they should -------------------------------------------------------


def test_engines_are_stopped_after_a_stop_and_nothing_runs_on(world: World) -> None:
    world.probe.path_violation("gen", "203.0.113.9", at(world, 120))
    record = world.run(CASE)
    statuses = [
        engine_status(r.attributes)
        for a in world.site.adapters
        for r in a.provider_inventory(record.reservation_id)
    ]
    assert statuses == []  # detached after the stop and the export
    receipts = [
        r
        for a in world.site.adapters
        for r in a.receipt_store.receipts(reservation_id=record.reservation_id)
    ]
    assert any(r.operation == "lifecycle.stop" for r in receipts)
