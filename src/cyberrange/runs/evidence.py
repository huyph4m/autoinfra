"""Run evidence: required sources, ground-truth mapping and qualification overlays.

Pure helpers the run controller uses to feed T07 (:func:`~cyberrange.evidence.qualify`,
:func:`~cyberrange.evidence.build_scorecard`). The two contracts T07's review put on the
caller are enforced here, not trusted:

* ``qualify`` trusts ``phases`` to be the complete executed timeline and ``required`` to
  reflect the test case. :func:`assert_enforceable` refuses an empty ``required`` and any
  source scoped to a phase that is not on the timeline (it would silently never be
  enforced). The controller passes every planned phase, with ``executed=False`` for one
  that never ran, so a planned-but-omitted phase is ``failed``, never valid.
* an observation that precedes the stimulus it is correlated to is rejected before scoring
  (:func:`reject_early_observations`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta

from cyberrange.domain import DomainValidationError, EvidenceValidity, RunPhase
from cyberrange.evidence import (
    ArtifactKind,
    DutObservation,
    PhaseQualification,
    QualificationResult,
    RequiredSource,
    SinkCounters,
)
from cyberrange.evidence import GroundTruthRecord as ScoredStimulus
from cyberrange.runs.models import EngineRecord
from cyberrange.runs.probe import SourceRef
from cyberrange.stimulus import GroundTruthRecord as StimulusRecord
from cyberrange.testcases import StimulusPlan

HEALTH_SOURCE = "dry_health_check"
TELEMETRY_PHASES: tuple[RunPhase, ...] = (
    RunPhase.BASELINE,
    RunPhase.STIMULUS,
    RunPhase.RECOVERY,
    RunPhase.COOLDOWN,
)
"""Collection runs continuously around the stimulus."""

_NOT_SENT = frozenset({"not_executed", "pending", "skipped"})
_SEVERITY = {
    EvidenceValidity.VALID: 0,
    EvidenceValidity.PARTIAL: 1,
    EvidenceValidity.FAILED: 2,
    EvidenceValidity.INVALID: 3,
}


def telemetry_kind(tag: str) -> ArtifactKind:
    """The evidence kind a test case's expected-telemetry tag is collected as."""
    if tag.endswith("_alert"):
        return ArtifactKind.DUT_EVIDENCE
    if tag == "endpoint":
        return ArtifactKind.TARGET_EVIDENCE
    return ArtifactKind.TELEMETRY


def build_requirements(
    plan: StimulusPlan, engines: Sequence[EngineRecord]
) -> tuple[RequiredSource, ...]:
    """Every evidence source the test case requires, scoped to explicit phases."""
    required: list[RequiredSource] = [
        RequiredSource(
            source=HEALTH_SOURCE, kind=ArtifactKind.OTHER, phases=(RunPhase.HEALTH_CHECK,)
        )
    ]
    for tag in plan.expected_telemetry:
        required.append(
            RequiredSource(source=tag, kind=telemetry_kind(tag), phases=TELEMETRY_PHASES)
        )
    for adapter in sorted({e.adapter for e in engines}):
        required.append(
            RequiredSource(
                source=adapter, kind=ArtifactKind.GROUND_TRUTH, phases=(RunPhase.STIMULUS,)
            )
        )
    return tuple(required)


def source_refs(required: Iterable[RequiredSource]) -> tuple[SourceRef, ...]:
    """The sources the probe is asked about (the health check is the controller's own)."""
    return tuple(
        sorted(
            (
                SourceRef(source=r.source, kind=r.kind)
                for r in required
                if r.kind is not ArtifactKind.OTHER
            ),
            key=lambda s: s.key,
        )
    )


def assert_enforceable(required: Sequence[RequiredSource], timeline: Iterable[RunPhase]) -> None:
    """Refuse requirements ``qualify`` would silently not enforce (T07 review nit)."""
    phases = set(timeline)
    if not required:
        raise DomainValidationError(
            "a run must require at least one evidence source", code="no_required_evidence"
        )
    for item in required:
        missing = sorted(p.value for p in item.phases if p not in phases)
        if missing:
            raise DomainValidationError(
                f"required source {item.source} is scoped to phases not on the timeline",
                code="required_source_phase_missing",
                details={"source": item.source, "phases": missing},
            )


def default_expect_detect(input_kind: str) -> bool:
    """Whether a correct DUT must detect this kind of stimulus (benign profiles: no)."""
    return input_kind != "traffic_profile"


