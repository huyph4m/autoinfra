"""Run request, record and result models (plan §6.2 steps 5-6, §9, §10.3 steps 6-7).

Everything here is a frozen domain model: a :class:`RunRecord` is replaced, never mutated,
so a stored record is always a consistent snapshot. The record carries the original
:class:`RunRequest`, which is what lets a restarted controller finish, stop or report a run
from the store alone.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, PositiveInt, StringConstraints

from cyberrange.domain import (
    ContentHash,
    CorrelationId,
    DomainModel,
    EvidenceValidity,
    FloatOnly,
    FrozenMap,
    IdempotencyKey,
    Name,
    Principal,
    RangeId,
    ReservationId,
    RunId,
    RunManifest,
    RunPhase,
    RunState,
    Text,
    TransitionRecord,
    UtcDatetime,
)
from cyberrange.testcases import StimulusPlan
from cyberrange.topology import TopologyRevision

PROFILE_VERSION = "1"
"""The profile version the manifest pins and every stimulus configure binds."""

Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{0,79}$")]
ReceiptRef = Annotated[str, StringConstraints(pattern=r"^rct_[A-Za-z0-9]{1,64}$")]


class SafetyThresholds(DomainModel):
    """Monitor thresholds and timeline parameters. They are pinned into the manifest's
    ``parameters`` at request time, so the signature covers them and a run can never be
    loosened after approval."""

    max_clock_drift_seconds: FloatOnly = 2.0
    """A drift sample strictly above this invalidates its phase (T07 inclusive threshold)."""
    min_target_health_ratio: FloatOnly = 0.75
    """Minimum share of targets that must be healthy; below it the stimulus is stopped."""
    monitor_interval_seconds: PositiveInt = 10
    """Monitors are evaluated at least this often inside every phase."""
    recovery_grace_seconds: PositiveInt = 60
    """How long a paused phase waits for telemetry or the clock to recover."""
    health_check_seconds: PositiveInt = 30
    """Planned duration of the dry health check phase."""
    schedule_margin_seconds: PositiveInt = 300
    """Slack added to the planned phases to form the schedule window."""

    def to_parameters(self) -> dict[str, float | int]:
        return {
            "max_clock_drift_seconds": self.max_clock_drift_seconds,
            "min_target_health_ratio": self.min_target_health_ratio,
            "monitor_interval_seconds": self.monitor_interval_seconds,
            "recovery_grace_seconds": self.recovery_grace_seconds,
            "health_check_seconds": self.health_check_seconds,
            "schedule_margin_seconds": self.schedule_margin_seconds,
        }

    @classmethod
    def from_parameters(cls, parameters: Mapping[str, object]) -> SafetyThresholds:
        names = cls.model_fields
        return cls.parse({k: v for k, v in parameters.items() if k in names})


class RunRequest(DomainModel):
    """A request for one run of a resolved stimulus plan (idempotent on its key)."""

    idempotency_key: IdempotencyKey
    requested_by: Principal
    plan: StimulusPlan
    topology_revision: TopologyRevision
    reservation_id: ReservationId
    site: Name
    seed: NonNegativeInt
    starts_at: UtcDatetime
    """Start of the schedule window; the run may not start before it."""
    range_id: RangeId | None = None
    """The Active range the run executes on (required for snapshot-before techniques)."""
    snapshot_receipts: FrozenMap[Name, ReceiptRef] = Field(default_factory=dict)
    """Target node -> receipt of its pre-stimulus snapshot (Atomic Red Team safety rule)."""
    expect_detect: FrozenMap[Name, bool] = Field(default_factory=dict)
    """Requirement id -> whether a correct DUT must detect it (overrides the default rule)."""
    correlation_id: CorrelationId | None = None
    thresholds: SafetyThresholds = SafetyThresholds()

    @property
    def tenant(self) -> str:
        return self.requested_by.tenant


class MonitorKind(StrEnum):
    TRAFFIC_PATH = "traffic_path"
    TARGET_HEALTH = "target_health"
    TELEMETRY_LOSS = "telemetry_loss"
    CLOCK_DRIFT = "clock_drift"
    CONFIG_DRIFT = "config_drift"
    EVIDENCE_STORE = "evidence_store"


class Behaviour(StrEnum):
    """The plan §9 behaviour a monitor maps to."""

    STOP_REVOKE_ISOLATE = "stop_revoke_isolate"
    """Emergency stop the stimulus, revoke the runner identity, isolate the source segment,
    retain evidence."""
    STOP_INVALIDATE = "stop_invalidate"
    """Stop the stimulus and mark the phase invalid (never scored)."""
    PAUSE_INVALIDATE = "pause_invalidate"
    """Pause, mark the phase unqualified, resume only when evidence qualification is
    restored within the grace period; otherwise stop and invalidate."""
    FLAG_DRIFT = "flag_drift"
    """Retired by T34: configuration drift now stops the run (``STOP_INVALIDATE``, plan 10.4).
    Kept so records written earlier still parse; the controller no longer emits it."""


class EndCondition(StrEnum):
    """How a run that went wrong ended (the lifecycle itself always ends Closed)."""

    DEGRADED = "degraded"
    INVALID = "invalid"
    STOPPED = "stopped"

    @property
    def severity(self) -> int:
        return {"degraded": 1, "invalid": 2, "stopped": 3}[self.value]


class EngineRecord(DomainModel):
    """One stimulus engine this run attached (so cleanup acts only on what the run made)."""

    name: Name
    adapter: Name
    requirement_id: Name
    input_kind: Name
    targets: tuple[Name, ...]
    duration_seconds: PositiveInt
    expect_detect: bool
    resource_id: str | None = None
    snapshot_receipt_id: ReceiptRef | None = None


class PhaseRecord(DomainModel):
    phase: RunPhase
    planned_seconds: PositiveInt
    started_at: UtcDatetime | None = None
    ended_at: UtcDatetime | None = None
    executed: bool = False
    note: Text | None = None


class MonitorEvent(DomainModel):
    sequence: PositiveInt
    kind: MonitorKind
    behaviour: Behaviour
    phase: RunPhase
    at: UtcDatetime
    subjects: tuple[Text, ...] = ()
    detail: Text = ""
    resolved: bool = False
    """True when a pause condition cleared within the grace period and the run resumed."""


class StopInfo(DomainModel):
    """The (single) emergency stop of a run; a second stop never overwrites it."""

    source: Name
    """``operator``, ``monitor`` or ``provisioning``."""
    requested_by: Name
    reason: Text
    at: UtcDatetime
    halted_engines: tuple[Name, ...] = ()
    receipt_digests: tuple[ContentHash, ...] = ()


class RunFailure(DomainModel):
    """A step that failed (recorded, never swallowed)."""

    step: Name
    code: Code
    message: Text


class RunResult(DomainModel):
    end_condition: EndCondition | None = None
    validity: EvidenceValidity
    scorecard_id: str | None = None
    package_id: str | None = None
    package_digest: ContentHash | None = None
    package_dir: Text | None = None
    package_verified: bool = False
    artifact_ids: tuple[str, ...] = ()
    flags: tuple[Code, ...] = ()


class RunRecord(DomainModel):
    id: RunId
    request: RunRequest
    tenant: Name
    reservation_id: ReservationId
    correlation_id: CorrelationId
    idempotency_key: IdempotencyKey
    request_hash: ContentHash
    state: RunState = RunState.DRAFT
    history: tuple[TransitionRecord, ...] = ()
    manifest: RunManifest
    approval_request_id: str | None = None
    approved_manifest_hash: ContentHash | None = None
    engines: tuple[EngineRecord, ...] = ()
    phases: tuple[PhaseRecord, ...] = ()
    monitor_events: tuple[MonitorEvent, ...] = ()
    stop: StopInfo | None = None
    identity: Name | None = None
    identity_revoked: bool = False
    isolated_nodes: tuple[Name, ...] = ()
    failures: tuple[RunFailure, ...] = ()
    end_condition: EndCondition | None = None
    result: RunResult | None = None
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @property
    def is_closed(self) -> bool:
        return self.state is RunState.CLOSED

    def phase(self, phase: RunPhase) -> PhaseRecord:
        for item in self.phases:
            if item.phase is phase:
                return item
        raise KeyError(phase)
