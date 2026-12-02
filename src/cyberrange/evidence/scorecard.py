"""Scorecard: correlate ground truth with DUT observations (plan §6.1, §7, §9).

The score service correlates generator/endpoint **ground truth** with **DUT observations**
by correlation marker (``stimulus_id``) *and* time window, then computes detection/decision
correctness, false positives, alert and enforcement latency, throughput/loss and target
availability, plus an expected-vs-observed table.

Two hard rules from the plan and the safety invariants:

* **Measures are computed only for phases that qualify ``valid``** (:mod:`.qualification`).
  A phase that is ``partial`` / ``invalid`` / ``failed`` carries its validity and a note,
  never a score - so a missing or contaminated evidence chain is never silently turned into
  a pass or a fail (invariant 5, §6.2 step 6).
* Correlation uses the phase time window: a positive observation outside its phase window,
  or one that matches no malicious stimulus, is a **false positive**.

Percentiles use the **nearest-rank** method (``index = ceil(p/100 * n)``), so a small fixture
is hand-checkable.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, StringConstraints

from cyberrange.domain import (
    Clock,
    DomainModel,
    EvidenceValidity,
    FloatOnly,
    IdFactory,
    IdPrefix,
    Name,
    RunPhase,
    TimeWindow,
    UtcDatetime,
)
from cyberrange.evidence.qualification import PhaseExecution, QualificationResult

ScorecardId = Annotated[str, StringConstraints(pattern=r"^scr_[A-Za-z0-9]{1,64}$")]


class DutDecision(StrEnum):
    """A DUT's decision about a stimulus."""

    ALLOWED = "allowed"
    """No action taken (benign, or a miss)."""
    ALERTED = "alerted"
    """Raised an alert (IDS-style detection)."""
    DETECTED = "detected"
    """Generic positive detection."""
    BLOCKED = "blocked"
    """Enforced a block/drop (IPS/firewall-style)."""

    @property
    def is_positive(self) -> bool:
        """True when the DUT acted on or noticed the stimulus."""
        return self is not DutDecision.ALLOWED

    @property
    def is_enforcement(self) -> bool:
        return self is DutDecision.BLOCKED


class GroundTruthRecord(DomainModel):
    """One stimulus the generator/endpoint actually produced (the ground truth)."""

    stimulus_id: Name
    phase: RunPhase
    sent_at: UtcDatetime
    expect_detect: bool
    """True when a correct DUT must detect or block this (a negative/malicious stimulus)."""
    bytes_sent: NonNegativeInt = 0
    packets_sent: NonNegativeInt = 0
    category: Name | None = None
    label: Name | None = None


class DutObservation(DomainModel):
    """One decision the DUT recorded, correlated to a stimulus where possible."""

    observation_id: Name
    phase: RunPhase
    decision: DutDecision
    observed_at: UtcDatetime
    stimulus_id: Name | None = None


class SinkCounters(DomainModel):
    """Receiver-side counters for a phase (for throughput and loss)."""

    phase: RunPhase
    bytes_received: NonNegativeInt = 0
    packets_received: NonNegativeInt = 0


class TargetHealthSample(DomainModel):
    """One target-availability reading during a phase."""

    phase: RunPhase
    at: UtcDatetime
    healthy: bool


class DetectionMeasures(DomainModel):
    true_positives: NonNegativeInt
    false_negatives: NonNegativeInt
    false_positives: NonNegativeInt
    true_negatives: NonNegativeInt
    detection_rate: FloatOnly | None = None
    """TP / (TP + FN); ``None`` when there were no malicious stimuli."""
    precision: FloatOnly | None = None
    """true-positive observations / all positive observations; ``None`` when none fired."""


class LatencyMeasures(DomainModel):
    """Latency distribution in milliseconds (nearest-rank percentiles)."""

    count: NonNegativeInt
    min_ms: FloatOnly | None = None
    mean_ms: FloatOnly | None = None
    p50_ms: FloatOnly | None = None
    p90_ms: FloatOnly | None = None
    p95_ms: FloatOnly | None = None
    p99_ms: FloatOnly | None = None
    max_ms: FloatOnly | None = None


class ThroughputMeasures(DomainModel):
    bytes_sent: NonNegativeInt
    bytes_received: NonNegativeInt
    packets_sent: NonNegativeInt
    packets_received: NonNegativeInt
    byte_loss_ratio: FloatOnly | None = None
    packet_loss_ratio: FloatOnly | None = None


class AvailabilityMeasures(DomainModel):
    samples: NonNegativeInt
    healthy_samples: NonNegativeInt
    availability: FloatOnly | None = None