def scoring_ground_truth(
    record: StimulusRecord, engine: EngineRecord, started_at: datetime
) -> tuple[ScoredStimulus, ...]:
    """Map one T11 ground-truth record to the stimuli T07 scores.

    Events that never ran (``not_executed`` / ``pending``) were not sent and are not scored.
    ``sent_at`` is the engine start plus the event's even share of the elapsed time, so the
    timestamps are deterministic and ordered.
    """
    sent = [e for e in record.events if e.status not in _NOT_SENT]
    out: list[ScoredStimulus] = []
    for index, event in enumerate(sent):
        offset = record.elapsed_seconds * index // max(1, len(sent))
        counters = record.counters
        packets = event.count
        raw_bytes = event.metrics.get("bytes")
        if raw_bytes is None and record.tool == "trex":
            raw_bytes = counters.get("bytes_sent")
        out.append(
            ScoredStimulus(
                stimulus_id=f"{engine.name}-{index:03d}",
                phase=RunPhase.STIMULUS,
                sent_at=started_at + timedelta(seconds=offset),
                expect_detect=engine.expect_detect,
                bytes_sent=int(raw_bytes) if isinstance(raw_bytes, int) else 0,
                packets_sent=packets if packets >= 0 else 0,
                category=record.tool,
                label=event.technique_id,
            )
        )
    return tuple(out)


def sink_counters(record: StimulusRecord) -> SinkCounters | None:
    """Receiver-side counters (TRex ground truth carries sent and received packets)."""
    counters = record.counters
    sent = counters.get("packets_sent")
    received = counters.get("packets_received")
    sent_bytes = counters.get("bytes_sent")
    if not (isinstance(sent, int) and isinstance(received, int) and isinstance(sent_bytes, int)):
        return None
    return SinkCounters(
        phase=RunPhase.STIMULUS,
        packets_received=received,
        bytes_received=sent_bytes * received // sent if sent else 0,
    )


def reject_early_observations(
    observations: Sequence[tuple[str, DutObservation]],
    ground_truth: Sequence[ScoredStimulus],
) -> tuple[tuple[tuple[str, DutObservation], ...], tuple[tuple[str, DutObservation], ...]]:
    """Split into (accepted, rejected): an observation dated before the stimulus it names was
    sent is inconsistent evidence (skewed clock or forged) and is never scored."""
    sent_at = {g.stimulus_id: g.sent_at for g in ground_truth}
    accepted: list[tuple[str, DutObservation]] = []
    rejected: list[tuple[str, DutObservation]] = []
    for source, obs in observations:
        sent = sent_at.get(obs.stimulus_id) if obs.stimulus_id is not None else None
        if sent is not None and obs.observed_at < sent:
            rejected.append((source, obs))
        else:
            accepted.append((source, obs))
    return tuple(accepted), tuple(rejected)


def overlay_invalid(
    result: QualificationResult, reasons: Mapping[RunPhase, Sequence[str]]
) -> QualificationResult:
    """Mark phases a safety monitor invalidated ``invalid`` (never scored) and re-roll the
    run validity. Existing verdicts are kept; only a less severe verdict is overridden."""
    if not reasons:
        return result
    phases: list[PhaseQualification] = []
    for verdict in result.phases:
        extra = reasons.get(verdict.phase)
        if extra:
            verdict = PhaseQualification(
                phase=verdict.phase,
                validity=EvidenceValidity.INVALID,
                missing_sources=verdict.missing_sources,
                drift_exceeded_sources=verdict.drift_exceeded_sources,
                unverified_sources=verdict.unverified_sources,
                reasons=(*verdict.reasons, *extra),
            )
        phases.append(verdict)
    run_validity = max((p.validity for p in phases), key=lambda v: _SEVERITY[v])
    return QualificationResult(
        run_validity=run_validity,
        phases=tuple(phases),
        max_drift_seconds=result.max_drift_seconds,
    )


def annotate(
    result: QualificationResult, notes: Mapping[RunPhase, Sequence[str]]
) -> QualificationResult:
    """Add reasons to phases without changing any verdict (e.g. flagged configuration
    drift, which the manifest-authoritative policy flags but does not invalidate)."""
    if not notes:
        return result
    phases = tuple(
        PhaseQualification(
            phase=v.phase,
            validity=v.validity,
            missing_sources=v.missing_sources,
            drift_exceeded_sources=v.drift_exceeded_sources,
            unverified_sources=v.unverified_sources,
            reasons=(*v.reasons, *notes.get(v.phase, ())),
        )
        for v in result.phases
    )
    return QualificationResult(
        run_validity=result.run_validity, phases=phases, max_drift_seconds=result.max_drift_seconds
    )
