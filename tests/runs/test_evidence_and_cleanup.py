"""Evidence collection, qualification inputs and cleanup (plan §9, invariants 3 and 5)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.adapters import AdapterRequest, ReceiptStatus
from cyberrange.adapters.model import ErrorInfo
from cyberrange.domain import (
    DomainValidationError,
    EvidenceValidity,
    RunPhase,
    RunState,
    derive_key,
)
from cyberrange.evidence import (
    ArtifactKind,
    DutDecision,
    DutObservation,
    GroundTruthRecord,
    PhaseQualification,
    QualificationResult,
    RequiredSource,
)
from cyberrange.runs import EndCondition, RunPreconditionError
from cyberrange.runs import evidence as ev
from cyberrange.stimulus import plant_range_node

from .conftest import TENANT, World

CASE = "tcs_ipsBaselineHttp"


def package_text(record, name: str) -> str:
    return (Path(record.result.package_dir) / "artifacts" / name).read_text("utf-8")


def test_evidence_is_stored_in_t07_and_the_package_matches_it(world: World) -> None:
    record = world.run("tcs_bundleIpsEdr")
    stored = {a.name: a for a in world.artifacts.list(TENANT, run_id=record.id)}
    assert {
        "run_manifest.json",
        "health_check.json",
        "qualification.json",
        "scorecard.json",
        "target_health.json",
        "monitor_events.json",
        "dut_evidence.ips_alert.json",
        "dut_evidence.edr_alert.json",
        "telemetry.flow.json",
        "telemetry.endpoint.json",
        "ground_truth.req_bundle_baseline.json",
        "ground_truth.req_bundle_craft.json",
        "ground_truth.req_bundle_endpoint.json",
    } <= set(stored)
    assert world.package_json(record, "run_manifest.json")["run_id"] == record.id
    assert record.manifest.to_json() == package_text(record, "run_manifest.json")
    for artifact in stored.values():
        world.artifacts.verify(TENANT, artifact.id)  # content still hashes true
    kinds = {a.kind for a in stored.values()}
    assert {
        ArtifactKind.RUN_MANIFEST,
        ArtifactKind.GROUND_TRUTH,
        ArtifactKind.DUT_EVIDENCE,
        ArtifactKind.TELEMETRY,
        ArtifactKind.TARGET_EVIDENCE,
        ArtifactKind.SCORECARD,
    } <= kinds
    audit_lines = package_text(record, "lifecycle_audit.jsonl")
    assert "run.state.change" in audit_lines and "adapter.call" in audit_lines


def test_ground_truth_is_exported_before_any_engine_is_detached(world: World) -> None:
    record = world.run("tcs_bundleIpsEdr")
    by_key = {r.idempotency_key: r for r in world.receipts(record)}
    detaches = world.receipts(record, "stimulus.engine.detach")
    assert len(detaches) == 3
    for detach in detaches:
        export = by_key[derive_key("run", record.id, "export", detach.target)]
        assert export.operation == "stimulus.results.export"
        assert (export.finished_at, export.id) < (detach.finished_at, detach.id)
        assert export.id < detach.id  # receipt ids are issued in call order


def test_an_engine_whose_ground_truth_was_not_exported_is_never_detached(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Detaching erases the engine's ground truth, so an engine that could not be exported
    is left for an operator (invariant 5)."""
    original = world.site.trex.execute
    failing_key = derive_key("run", "run_000001", "export", "req_baseline_http")

    def execute(context, request: AdapterRequest):
        receipt = original(context, request)
        if request.idempotency_key == failing_key:
            error = ErrorInfo(code="provider_error", message="export failed")
            return receipt.evolve(status=ReceiptStatus.FAILED, error=error)
        return receipt

    monkeypatch.setattr(world.site.trex, "execute", execute)
    record = world.run(CASE)
    assert record.state is RunState.CLOSED
    assert any(f.step.startswith("export") for f in record.failures)
    # the engine still exists (not detached), holding the only copy of its ground truth
    assert [r.name for r in world.site.trex.provider_inventory(record.reservation_id)] == [
        "req_baseline_http"
    ]
    assert world.receipts(record, "stimulus.engine.detach") == []
    assert record.result.validity is not EvidenceValidity.VALID  # no ground truth: partial