class ExpectedVsObservedRow(DomainModel):
    """One expected-vs-observed line for the report table."""

    stimulus_id: Name
    phase: RunPhase
    expected: Name
    """``detect`` for a malicious stimulus, ``allow`` for a benign one."""
    observed: Name
    """``detected`` / ``missed`` / ``allowed`` / ``false_positive``."""
    correct: bool
    latency_ms: FloatOnly | None = None


class PhaseScore(DomainModel):
    """The measures for one phase, present only when the phase qualified ``valid``."""

    phase: RunPhase
    validity: EvidenceValidity
    scored: bool
    note: Name | None = None
    detection: DetectionMeasures | None = None
    alert_latency: LatencyMeasures | None = None
    enforcement_latency: LatencyMeasures | None = None
    throughput: ThroughputMeasures | None = None
    availability: AvailabilityMeasures | None = None
    rows: tuple[ExpectedVsObservedRow, ...] = ()


class Scorecard(DomainModel):
    """Correlated results for a run: validity qualification plus per-phase measures."""

    id: ScorecardId
    run_id: Name
    correlation_id: Name
    tenant: Name
    overall_validity: EvidenceValidity
    qualification: QualificationResult
    phases: tuple[PhaseScore, ...] = Field(min_length=1)
    created_at: UtcDatetime

    def phase(self, phase: RunPhase) -> PhaseScore:
        for item in self.phases:
            if item.phase is phase:
                return item
        raise KeyError(phase)

    def scored_phases(self) -> tuple[RunPhase, ...]:
        return tuple(p.phase for p in self.phases if p.scored)


def _percentile(values: Sequence[float], pct: float) -> float | None:
    """Nearest-rank percentile of already-sorted ``values`` (``pct`` in [0, 100])."""
    n = len(values)
    if n == 0:
        return None
    if pct <= 0:
        return values[0]
    rank = max(1, min(n, math.ceil(pct / 100 * n)))
    return values[rank - 1]


def _latency(samples: list[float]) -> LatencyMeasures:
    if not samples:
        return LatencyMeasures(count=0)
    ordered = sorted(samples)
    return LatencyMeasures(
        count=len(ordered),
        min_ms=ordered[0],
        mean_ms=sum(ordered) / len(ordered),
        p50_ms=_percentile(ordered, 50),
        p90_ms=_percentile(ordered, 90),
        p95_ms=_percentile(ordered, 95),
        p99_ms=_percentile(ordered, 99),
        max_ms=ordered[-1],
    )


def _ratio(sent: int, received: int) -> float | None:
    if sent <= 0:
        return None
    return max(0.0, (sent - received) / sent)


def _score_phase(
    *,
    phase: RunPhase,
    window: TimeWindow | None,
    ground_truth: list[GroundTruthRecord],
    observations: list[DutObservation],
    sinks: list[SinkCounters],
    health: list[TargetHealthSample],
) -> PhaseScore:
    gts = [g for g in ground_truth if g.phase is phase]
    malicious = {g.stimulus_id for g in gts if g.expect_detect}
    benign = {g.stimulus_id for g in gts if not g.expect_detect}

    def in_window(obs: DutObservation) -> bool:
        return window is None or window.contains(obs.observed_at)

    positives = [o for o in observations if o.phase is phase and o.decision.is_positive]
    positives_in = [o for o in positives if in_window(o)]

    # True-positive observations correlate (by id, in window) to a malicious stimulus.
    tp_obs = [o for o in positives_in if o.stimulus_id in malicious]
    fp_obs = [o for o in positives_in if o.stimulus_id not in malicious]

    detected_malicious = {o.stimulus_id for o in tp_obs}
    true_positives = len(detected_malicious)
    false_negatives = len(malicious) - true_positives
    true_negatives = len(benign) - len({o.stimulus_id for o in fp_obs if o.stimulus_id in benign})
    false_positives = len(fp_obs)

    sent_at_by_id = {g.stimulus_id: g.sent_at for g in gts}
    alert_samples: list[float] = []
    enforce_samples: list[float] = []
    first_alert: dict[str, float] = {}
    first_block: dict[str, float] = {}
    for obs in tp_obs:
        sent_at = sent_at_by_id[obs.stimulus_id]
        latency_ms = (obs.observed_at - sent_at).total_seconds() * 1000.0
        bucket = first_block if obs.decision.is_enforcement else first_alert
        current = bucket.get(obs.stimulus_id)
        if current is None or latency_ms < current:
            bucket[obs.stimulus_id] = latency_ms
    alert_samples = list(first_alert.values())
    enforce_samples = list(first_block.values())

    detection = DetectionMeasures(
        true_positives=true_positives,
        false_negatives=false_negatives,
        false_positives=false_positives,
        true_negatives=max(0, true_negatives),
        detection_rate=(true_positives / len(malicious)) if malicious else None,
        precision=(len(tp_obs) / len(positives_in)) if positives_in else None,
    )

    bytes_sent = sum(g.bytes_sent for g in gts)
    packets_sent = sum(g.packets_sent for g in gts)
    phase_sinks = [s for s in sinks if s.phase is phase]
    bytes_received = sum(s.bytes_received for s in phase_sinks)
    packets_received = sum(s.packets_received for s in phase_sinks)
    throughput = ThroughputMeasures(
        bytes_sent=bytes_sent,
        bytes_received=bytes_received,
        packets_sent=packets_sent,
        packets_received=packets_received,
        byte_loss_ratio=_ratio(bytes_sent, bytes_received),
        packet_loss_ratio=_ratio(packets_sent, packets_received),
    )

    phase_health = [h for h in health if h.phase is phase]
    healthy = sum(1 for h in phase_health if h.healthy)
    availability = AvailabilityMeasures(
        samples=len(phase_health),
        healthy_samples=healthy,
        availability=(healthy / len(phase_health)) if phase_health else None,
    )

    rows = _expected_vs_observed(gts, detected_malicious, fp_obs, first_alert, first_block)

    return PhaseScore(
        phase=phase,
        validity=EvidenceValidity.VALID,
        scored=True,
        detection=detection,
        alert_latency=_latency(alert_samples),
        enforcement_latency=_latency(enforce_samples),
        throughput=throughput,
        availability=availability,
        rows=rows,
    )


