"""Evidence qualification (plan §6.2 step 6, §9 reliability behaviours).

Given the evidence a test case *requires*, the artifacts actually observed, clock-drift
measurements, and the phase timeline, classify each phase and the run as
``valid`` / ``invalid`` / ``partial`` / ``failed`` (:class:`EvidenceValidity`).

Safety invariant 5 is the heart of this module: telemetry loss or drift over the threshold
makes a phase ``invalid``, and incomplete evidence makes it ``partial``; neither is ever a
pass or a fail. The scorecard then computes measures *only* for phases that qualify
``valid``.

Qualification rule for one phase, in priority order (fail closed):

1. the phase did not execute, or carries a collection error -> ``failed``;
2. any observed source failed hash verification, or drift exceeds the threshold, or every
   required source is missing (total telemetry loss) -> ``invalid``;
3. some (but not all) required sources are present -> ``partial`` (missing ones named);
4. otherwise -> ``valid``.

Run rollup is the most severe phase validity under ``valid < partial < failed < invalid``:
an ``invalid`` (contaminated, untrustworthy) run is the most severe because nothing in it
can be scored; ``failed`` (did not complete) outranks ``partial`` (ran, some evidence
missing).
"""

from __future__ import annotations

from pydantic import Field, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    ContentHash,
    DomainModel,
    DomainValidationError,
    EvidenceValidity,
    FloatOnly,
    Name,
    RunPhase,
    Text,
    TimeWindow,
)
from cyberrange.evidence.artifacts import ArtifactKind

_SEVERITY: dict[EvidenceValidity, int] = {
    EvidenceValidity.VALID: 0,
    EvidenceValidity.PARTIAL: 1,
    EvidenceValidity.FAILED: 2,
    EvidenceValidity.INVALID: 3,
}


class RequiredSource(DomainModel):
    """One evidence source a test case requires, and the phases it applies to."""

    source: Name
    kind: ArtifactKind
    phases: tuple[RunPhase, ...] = ()
    """Empty means the source is required in every executed phase."""

    def applies_to(self, phase: RunPhase) -> bool:
        return not self.phases or phase in self.phases

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.kind.value)


class ObservedSource(DomainModel):
    """One evidence artifact that was actually observed for a phase."""

    source: Name
    kind: ArtifactKind
    phase: RunPhase
    content_hash: ContentHash | None = None
    verified: bool = True
    """False when the artifact was present but failed hash verification (tampered/corrupt)."""

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.kind.value)


class ClockDriftSample(DomainModel):
    """A measured clock-drift reading for a source during a phase (absolute seconds)."""

    source: Name
    phase: RunPhase
    drift_seconds: FloatOnly

    @model_validator(mode="after")
    def _non_negative(self) -> ClockDriftSample:
        if self.drift_seconds < 0:
            raise PydanticCustomError("negative_drift", "drift_seconds is an absolute value")
        return self


class PhaseExecution(DomainModel):
    """Whether and when a phase executed; a collection error makes it ``failed``."""

    phase: RunPhase
    window: TimeWindow
    executed: bool = True
    collection_error: Text | None = None


class PhaseQualification(DomainModel):
    """The validity verdict for one phase, with the reasons that produced it."""

    phase: RunPhase
    validity: EvidenceValidity
    missing_sources: tuple[Name, ...] = ()
    drift_exceeded_sources: tuple[Name, ...] = ()
    unverified_sources: tuple[Name, ...] = ()
    reasons: tuple[Text, ...] = ()

    @property
    def is_qualified(self) -> bool:
        """True only when the phase qualifies ``valid`` (so measures may be computed)."""
        return self.validity is EvidenceValidity.VALID


class QualificationResult(DomainModel):
    """Per-phase verdicts plus the run rollup."""

    run_validity: EvidenceValidity
    phases: tuple[PhaseQualification, ...] = Field(min_length=1)
    max_drift_seconds: FloatOnly

    @model_validator(mode="after")
    def _ordered_unique(self) -> QualificationResult:
        orders = [p.phase.order for p in self.phases]
        if orders != sorted(set(orders)):
            raise PydanticCustomError(
                "phase_order", "phase qualifications must be unique and in timeline order"
            )
        return self

    def phase(self, phase: RunPhase) -> PhaseQualification:
        for item in self.phases:
            if item.phase is phase:
                return item
        raise KeyError(phase)

    def qualified_phases(self) -> tuple[RunPhase, ...]:
        """Phases that qualify ``valid`` (the only ones the scorecard scores)."""
        return tuple(p.phase for p in self.phases if p.is_qualified)