def test_cleanup_acts_only_on_engines_the_run_attached(world: World) -> None:
    """Invariant 3: other engines, other reservations and the planted range nodes survive."""
    other_reservation = "res_000002"
    plant_range_node(world.provider, other_reservation, "sink", tenant=TENANT, os="linux")
    # an unrelated engine of another reservation, created through the same adapter
    from cyberrange.adapters.testing import make_context as _ctx

    ctx = _ctx(world.clock, other_reservation, "cor_000077", tenant=TENANT).evolve(
        credentials={"engine_control": "secret://other/engine-control"}
    )
    world.site.trex.execute(
        ctx,
        AdapterRequest(
            operation="stimulus.engine.attach",
            idempotency_key="other-attach",
            target="foreign-engine",
            parameters={"targets": ["sink"]},
        ),
    ).raise_for_status()
    record = world.run(CASE)
    assert [r.name for r in world.site.trex.provider_inventory(other_reservation)] == [
        "foreign-engine"
    ]
    # the run's own engines and the rows it planted are gone; another reservation's survive
    assert world.site.trex.provider_inventory(record.reservation_id) == ()
    assert world.planted(record.reservation_id) == []
    assert [r.name for r in world.planted(other_reservation)] == ["sink"]


def test_only_range_owned_lab_data_nodes_are_planted(world: World) -> None:
    seen: list[list] = []
    world.on_tick(lambda *_: seen.append(world.planted()))
    world.run(CASE)
    planted = seen[0]
    # gen, dut, sensor, ... are not targets
    assert {r.name for r in planted} == {"db", "ep", "sink"}
    assert {r.tenant for r in planted} == {TENANT}
    assert all(r.attributes["plane"] == "lab_data" and r.attributes["range_owned"] for r in planted)


# --- qualification inputs (T07 review nit) ---------------------------------------------


def test_requirements_cover_the_whole_timeline_and_are_never_empty(world: World) -> None:
    plan = world.plan("tcs_bundleIpsEdr")
    record = world.controller.request_run(world.request(plan))
    engines = world.controller._engine_specs(record.request, _case(world, plan))
    required = ev.build_requirements(plan, engines)
    names = {(r.source, r.kind) for r in required}
    assert ("dry_health_check", ArtifactKind.OTHER) in names
    assert ("ips_alert", ArtifactKind.DUT_EVIDENCE) in names
    assert ("edr_alert", ArtifactKind.DUT_EVIDENCE) in names
    assert ("flow", ArtifactKind.TELEMETRY) in names
    assert ("trex", ArtifactKind.GROUND_TRUTH) in names
    timeline = [p.phase for p in record.manifest.schedule.phases]
    ev.assert_enforceable(required, timeline)
    assert all(r.phases for r in required)  # every source is scoped to explicit phases


def _case(world: World, plan):
    return world.controller._catalog.get(
        plan.test_case.test_case_id, plan.test_case.number
    ).test_case


def test_qualification_inputs_that_would_enforce_nothing_are_refused() -> None:
    timeline = [RunPhase.BASELINE, RunPhase.STIMULUS]
    with pytest.raises(DomainValidationError) as empty:
        ev.assert_enforceable((), timeline)
    assert empty.value.code == "no_required_evidence"
    scoped_elsewhere = RequiredSource(
        source="ips_alert", kind=ArtifactKind.DUT_EVIDENCE, phases=(RunPhase.COOLDOWN,)
    )
    with pytest.raises(DomainValidationError) as missing:
        ev.assert_enforceable((scoped_elsewhere,), timeline)
    assert missing.value.code == "required_source_phase_missing"


def test_phases_that_never_ran_are_failed_not_omitted(world: World) -> None:
    world.probe.target_outage("sink", world.clock.now())  # unhealthy from the start
    record = world.run(CASE)
    card = world.package_json(record, "qualification.json")
    by_phase = {p["phase"]: p["validity"] for p in card["phases"]}
    assert set(by_phase) == {"health_check", "baseline", "stimulus", "recovery", "cooldown"}
    assert by_phase["health_check"] == "failed"
    assert by_phase["baseline"] == by_phase["stimulus"] == "failed"
    assert record.end_condition is EndCondition.INVALID
    assert record.result.validity is EvidenceValidity.FAILED
    assert record.state is RunState.CLOSED and record.engines  # cleaned up what it attached
    assert world.site.trex.provider_inventory(record.reservation_id) == ()


