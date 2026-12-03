"""Request and response models of the REST API (task T16).

Requests are strict (``extra="forbid"``): an unknown field is a 422, never ignored. Domain
documents (topologies, plans, scorecards) travel as plain JSON objects whose schema is owned
by the domain packages; the models here fix only the envelope the API promises.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from cyberrange.domain import EvidenceValidity, Role, RunState, VpnProtocol, check_no_secrets
from cyberrange.testcases import EnforcementMode


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class View(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- problems


class Problem(View):
    """The body of every error response (``application/problem+json``)."""

    type: str = Field(examples=["urn:cyberrange:problem:not_found"])
    title: str
    status: int
    code: str = Field(description="Stable machine-readable code (a CyberRangeError code).")
    detail: str
    details: dict[str, Any] = Field(default_factory=dict)
    instance: str | None = None


class Health(View):
    status: Literal["ok"]
    api_version: str
    policy_version: str


class ListView(View):
    """The envelope of every list route (see :mod:`cyberrange.api.pagination`). Subclasses add
    the typed ``items``."""

    count: int = Field(description="Items on this page.")
    total: int = Field(description="Items matching the filters and visible to the caller.")
    limit: int
    offset: int
    next_offset: int | None = Field(description="Offset of the next page; null on the last.")


class ItemList(ListView):
    items: list[dict[str, Any]]


# ------------------------------------------------------------------------ topologies


class InstantiateRequest(StrictRequest):
    variables: dict[str, Any] = Field(default_factory=dict)
    name: str | None = None


class TopologyDocumentRequest(StrictRequest):
    topology: dict[str, Any] = Field(description="A topology document (domain schema).")
    comment: str = ""


class TopologyValidateRequest(StrictRequest):
    topology: dict[str, Any]


class RevisionCreateRequest(TopologyDocumentRequest):
    parent_revision_id: str | None = Field(
        default=None, description="A revision of the same topology this one derives from."
    )


class DecisionRequest(StrictRequest):
    comment: str = ""


class DiagnosticsView(View):
    ok: bool
    error_count: int
    warning_count: int
    topology_hash: str | None
    diagnostics: list[dict[str, Any]]


class InstantiateView(View):
    topology: dict[str, Any]
    validation: DiagnosticsView


class RevisionView(View):
    id: str
    topology_id: str
    tenant: str
    status: str
    number: int | None
    content_hash: str
    parent_revision_id: str | None
    submitted_by: str
    submitted_at: datetime
    updated_at: datetime
    comment: str
    decided_by: str | None
    decided_at: datetime | None
    decision_comment: str
    validation: DiagnosticsView | None
    topology: dict[str, Any] | None = Field(
        default=None, description="Present on single-revision reads, omitted from lists."
    )


class RevisionList(ListView):
    items: list[RevisionView]


class DiffView(View):
    old_revision_id: str
    new_revision_id: str
    is_empty: bool
    summary: dict[str, int]
    changes: list[dict[str, Any]]


# ----------------------------------------------------------------------- reservations


class WindowIn(StrictRequest):
    start: datetime
    end: datetime


GRANTEE_ROLES: frozenset[Role] = frozenset({Role.TRAINEE, Role.TRAINER, Role.EVALUATOR})
"""Roles a reservation may record a user-VPN grantee under (the roles the policy lets reach a
range: ``authz.range.connect``). Vendor operators get management access through the POC
vendor flow, never through a grant recorded at reservation time."""


class AccessGranteeIn(StrictRequest):
    """A requested user-VPN grantee, recorded on the reservation when it is created."""

    principal: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:@-]*$")
    role: Role
    protocol: VpnProtocol
    targets: list[str] = Field(
        min_length=1,
        max_length=64,
        description="Node IDs of the revision the grantee may reach (never a network).",
    )

    @field_validator("role")
    @classmethod
    def _grantee_role(cls, role: Role) -> Role:
        if role not in GRANTEE_ROLES:
            raise ValueError(
                "a grantee's role must be one of "
                + ", ".join(sorted(r.value for r in GRANTEE_ROLES))
            )
        return role


class ReservationCreateRequest(StrictRequest):
    revision_id: str = Field(description="An approved topology revision to reserve and compile.")
    window: WindowIn
    project: str | None = None
    access_grants: list[AccessGranteeIn] = Field(
        default_factory=list,
        max_length=64,
        description="Other users to grant VPN access to nodes of the revision. They are "
        "recorded on the reservation (and counted against its access-grant quota); only they "
        "and the owner can later request a grant. One grant per principal.",
    )


class ReservationRejectRequest(StrictRequest):
    reason: str = Field(min_length=1, max_length=500)


class ReservationExtendRequest(StrictRequest):
    new_end: datetime


class PlanSummary(View):
    plan_id: str
    plan_hash: str
    site: str
    provider: str
    source_revision: dict[str, Any]
    steps: int
    stages: dict[str, int]
    adapters: list[dict[str, Any]]
    step_details: list[dict[str, Any]] | None = Field(
        default=None, description="Every step, in execution order (plan endpoint only)."
    )


class ReservationView(View):
    id: str
    tenant: str
    owner: str
    project: str | None
    site: str | None
    topology_revision_id: str | None
    window: dict[str, Any]
    state: str
    approval_status: str
    quota: dict[str, Any]
    locks: list[dict[str, Any]]
    extensions: int
    correlation_id: str
    created_at: datetime
    closed_at: datetime | None
    close_reason: str | None
    plan: PlanSummary | None = None
    allocations: list[dict[str, Any]] | None = None


class ReservationList(ListView):
    items: list[ReservationView]


# ------------------------------------------------------------------------------ ranges


class ProvisionRequest(StrictRequest):
    reservation_id: str


class TeardownRequest(StrictRequest):
    reason: str = Field(default="closeout", min_length=1, max_length=200)


class RangeView(View):
    id: str
    tenant: str
    site: str
    reservation_id: str
    state: str
    plan_id: str
    provision_workflow_id: str | None
    teardown_workflow_id: str | None
    checkpoint: dict[str, Any] | None
    transitions: list[dict[str, Any]]
    created_at: datetime
    updated_at: datetime


class RangeList(ListView):
    items: list[RangeView]


class JobView(View):
    id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed"]
    subject_type: str
    subject_id: str
    requested_by: str
    created_at: datetime
    updated_at: datetime
    result: dict[str, Any] | None = Field(
        default=None,
        description=(
            "On success: provision {range_id, state, readiness}, teardown {state, "
            "reservation_released, already_absent, empty_evidence_exports, unverified_steps, "
            "reconciliation}, reset {range_id, state} or run {run_id, state}."
        ),
    )
    error: Problem | None = None


class ReconcileView(View):
    range_id: str
    clean: bool
    site: str
    orphans: list[dict[str, Any]]
    missing: list[dict[str, Any]]
    matched: int


# -------------------------------------------------------------------------- test cases


class ResolveRequest(StrictRequest):
    reservation_id: str = Field(description="The reservation whose topology is resolved against.")
    version: int | None = Field(default=None, ge=1)
    variant_id: str | None = None
    enforcement_mode: EnforcementMode = EnforcementMode.OBSERVATION


class ResolutionView(View):
    status: Literal["resolved", "needs_authoring", "rejected"]
    plan_id: str | None = Field(description="Use as stimulus_plan_id when creating a run.")
    plan: dict[str, Any] | None = Field(
        description="The explainable stimulus plan: bindings, rationale, rejected candidates."
    )
    unmet: list[dict[str, Any]]
    rejections: list[dict[str, Any]]


# ------------------------------------------------------------------------------- runs


class RunCreateRequest(StrictRequest):
    stimulus_plan_id: str
    range_id: str
    seed: int = Field(default=0, ge=0)
    starts_at: datetime | None = Field(
        default=None, description="Start of the run window; default: now. Not in the past."
    )


class RunApproveRequest(StrictRequest):
    role: str = Field(description="The approver role the caller acts in (must be one they hold).")
    manifest_hash: str = Field(description="The manifest hash the approver reviewed.")


class RunStopRequest(StrictRequest):
    reason: str = Field(min_length=1, max_length=500)


class RunView(View):
    id: str
    tenant: str
    state: RunState
    reservation_id: str
    range_id: str | None
    requested_by: str
    test_case: dict[str, Any]
    safety_class: str
    manifest_hash: str
    signed: bool
    approval_required_roles: list[str]
    approvals: list[dict[str, Any]]
    engines: list[dict[str, Any]]
    end_condition: str | None
    stop: dict[str, Any] | None
    failures: list[dict[str, Any]]
    result: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime


class RunList(ListView):
    items: list[RunView]


class TimelineView(View):
    run_id: str
    state: RunState
    transitions: list[dict[str, Any]]
    phases: list[dict[str, Any]]
    monitor_events: list[dict[str, Any]]
    stop: dict[str, Any] | None


# ---------------------------------------------------------------------------- evidence


class EvidenceView(View):
    run_id: str
    validity: EvidenceValidity
    end_condition: str | None
    package_id: str
    package_digest: str
    verified: bool
    problems: list[str]
    entries: list[dict[str, Any]]


class EvidenceRecoverRequest(StrictRequest):
    """Why the operator is recovering. Nothing else is accepted: the package, its ID and its
    digest all come from the run record, never from the caller."""

    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_is_recordable(cls, value: str) -> str:
        """The reason goes into the audit trail, which refuses secrets and commands. Screen
        it here, before any recovery work, with the same check; and refuse a blank one."""
        if not value.strip():
            raise ValueError("a reason is required")
        check_no_secrets({"reason": value})
        return value


class EvidenceRecoverView(View):
    run_id: str
    package_id: str
    recovered: list[str]
    already_present: list[str]
    artifact_ids: list[str]


class ScorecardView(View):
    run_id: str
    validity: EvidenceValidity
    scorecard: dict[str, Any]


# ----------------------------------------------------------------------------- access


class AccessGrantRequest(StrictRequest):
    kind: Literal["user_vpn"] = "user_vpn"
    protocol: VpnProtocol
    role: Role | None = Field(
        default=None, description="Role to act as; optional when the caller has exactly one."
    )
    targets: list[str] = Field(min_length=1)
    routes: list[str] | None = None
    ttl_seconds: int | None = Field(default=None, ge=60)
    bandwidth_mbps: int | None = Field(default=None, ge=1)


class AccessGrantView(View):
    id: str
    reservation_id: str
    identity: str
    role: str
    kind: str
    protocol: str
    targets: list[str]
    routes: list[dict[str, Any]]
    client_address: str
    status: str
    issued_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    bandwidth_limit_mbps: int


class AccessGrantList(ListView):
    items: list[AccessGrantView]


class EmergencyDisconnectRequest(StrictRequest):
    reason: str = Field(min_length=1, max_length=500)
    quarantine: bool = Field(
        default=True,
        description=(
            "Also quarantine the reservation's access: no new grant or session until a "
            "change-controlled lift. Set false only to cut the current grants."
        ),
    )


class QuarantineView(View):
    reservation_id: str
    quarantined_at: datetime
    actor: str
    reason: str


class QuarantineState(View):
    reservation_id: str
    quarantined: bool
    quarantine: QuarantineView | None


class EmergencyDisconnectView(View):
    reservation_id: str
    revoked_grants: list[str]
    ended_sessions: list[str]
    quarantined: bool
    quarantine: QuarantineView | None
    active_grants: int = Field(description="Grants still active after the call: always 0.")


class RenderedConfigView(View):
    grant_id: str
    protocol: str
    filename: str
    client_config: str = Field(description="Client configuration text; secrets are references.")
    routes: list[str]
    content_hash: str


# ------------------------------------------------------------------------------- audit


class AuditRecordView(View):
    sequence: int
    record_hash: str
    previous_hash: str
    event: dict[str, Any]


class AuditPage(ListView):
    items: list[AuditRecordView]
    next_after_sequence: int | None


class PolicyView(View):
    version: str
    content_hash: str
    description: str
