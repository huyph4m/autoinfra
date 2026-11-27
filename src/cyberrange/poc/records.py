"""State records the POC services persist (all frozen; replaced, never mutated)."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field, PositiveInt, StringConstraints, model_validator

from cyberrange.domain import (
    ContentHash,
    ControlClass,
    CorrelationId,
    DomainModel,
    EvidenceValidity,
    IdempotencyKey,
    IdPrefix,
    Name,
    Plane,
    RangeId,
    ReservationId,
    RevisionRef,
    Text,
    UtcDatetime,
    prefixed_id,
)
from cyberrange.poc.blueprints import GateObservations
from cyberrange.poc.models import PocCharter, screen_text

K_CLOSEOUT = "closeout"
GrantId = prefixed_id(IdPrefix.ACCESS_GRANT)
ApprovalRequestRef = Annotated[str, StringConstraints(pattern=r"^apq_[A-Za-z0-9]{1,64}$")]


class CharterRecord(DomainModel):
    """A stored charter, the hash approvals bind to, and its approval request."""

    charter: PocCharter
    charter_hash: ContentHash
    tenant: Name
    idempotency_key: IdempotencyKey
    created_by: Name
    created_at: UtcDatetime
    correlation_id: CorrelationId
    approval_request_id: ApprovalRequestRef | None = None


class ReservationBinding(DomainModel):
    """The one charter a reservation runs under (a reservation never has two)."""

    reservation_id: ReservationId
    charter_id: str
    charter_hash: ContentHash
    tenant: Name
    bound_by: Name
    bound_at: UtcDatetime


class BaselineCheck(StrEnum):
    """What a healthy baseline must show before any negative stimulus (plan §7, §10.4 step 3)."""

    FORWARDING = "forwarding"
    ROUTING = "routing"
    TIME_SYNC = "time_sync"
    APPLICATION_BEHAVIOR = "application_behavior"
    CAPTURE_QUALITY = "capture_quality"
    TELEMETRY = "telemetry"
    PRODUCT_LOG_DELIVERY = "product_log_delivery"
    POLICY_STATE_CLEAN = "policy_state_clean"


REQUIRED_BASELINE_CHECKS: tuple[BaselineCheck, ...] = tuple(BaselineCheck)
"""Every check is required; a missing reading is unhealthy (fail closed)."""


class BaselineReading(DomainModel):
    check: BaselineCheck
    passed: bool
    detail: Text = ""

    @model_validator(mode="after")
    def _screen(self) -> BaselineReading:
        screen_text(detail=self.detail)
        return self


class BaselineRecord(DomainModel):
    readings: tuple[BaselineReading, ...]
    healthy: bool
    failed: tuple[BaselineCheck, ...] = ()
    recorded_by: Name
    recorded_at: UtcDatetime


class SessionRun(DomainModel):
    """A run the session let through, and (once known) how its evidence qualified."""

    run_id: Name
    enforcement_mode: Name
    negative: bool
    validity: EvidenceValidity | None = None
    package_verified: bool = False
    requested_at: UtcDatetime


class EnforcementRecord(DomainModel):
    enabled_by: Name
    enabled_at: UtcDatetime
    approval_request_id: ApprovalRequestRef
    subject_hash: ContentHash
    observe_run_ids: tuple[Name, ...] = ()
    observe_waived: bool = False


class PocSession(DomainModel):
    """The POC-level state of one range under a charter (keyed by reservation)."""

    reservation_id: ReservationId
    charter_id: str
    charter_hash: ContentHash
    tenant: Name
    control_class: ControlClass
    correlation_id: CorrelationId
    topology: RevisionRef
    range_id: RangeId | None = None
    opened_by: Name
    opened_at: UtcDatetime
    updated_at: UtcDatetime
    baseline: BaselineRecord | None = None
    observations: GateObservations = GateObservations()
    observations_by: Name | None = None
    """Who last attested the observations (bypass test, business baseline)."""
    range_attached_by: Name | None = None
    enforcement_request_id: ApprovalRequestRef | None = None
    enforcement: EnforcementRecord | None = None
    runs: tuple[SessionRun, ...] = ()

    @property
    def baseline_healthy(self) -> bool:
        return self.baseline is not None and self.baseline.healthy

    @property
    def enforcement_enabled(self) -> bool:
        return self.enforcement is not None

    def observe_run_ids(self) -> tuple[str, ...]:
        return tuple(
            r.run_id
            for r in self.runs
            if r.enforcement_mode == "observation"
            and r.negative
            and r.validity is EvidenceValidity.VALID
            and r.package_verified
        )


class VendorGrantStatus(StrEnum):
    REQUESTED = "requested"
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class VendorGrant(DomainModel):
    """Just-in-time vendor management access to DUT management ports (plan §7, §11)."""

    id: GrantId  # type: ignore[valid-type]
    reservation_id: ReservationId
    charter_id: str
    tenant: Name
    principal: Name
    targets: tuple[Name, ...] = Field(min_length=1)
    zone: Plane = Plane.MANAGEMENT
    boundary_nodes: tuple[Name, ...] = ()
    """The management-plane nodes the grant spans (DUT management ports and switches)."""
    requested_seconds: PositiveInt
    latest_expiry: UtcDatetime
    """The end of the reservation or charter window, whichever is first: never exceeded."""
    status: VendorGrantStatus = VendorGrantStatus.REQUESTED
    requested_at: UtcDatetime
    request_hash: ContentHash
    approval_request_id: ApprovalRequestRef | None = None
    activated_at: UtcDatetime | None = None
    expires_at: UtcDatetime | None = None
    revoked_at: UtcDatetime | None = None
    revoked_by: Name | None = None
    revoke_reason: Text = ""
    correlation_id: CorrelationId


class CloseoutStep(StrEnum):
    VENDOR_ACCESS_REVOKED = "vendor_access_revoked"
    EVIDENCE_RETAINED = "evidence_retained"
    DUT_RESTORED = "dut_restored"
    SECRETS_REMOVED = "secrets_removed"
    LICENCES_REMOVED = "licences_removed"
    RANGE_RELEASED = "range_released"


class CloseoutEntry(DomainModel):
    step: CloseoutStep
    done_by: Name
    done_at: UtcDatetime
    detail: Text = ""
    refs: tuple[Text, ...] = ()
    """Receipt IDs, secret references or licence names the step covered (never values)."""

    @model_validator(mode="after")
    def _screen(self) -> CloseoutEntry:
        screen_text(detail=self.detail)
        return self


class CloseoutRecord(DomainModel):
    """The closeout checklist of one POC: what was done, by whom, and when."""

    reservation_id: ReservationId
    charter_id: str
    tenant: Name
    correlation_id: CorrelationId
    started_at: UtcDatetime
    entries: tuple[CloseoutEntry, ...] = ()
    completed_at: UtcDatetime | None = None

    @property
    def done_steps(self) -> tuple[CloseoutStep, ...]:
        return tuple(e.step for e in self.entries)

    @property
    def complete(self) -> bool:
        return set(self.done_steps) >= set(CloseoutStep)

    def entry(self, step: CloseoutStep) -> CloseoutEntry | None:
        for item in self.entries:
            if item.step is step:
                return item
        return None


__all__ = [
    "K_CLOSEOUT",
    "REQUIRED_BASELINE_CHECKS",
    "BaselineCheck",
    "BaselineReading",
    "BaselineRecord",
    "CharterRecord",
    "CloseoutEntry",
    "CloseoutRecord",
    "CloseoutStep",
    "EnforcementRecord",
    "PocSession",
    "ReservationBinding",
    "SessionRun",
    "VendorGrant",
    "VendorGrantStatus",
]