def test_observations_dated_before_their_stimulus_are_rejected_not_scored(world: World) -> None:
    sent = world.clock.now()
    stimulus = GroundTruthRecord(
        stimulus_id="s-1", phase=RunPhase.STIMULUS, sent_at=sent, expect_detect=True
    )
    early = DutObservation(
        observation_id="o-1",
        phase=RunPhase.STIMULUS,
        decision=DutDecision.ALERTED,
        observed_at=sent.replace(year=sent.year - 1),
        stimulus_id="s-1",
    )
    ok = early.evolve(observation_id="o-2", observed_at=sent)
    accepted, rejected = ev.reject_early_observations(
        [("ips_alert", early), ("ips_alert", ok)], [stimulus]
    )
    assert [o.observation_id for _, o in accepted] == ["o-2"]
    assert [o.observation_id for _, o in rejected] == ["o-1"]


def test_an_early_dut_observation_makes_the_run_invalid_not_a_missed_detection(
    world: World,
) -> None:
    world.probe.early_observation("req_header_variation-000", seconds_before=5)
    record = world.run("tcs_ipsMalformedHeader")
    assert record.result.validity is EvidenceValidity.INVALID
    events = world.package_json(record, "monitor_events.json")
    assert events["rejected_observations"] == ["ips_alert"]
    dut = world.package_json(record, "dut_evidence.ips_alert.json")
    assert dut["observations"][0]["rejected"] is True
    card = world.package_json(record, "scorecard.json")
    stimulus = next(p for p in card["phases"] if p["phase"] == "stimulus")
    assert stimulus["scored"] is False and stimulus["detection"] is None


def test_a_missed_detection_is_a_score_not_a_validity_problem(world: World) -> None:
    world.probe.miss("req_header_variation-000")
    record = world.run("tcs_ipsMalformedHeader")
    assert record.result.validity is EvidenceValidity.VALID
    card = world.package_json(record, "scorecard.json")
    stimulus = next(p for p in card["phases"] if p["phase"] == "stimulus")
    assert stimulus["detection"]["false_negatives"] == 1
    assert stimulus["detection"]["detection_rate"] == 0.0


def test_overlay_marks_only_the_named_phase_invalid() -> None:
    base = QualificationResult(
        run_validity=EvidenceValidity.PARTIAL,
        phases=(
            PhaseQualification(phase=RunPhase.BASELINE, validity=EvidenceValidity.VALID),
            PhaseQualification(phase=RunPhase.STIMULUS, validity=EvidenceValidity.PARTIAL),
        ),
        max_drift_seconds=2.0,
    )
    out = ev.overlay_invalid(base, {RunPhase.STIMULUS: ["target health breach"]})
    assert out.phase(RunPhase.BASELINE).validity is EvidenceValidity.VALID
    assert out.phase(RunPhase.STIMULUS).validity is EvidenceValidity.INVALID
    assert "target health breach" in out.phase(RunPhase.STIMULUS).reasons
    assert out.run_validity is EvidenceValidity.INVALID
    assert ev.overlay_invalid(base, {}) is base


def test_pins_that_do_not_match_what_is_deployed_are_refused(world: World) -> None:
    plan = world.plan("tcs_ipsBaselineHttp")
    # the adapter at the site is not the version/manifest the plan pinned
    pin = plan.adapters[0].evolve(manifest_hash="sha256:" + "9" * 64)
    forged = plan.evolve(
        adapters=(pin,),
        bindings=tuple(b.evolve(adapter=pin) for b in plan.bindings),
    )
    with pytest.raises(RunPreconditionError) as err:
        world.controller.request_run(world.request(forged))
    assert err.value.code == "adapter_pin_mismatch"
    assert world.controller.list_runs() == ()


def test_a_plan_for_another_topology_revision_is_refused(world: World) -> None:
    plan = world.plan("tcs_ipsBaselineHttp")
    other_hash = "sha256:" + "8" * 64
    changed = plan.evolve(topology_revision=plan.topology_revision.evolve(content_hash=other_hash))
    with pytest.raises(RunPreconditionError) as err:
        world.controller.request_run(world.request(changed, topology_revision=world.topology))
    assert err.value.code == "topology_revision_mismatch"
