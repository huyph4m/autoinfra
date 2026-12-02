"""Request and response models of the ``/poc`` routes (task T29).

Requests are strict (``extra="forbid"``): a body that tries to carry a run record, receipt,
scorecard, reservation, plan or range is a 422 ``request_invalid``. None of those has a field
here, because the routes take them from the stores. What a body may carry is what a person
asserts or chooses: a charter's content, a baseline reading, a reason, a role, a target name.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from cyberrange.api.schemas import StrictRequest, View
from cyberrange.poc import BaselineCheck
from cyberrange.testcases import EnforcementMode

# ------------------------------------------------------------------------------ charters


class CharterCreateRequest(StrictRequest):
    charter: dict[str, Any] = Field(
        description=(
            "The charter content (the PocCharter schema) without ``id``, ``tenant`` or "
            "``topology``: the server owns those. Control class, scope, permitted test cases, "
            "scorecard, data handling, window, limits, safety mode and stop authority are "
            "stated here and approved as a whole."
        )
    )
    topology_revision_id: str | None = Field(
        default=None,
        description="Pin the charter to this approved revision (read from the revision store).",
    )


class CharterApproveRequest(StrictRequest):
    role: str = Field(description="The approver role to approve as (security or network).")


class CharterRejectRequest(CharterApproveRequest):
    reason: str = ""


class ReasonRequest(StrictRequest):
    reason: str = ""


class CharterView(View):
    id: str
    tenant: str
    title: str
    control_class: str
    safety_mode: str
    charter_hash: str
    created_by: str
    created_at: datetime
    approval_request_id: str | None
    approved: bool
    reasons: list[str]
    required_approver_roles: list[str]
    charter: dict[str, Any]


class CharterList(View):
    items: list[CharterView]
    count: int


# ------------------------------------------------------------------------------- sessions


class PocProvisionRequest(StrictRequest):
    charter_id: str


class BaselineReadingIn(StrictRequest):
    check: BaselineCheck
    passed: bool
    detail: str = ""


class BaselineRequest(StrictRequest):
    readings: list[BaselineReadingIn]


class BypassTestIn(StrictRequest):
    path: str
    induced_failure: str
    traffic_forwarded_when_failed: bool


class BusinessBaselineIn(StrictRequest):
    flows_validated: list[str]
    healthy: bool


class ObservationsRequest(StrictRequest):
    bypass_test: BypassTestIn | None = None
    business_baseline: BusinessBaselineIn | None = None


class EnforcementApproveRequest(StrictRequest):
    role: str
    subject_hash: str = Field(description="The hash the approver saw in the enforcement request.")


class PocSessionView(View):
    reservation_id: str
    charter_id: str
    range_id: str | None
    baseline_healthy: bool
    enforcement_enabled: bool
    observe_run_ids: list[str]
    session: dict[str, Any]


class GateView(View):
    reservation_id: str
    stage: str
    passed: bool
    failed: list[str]
    findings: list[dict[str, Any]]


class EnforcementRequestView(View):
    reservation_id: str
    approval_request_id: str
    subject_hash: str
    required_roles: list[str]


# ----------------------------------------------------------------------------------- runs


class PocRunCreateRequest(StrictRequest):
    stimulus_plan_id: str
    seed: int = Field(default=0, ge=0)
    starts_at: datetime | None = None


# ------------------------------------------------------------------------------ vendor


class VendorAccessRequestBody(StrictRequest):
    targets: list[str] = Field(min_length=1, description="DUT node names.")
    duration_seconds: int = Field(gt=0)


class VendorApproveRequest(StrictRequest):
    role: str


class VendorCheckRequest(StrictRequest):
    target: str


class VendorGrantView(View):
    id: str
    reservation_id: str
    charter_id: str
    principal: str
    targets: list[str]
    status: str
    requested_seconds: int
    expires_at: datetime | None
    approval_request_id: str | None
    grant: dict[str, Any]


class VendorGrantList(View):
    items: list[VendorGrantView]
    count: int


# ----------------------------------------------------------------------------- closeout


class RestoreRequest(StrictRequest):
    restored_policy_hashes: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Per DUT node, the policy hash found after the restore (compared with the "
            "charter's baseline hash). Restore receipts themselves come from the receipt store."
        ),
    )


class SecretRemovalRequest(StrictRequest):
    removed: list[str] = Field(description="Secret references (secret://...) that were removed.")


class LicenceRemovalRequest(StrictRequest):
    removed: list[str]


class CloseoutView(View):
    reservation_id: str
    charter_id: str
    done_steps: list[str]
    open_steps: list[str]
    complete: bool
    closeout: dict[str, Any]


# --------------------------------------------------------------------------------- bake-off


class BakeOffCandidateIn(StrictRequest):
    id: str
    vendor: str
    product: str
    version: str
    reservation_id: str = Field(description="The candidate's own POC reservation (never shared).")
    starts_at: datetime | None = Field(
        default=None,
        description="This candidate's run start (default: the request's, else now). Candidates "
        "run one after another on a shared clock, so each has its own window.",
    )


class BakeOffCreateRequest(StrictRequest):
    charter_id: str
    candidates: list[BakeOffCandidateIn] = Field(min_length=2)
    test_case_id: str
    seed: int = Field(default=0, ge=0)
    starts_at: datetime | None = None
    variant_id: str | None = None
    enforcement_mode: EnforcementMode = EnforcementMode.OBSERVATION


class BakeOffView(View):
    id: str
    charter_id: str
    tenant: str
    test_case_id: str
    candidates: list[dict[str, Any]]
    runs: dict[str, str] = Field(description="Candidate ID to its (draft) run ID.")
    spec: dict[str, Any]


class BakeOffReportView(View):
    bakeoff_id: str
    report: dict[str, Any]
