"""Evidence qualification: missing sources and clock drift (AC3, AC4)."""

from __future__ import annotations

from cyberrange.domain import EvidenceValidity, RunPhase
from cyberrange.evidence import (
    ClockDriftSample,
    ObservedSource,
    PhaseExecution,
    RequiredSource,
    qualify,
)

from .conftest import two_phases, window

REQUIRED = (
    RequiredSource(source="trex", kind="ground_truth"),
    RequiredSource(source="ids", kind="dut_evidence"),
)


def _observed(*specs: tuple[str, str, RunPhase]) -> tuple[ObservedSource, ...]:
    return tuple(ObservedSource(source=s, kind=k, phase=p) for s, k, p in specs)


def test_complete_intact_evidence_is_valid() -> None:
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("ids", "dut_evidence", RunPhase.BASELINE),
        ("trex", "ground_truth", RunPhase.STIMULUS),
        ("ids", "dut_evidence", RunPhase.STIMULUS),
    )
    result = qualify(
        phases=two_phases(), required=REQUIRED, observed=observed, max_drift_seconds=1.0
    )
    assert result.run_validity is EvidenceValidity.VALID
    assert result.qualified_phases() == (RunPhase.BASELINE, RunPhase.STIMULUS)


# ---- AC3: a missing required source yields partial/invalid, naming the source ----


def test_some_missing_source_is_partial_and_names_it_never_pass_fail() -> None:
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("ids", "dut_evidence", RunPhase.BASELINE),
        ("trex", "ground_truth", RunPhase.STIMULUS),  # ids missing here
    )
    result = qualify(
        phases=two_phases(), required=REQUIRED, observed=observed, max_drift_seconds=1.0
    )
    stimulus = result.phase(RunPhase.STIMULUS)
    assert stimulus.validity is EvidenceValidity.PARTIAL
    assert stimulus.missing_sources == ("ids",)
    assert "ids" in stimulus.reasons[0]
    # The baseline, fully covered, stays valid; the run rolls up to partial (not valid/failed).
    assert result.phase(RunPhase.BASELINE).validity is EvidenceValidity.VALID
    assert result.run_validity is EvidenceValidity.PARTIAL
    # Qualification never emits a pass/fail verdict.
    assert {p.validity for p in result.phases} <= set(EvidenceValidity)


def test_total_evidence_loss_is_invalid() -> None:
    # Nothing observed for the stimulus phase at all -> telemetry loss -> invalid.
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("ids", "dut_evidence", RunPhase.BASELINE),
    )
    result = qualify(
        phases=two_phases(), required=REQUIRED, observed=observed, max_drift_seconds=1.0
    )
    stimulus = result.phase(RunPhase.STIMULUS)
    assert stimulus.validity is EvidenceValidity.INVALID
    assert set(stimulus.missing_sources) == {"ids", "trex"}
    assert result.run_validity is EvidenceValidity.INVALID


def test_unverified_artifact_makes_phase_invalid() -> None:
    observed = (
        ObservedSource(source="trex", kind="ground_truth", phase=RunPhase.BASELINE),
        ObservedSource(source="ids", kind="dut_evidence", phase=RunPhase.BASELINE, verified=False),
    )
    phases = (PhaseExecution(phase=RunPhase.BASELINE, window=window(0, 100)),)
    result = qualify(phases=phases, required=REQUIRED, observed=observed, max_drift_seconds=1.0)
    baseline = result.phase(RunPhase.BASELINE)
    assert baseline.validity is EvidenceValidity.INVALID
    assert baseline.unverified_sources == ("ids",)


def test_phase_that_did_not_execute_is_failed() -> None:
    phases = (
        PhaseExecution(phase=RunPhase.BASELINE, window=window(0, 100)),
        PhaseExecution(
            phase=RunPhase.STIMULUS,
            window=window(100, 200),
            executed=False,
            collection_error="emergency stop before stimulus",
        ),
    )
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("ids", "dut_evidence", RunPhase.BASELINE),
    )
    result = qualify(phases=phases, required=REQUIRED, observed=observed, max_drift_seconds=1.0)
    assert result.phase(RunPhase.STIMULUS).validity is EvidenceValidity.FAILED
    assert result.run_validity is EvidenceValidity.FAILED


# ---- AC4: clock drift beyond the threshold invalidates only the affected phase ----


def test_clock_drift_over_threshold_invalidates_only_that_phase() -> None:
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("ids", "dut_evidence", RunPhase.BASELINE),
        ("trex", "ground_truth", RunPhase.STIMULUS),
        ("ids", "dut_evidence", RunPhase.STIMULUS),
    )
    drift = (
        ClockDriftSample(source="ids", phase=RunPhase.STIMULUS, drift_seconds=2.5),
        ClockDriftSample(source="trex", phase=RunPhase.BASELINE, drift_seconds=0.1),
    )
    result = qualify(
        phases=two_phases(),
        required=REQUIRED,
        observed=observed,
        drift=drift,
        max_drift_seconds=1.0,
    )
    assert result.phase(RunPhase.BASELINE).validity is EvidenceValidity.VALID
    stimulus = result.phase(RunPhase.STIMULUS)
    assert stimulus.validity is EvidenceValidity.INVALID
    assert stimulus.drift_exceeded_sources == ("ids",)
    assert result.run_validity is EvidenceValidity.INVALID
    assert result.qualified_phases() == (RunPhase.BASELINE,)


def test_drift_at_threshold_is_not_exceeded() -> None:
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("ids", "dut_evidence", RunPhase.BASELINE),
    )
    drift = (ClockDriftSample(source="ids", phase=RunPhase.BASELINE, drift_seconds=1.0),)
    phases = (PhaseExecution(phase=RunPhase.BASELINE, window=window(0, 100)),)
    result = qualify(
        phases=phases, required=REQUIRED, observed=observed, drift=drift, max_drift_seconds=1.0
    )
    assert result.phase(RunPhase.BASELINE).validity is EvidenceValidity.VALID


def test_qualification_is_deterministic() -> None:
    observed = _observed(
        ("trex", "ground_truth", RunPhase.BASELINE),
        ("trex", "ground_truth", RunPhase.STIMULUS),
    )
    first = qualify(
        phases=two_phases(), required=REQUIRED, observed=observed, max_drift_seconds=1.0
    )
    second = qualify(
        phases=two_phases(), required=REQUIRED, observed=observed, max_drift_seconds=1.0
    )
    assert first.compute_hash() == second.compute_hash()
