"""Scorecard maths on a hand-computed fixture, and measures only for qualified phases (AC5)."""

from __future__ import annotations

from datetime import timedelta

from cyberrange.domain import EvidenceValidity, FixedClock, RunPhase, SequentialIdFactory
from cyberrange.evidence import (
    DutDecision,
    DutObservation,
    GroundTruthRecord,
    ObservedSource,
    PhaseExecution,
    RequiredSource,
    SinkCounters,
    TargetHealthSample,
    build_scorecard,
    qualify,
)

from .conftest import BASE, at, two_phases, window

PHASE = RunPhase.BASELINE
BASELINE_ONLY = (PhaseExecution(phase=PHASE, window=window(0, 100)),)


def _valid_qualification(phases: tuple[PhaseExecution, ...] = BASELINE_ONLY) -> object:
    # No required sources -> every executed phase qualifies valid, so it gets scored.
    return qualify(phases=phases, required=(), observed=(), max_drift_seconds=1.0)


def _gt(stimulus_id: str, *, detect: bool, **kw: object) -> GroundTruthRecord:
    return GroundTruthRecord(
        stimulus_id=stimulus_id, phase=PHASE, sent_at=at(1), expect_detect=detect, **kw
    )


def _obs(
    obs_id: str, decision: DutDecision, latency_ms: float, stimulus_id: str | None
) -> DutObservation:
    return DutObservation(
        observation_id=obs_id,
        phase=PHASE,
        decision=decision,
        observed_at=BASE + timedelta(seconds=1, milliseconds=latency_ms),
        stimulus_id=stimulus_id,
    )


def _hand_fixture() -> tuple[list[GroundTruthRecord], list[DutObservation], list[SinkCounters]]:
    ground_truth = [
        _gt("m1", detect=True, bytes_sent=1000, packets_sent=10),
        _gt("m2", detect=True),
        _gt("m3", detect=True),
        _gt("m4", detect=True),
        _gt("m5", detect=True),
        _gt("m6", detect=True),  # never detected -> false negative
        _gt("b1", detect=False),  # benign, will be wrongly alerted -> false positive
        _gt("b2", detect=False),  # benign, correctly left alone -> true negative
    ]
    observations = [
        _obs("o1", DutDecision.ALERTED, 10, "m1"),
        _obs("o2", DutDecision.ALERTED, 20, "m2"),
        _obs("o3", DutDecision.ALERTED, 30, "m3"),
        _obs("o4", DutDecision.ALERTED, 40, "m4"),
        _obs("o5", DutDecision.BLOCKED, 50, "m5"),
        _obs("o6", DutDecision.ALERTED, 5, "b1"),  # benign flagged -> FP
        _obs("o7", DutDecision.ALERTED, 7, None),  # spurious alert -> FP
    ]
    sinks = [SinkCounters(phase=PHASE, bytes_received=800, packets_received=9)]
    return ground_truth, observations, sinks