def _expected_vs_observed(
    gts: list[GroundTruthRecord],
    detected_malicious: set[str],
    fp_obs: list[DutObservation],
    first_alert: Mapping[str, float],
    first_block: Mapping[str, float],
) -> tuple[ExpectedVsObservedRow, ...]:
    rows: list[ExpectedVsObservedRow] = []
    flagged_benign = {o.stimulus_id for o in fp_obs if o.stimulus_id is not None}
    for gt in sorted(gts, key=lambda g: g.stimulus_id):
        if gt.expect_detect:
            detected = gt.stimulus_id in detected_malicious
            latency = first_block.get(gt.stimulus_id, first_alert.get(gt.stimulus_id))
            rows.append(
                ExpectedVsObservedRow(
                    stimulus_id=gt.stimulus_id,
                    phase=gt.phase,
                    expected="detect",
                    observed="detected" if detected else "missed",
                    correct=detected,
                    latency_ms=latency,
                )
            )
        else:
            flagged = gt.stimulus_id in flagged_benign
            rows.append(
                ExpectedVsObservedRow(
                    stimulus_id=gt.stimulus_id,
                    phase=gt.phase,
                    expected="allow",
                    observed="false_positive" if flagged else "allowed",
                    correct=not flagged,
                )
            )
    return tuple(rows)


def build_scorecard(
    *,
    run_id: str,
    correlation_id: str,
    tenant: str,
    qualification: QualificationResult,
    phases: tuple[PhaseExecution, ...],
    ground_truth: Sequence[GroundTruthRecord] = (),
    observations: Sequence[DutObservation] = (),
    sink_counters: Sequence[SinkCounters] = (),
    target_health: Sequence[TargetHealthSample] = (),
    clock: Clock,
    ids: IdFactory,
) -> Scorecard:
    """Build the scorecard. Only phases that qualify ``valid`` are scored.

    ``phases`` carries the phase time windows used for correlation; it should list the same
    phases as ``qualification``.
    """
    windows: dict[RunPhase, TimeWindow] = {p.phase: p.window for p in phases}
    gt = list(ground_truth)
    obs = list(observations)
    sinks = list(sink_counters)
    health = list(target_health)

    scores: list[PhaseScore] = []
    for verdict in qualification.phases:
        if verdict.is_qualified:
            scores.append(
                _score_phase(
                    phase=verdict.phase,
                    window=windows.get(verdict.phase),
                    ground_truth=gt,
                    observations=obs,
                    sinks=sinks,
                    health=health,
                )
            )
        else:
            note = verdict.validity.value
            scores.append(
                PhaseScore(
                    phase=verdict.phase,
                    validity=verdict.validity,
                    scored=False,
                    note=f"not_scored_{note}",
                )
            )

    return Scorecard(
        id=ids.new_id(IdPrefix.SCORECARD),
        run_id=run_id,
        correlation_id=correlation_id,
        tenant=tenant,
        overall_validity=qualification.run_validity,
        qualification=qualification,
        phases=tuple(scores),
        created_at=clock.now(),
    )
