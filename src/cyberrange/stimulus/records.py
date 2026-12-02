"""Ground-truth and stop records produced by the simulated stimulus drivers (plan §5, §9).

These are the normalized, hash-stable facts a stimulus run leaves behind: a
:class:`GroundTruthRecord` (generator counters, stream or technique outcomes, ATT&CK
mapping, timing) and, when a run is halted, a :class:`StopReceipt`. They carry identifiers
and counters only -- never packet bytes, payloads, exploit code or commands -- and every
field is deterministic in the run's seed and inputs, so the same seed and inputs give a
byte-identical record (plan §9 "traffic and endpoint ground truth").
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

from pydantic import Field, NonNegativeInt, StringConstraints

from cyberrange.domain import (
    ContentHash,
    DomainModel,
    FrozenMap,
    JsonData,
    Name,
    ReservationId,
    SafeInt,
    canonical_hash,
    canonical_json,
)

Label = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/@ -]{0,199}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{0,79}$")]
Detail = Annotated[str, StringConstraints(pattern=r"^[\w ./:@=,()\[\]+-]*$", max_length=200)]
"""A short, optional human-readable detail (metadata only): may be empty; allows the
punctuation the simulated drivers use (``agent=host``, ``name (variant)``). It is never a
command or a secret, and the receipt's output screening re-checks it regardless."""


class StopReason(StrEnum):
    """Why a running stimulus stopped (plan §9 reliability behaviours)."""

    COMPLETED = "completed"
    """The planned duration elapsed normally."""
    DURATION_BUDGET_REACHED = "duration_budget_reached"
    """The duration budget was reached and the run stopped itself."""
    OPERATOR_STOP = "operator_stop"
    """A ``stimulus.run.stop`` request stopped it."""
    EMERGENCY_STOP = "emergency_stop"
    """A ``lifecycle.stop`` (emergency stop) halted every running stimulus."""
    PATH_VIOLATION = "path_violation"
    """A traffic-path or egress violation forced a stop."""


class GroundTruthEvent(DomainModel):
    """One recorded ground-truth event: a generator phase, a crafted stream, an executed
    ATT&CK technique or a Caldera operation step. Metadata only."""

    phase: Code
    name: Label
    status: Code
    technique_id: Label | None = None
    count: SafeInt = 0
    detail: Detail = ""
    metrics: FrozenMap[Code, JsonData] = Field(default_factory=dict)


class GroundTruthRecord(DomainModel):
    """The normalized ground truth of one stimulus run (frozen, hash-stable)."""

    tool: Name
    engine: Label
    reservation_id: ReservationId
    profile: Label
    profile_version: Label
    mode: Code
    seed: SafeInt
    planned_seconds: NonNegativeInt
    elapsed_seconds: NonNegativeInt
    partial: bool = False
    stop_reason: StopReason = StopReason.COMPLETED
    counters: FrozenMap[Code, JsonData] = Field(default_factory=dict)
    events: tuple[GroundTruthEvent, ...] = ()
    attack_mapping: tuple[Label, ...] = ()
    port_health: FrozenMap[Label, Code] = Field(default_factory=dict)
    cleanup_state: Code = "not_required"
    telemetry_references: tuple[Label, ...] = ()

    def digest(self) -> str:
        """Content hash of the record (for evidence and the run manifest)."""
        return canonical_hash(self)

    def size_bytes(self) -> int:
        """Deterministic byte size of the canonical record (for artifact references)."""
        return len(canonical_json(self).encode("utf-8"))


class StopReceipt(DomainModel):
    """Proof that a stimulus run was halted, retaining the results gathered so far.

    Emitted by ``stimulus.run.stop`` and by the emergency stop (``lifecycle.stop``). It
    never erases evidence: ``ground_truth_digest`` pins the partial record kept on the
    engine (plan §9, invariant 5).
    """

    engine: Label
    reservation_id: ReservationId
    reason: StopReason
    stopped_at: Annotated[str, StringConstraints(max_length=40)]
    results_retained: bool = True
    partial: bool = True
    elapsed_seconds: NonNegativeInt = 0
    planned_seconds: NonNegativeInt = 0
    ground_truth_digest: ContentHash | None = None

    def to_summary(self) -> dict[str, Any]:
        """JSON-safe summary for a receipt's ``outputs`` or an engine attribute."""
        return self.model_dump(mode="json")