def test_scorecard_math_on_hand_fixture() -> None:
    ground_truth, observations, sinks = _hand_fixture()
    health = [
        TargetHealthSample(phase=PHASE, at=at(t), healthy=h)
        for t, h in [(10, True), (20, True), (30, True), (40, False)]
    ]
    scorecard = build_scorecard(
        run_id="run_000001",
        correlation_id="cor_000001",
        tenant="tenant-a",
        qualification=_valid_qualification(),
        phases=BASELINE_ONLY,
        ground_truth=ground_truth,
        observations=observations,
        sink_counters=sinks,
        target_health=health,
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    score = scorecard.phase(PHASE)
    assert score.scored is True

    det = score.detection
    assert det is not None
    assert (det.true_positives, det.false_negatives) == (5, 1)
    assert det.false_positives == 2
    assert det.true_negatives == 1
    assert det.detection_rate == 5 / 6
    assert det.precision == 5 / 7  # 5 true-positive obs out of 7 positive obs

    # Alert latencies [10, 20, 30, 40] ms, nearest-rank percentiles.
    alert = score.alert_latency
    assert alert is not None
    assert alert.count == 4
    assert alert.min_ms == 10.0
    assert alert.max_ms == 40.0
    assert alert.mean_ms == 25.0
    assert alert.p50_ms == 20.0  # ceil(0.50*4)=2 -> 2nd value
    assert alert.p90_ms == 40.0  # ceil(0.90*4)=4 -> 4th value
    assert alert.p95_ms == 40.0

    enforce = score.enforcement_latency
    assert enforce is not None
    assert enforce.count == 1
    assert enforce.p50_ms == 50.0

    tput = score.throughput
    assert tput is not None
    assert (tput.bytes_sent, tput.bytes_received) == (1000, 800)
    assert tput.byte_loss_ratio == 0.2
    assert tput.packet_loss_ratio == 0.1

    avail = score.availability
    assert avail is not None
    assert (avail.samples, avail.healthy_samples) == (4, 3)
    assert avail.availability == 0.75


def test_expected_vs_observed_table_rows() -> None:
    ground_truth, observations, sinks = _hand_fixture()
    scorecard = build_scorecard(
        run_id="run_000001",
        correlation_id="cor_000001",
        tenant="tenant-a",
        qualification=_valid_qualification(),
        phases=BASELINE_ONLY,
        ground_truth=ground_truth,
        observations=observations,
        sink_counters=sinks,
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    rows = {r.stimulus_id: r for r in scorecard.phase(PHASE).rows}
    assert rows["m1"].observed == "detected" and rows["m1"].correct
    assert rows["m6"].observed == "missed" and not rows["m6"].correct
    assert rows["b1"].observed == "false_positive" and not rows["b1"].correct
    assert rows["b2"].observed == "allowed" and rows["b2"].correct


def test_measures_only_for_qualified_phases() -> None:
    # Stimulus phase is partial (one of two required sources present); it must not be scored.
    required = (
        RequiredSource(source="trex", kind="ground_truth"),
        RequiredSource(source="ids", kind="dut_evidence"),
    )
    observed = (
        ObservedSource(source="trex", kind="ground_truth", phase=RunPhase.BASELINE),
        ObservedSource(source="ids", kind="dut_evidence", phase=RunPhase.BASELINE),
        ObservedSource(source="trex", kind="ground_truth", phase=RunPhase.STIMULUS),
    )
    qualification = qualify(
        phases=two_phases(), required=required, observed=observed, max_drift_seconds=1.0
    )
    assert qualification.phase(RunPhase.STIMULUS).validity is EvidenceValidity.PARTIAL

    # Supply ground truth/observations for the stimulus phase anyway.
    scorecard = build_scorecard(
        run_id="run_000001",
        correlation_id="cor_000001",
        tenant="tenant-a",
        qualification=qualification,
        phases=two_phases(),
        ground_truth=[
            GroundTruthRecord(
                stimulus_id="m1", phase=RunPhase.STIMULUS, sent_at=at(110), expect_detect=True
            )
        ],
        observations=[
            DutObservation(
                observation_id="o1",
                phase=RunPhase.STIMULUS,
                decision=DutDecision.BLOCKED,
                observed_at=at(111),
                stimulus_id="m1",
            )
        ],
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    stimulus = scorecard.phase(RunPhase.STIMULUS)
    assert stimulus.scored is False
    assert stimulus.detection is None
    assert stimulus.note == "not_scored_partial"
    assert scorecard.overall_validity is EvidenceValidity.PARTIAL
    assert scorecard.scored_phases() == (RunPhase.BASELINE,)


def test_positive_observation_outside_window_is_not_correlated() -> None:
    # A detection that lands outside the phase window cannot be correlated: it is dropped,
    # so the malicious stimulus counts as missed (correlation is by id AND time window).
    ground_truth = [_gt("m1", detect=True)]
    observations = [
        DutObservation(
            observation_id="late",
            phase=PHASE,
            decision=DutDecision.BLOCKED,
            observed_at=at(500),  # outside window(0, 100)
            stimulus_id="m1",
        )
    ]
    scorecard = build_scorecard(
        run_id="run_000001",
        correlation_id="cor_000001",
        tenant="tenant-a",
        qualification=_valid_qualification(),
        phases=BASELINE_ONLY,
        ground_truth=ground_truth,
        observations=observations,
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )
    det = scorecard.phase(PHASE).detection
    assert det is not None
    assert det.true_positives == 0
    assert det.false_negatives == 1
    assert det.false_positives == 0  # the late obs is out of window, so it is dropped entirely


def test_scorecard_is_deterministic() -> None:
    ground_truth, observations, sinks = _hand_fixture()

    def build() -> object:
        return build_scorecard(
            run_id="run_000001",
            correlation_id="cor_000001",
            tenant="tenant-a",
            qualification=_valid_qualification(),
            phases=BASELINE_ONLY,
            ground_truth=ground_truth,
            observations=observations,
            sink_counters=sinks,
            clock=FixedClock(),
            ids=SequentialIdFactory(),
        )

    assert build().compute_hash() == build().compute_hash()