def qualify(
    *,
    phases: tuple[PhaseExecution, ...],
    required: tuple[RequiredSource, ...],
    observed: tuple[ObservedSource, ...],
    drift: tuple[ClockDriftSample, ...] = (),
    max_drift_seconds: float,
) -> QualificationResult:
    """Classify each phase and the run per the rules in the module docstring.

    ``max_drift_seconds`` is the inclusive threshold: a sample strictly greater than it makes
    its phase ``invalid``.
    """
    if not phases:
        raise DomainValidationError("qualification needs at least one phase", code="no_phases")
    if max_drift_seconds < 0:
        raise DomainValidationError(
            "max_drift_seconds must be non-negative", code="invalid_drift_threshold"
        )

    ordered = sorted(phases, key=lambda p: p.phase.order)
    verdicts: list[PhaseQualification] = []
    for execution in ordered:
        verdicts.append(
            _qualify_phase(
                execution=execution,
                required=required,
                observed=observed,
                drift=drift,
                max_drift_seconds=max_drift_seconds,
            )
        )
    run_validity = max(
        (v.validity for v in verdicts),
        key=lambda validity: _SEVERITY[validity],
    )
    return QualificationResult(
        run_validity=run_validity,
        phases=tuple(verdicts),
        max_drift_seconds=max_drift_seconds,
    )


def _qualify_phase(
    *,
    execution: PhaseExecution,
    required: tuple[RequiredSource, ...],
    observed: tuple[ObservedSource, ...],
    drift: tuple[ClockDriftSample, ...],
    max_drift_seconds: float,
) -> PhaseQualification:
    phase = execution.phase
    required_here = [r for r in required if r.applies_to(phase)]
    observed_here = [o for o in observed if o.phase is phase]
    present_keys = {o.key for o in observed_here if o.verified}
    unverified = sorted({o.source for o in observed_here if not o.verified})
    missing = sorted({r.source for r in required_here if r.key not in present_keys})
    drift_exceeded = sorted(
        {d.source for d in drift if d.phase is phase and d.drift_seconds > max_drift_seconds}
    )

    # 1. did not execute / collection error -> failed
    if not execution.executed or execution.collection_error is not None:
        reason = execution.collection_error or "phase did not execute"
        return PhaseQualification(
            phase=phase,
            validity=EvidenceValidity.FAILED,
            missing_sources=tuple(missing),
            drift_exceeded_sources=tuple(drift_exceeded),
            unverified_sources=tuple(unverified),
            reasons=(f"phase failed: {reason}",),
        )

    reasons: list[str] = []
    # 2. integrity broken -> invalid
    total_loss = bool(required_here) and not present_keys.intersection(
        {r.key for r in required_here}
    )
    if unverified or drift_exceeded or total_loss:
        if unverified:
            reasons.append("evidence failed hash verification: " + ", ".join(unverified))
        if drift_exceeded:
            reasons.append(
                f"clock drift exceeds {max_drift_seconds}s: " + ", ".join(drift_exceeded)
            )
        if total_loss:
            reasons.append("no required evidence source was observed (telemetry loss)")
        if missing and not total_loss:
            reasons.append("missing required evidence: " + ", ".join(missing))
        return PhaseQualification(
            phase=phase,
            validity=EvidenceValidity.INVALID,
            missing_sources=tuple(missing),
            drift_exceeded_sources=tuple(drift_exceeded),
            unverified_sources=tuple(unverified),
            reasons=tuple(reasons),
        )

    # 3. some required sources missing -> partial
    if missing:
        return PhaseQualification(
            phase=phase,
            validity=EvidenceValidity.PARTIAL,
            missing_sources=tuple(missing),
            reasons=("missing required evidence: " + ", ".join(missing),),
        )

    # 4. complete and intact -> valid
    return PhaseQualification(phase=phase, validity=EvidenceValidity.VALID)
