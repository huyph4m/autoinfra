"""POC routes: charters, sessions, gates, runs, bake-offs, vendor access, closeout (task T29).

Plan §7, §10.4, §10.5. Every route here drives the T15 services only; it never reaches the
run controller or the range lifecycle on its own, and the controller and lifecycle in turn
refuse a charter-bound reservation outside these services (``poc_session_required``).

What a body may carry is what a person asserts or chooses: charter content, baseline readings,
a reason, a role, a target name. **Run records, receipts, scorecards, reservations, plans and
ranges are read from the stores, never from a request body** (a body that tries is a 422): the
range of a session is the one recorded when it was provisioned, restore receipts are the
compute adapter's receipts for the reservation, bake-off comparisons use the closed runs of
the candidates' own sessions and the scorecards of their verified evidence packages.

Order of every route, as in T16: authenticate, tenant-scoped lookup (a foreign resource is the
same 404 as a missing one), authorize through the T03 policy engine, act. Attestations
(baseline, observations, enforcement) are authorized by the T03 action ``poc.session_attest``
inside the session service; the authenticated charter evaluator is mapped to the
``EVALUATOR`` role here. A live-fire run's requester is its stop authority and must be named
in the charter (``stop_authority_mismatch``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Query, Request
from pydantic import Field

from cyberrange.api import lookups
from cyberrange.api import poc_schemas as p
from cyberrange.api import schemas as m
from cyberrange.api.context import (
    Gate,
    GateDep,
    IdempotencyKeyDep,
    domain_key,
    not_found,
    run_idempotent,
)
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.api.routes.evidence import load_package
from cyberrange.api.routes.ranges import (
    job_location,
    job_view,
)
from cyberrange.api.routes.reservations import require_provisionable
from cyberrange.api.routes.runs import render_run, snapshot_receipts
from cyberrange.api.views import provision_result, teardown_result
from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    IdPrefix,
    NotFoundError,
    Principal,
    RangeState,
    RevisionRef,
    Role,
    RunState,
    SecretRef,
    derive_key,
)
from cyberrange.evidence import Scorecard
from cyberrange.evidence.package import ARTIFACT_DIR, SCORECARD_NAME
from cyberrange.inventory import ReservationRecord, ReservationState
from cyberrange.poc import (
    BakeOffCandidate,
    BusinessBaselineResult,
    BypassTestResult,
    CandidateRun,
    CharterRecord,
    CloseoutIncompleteError,
    CloseoutStep,
    GateResult,
    GateStage,
    OutsideCharterError,
    PocCharter,
    PocSession,
    RestoreReceipt,
    VendorGrant,
    VendorTargetRef,
)
from cyberrange.poc.records import BaselineReading
from cyberrange.poc.session import K_SESSION
from cyberrange.poc.vendor import VendorMember
from cyberrange.policy import Action
from cyberrange.runs import RunNotApprovedError, RunRequest
from cyberrange.scenarios import Right
from cyberrange.topology import RevisionStatus, TopologyRevision

router = APIRouter(prefix="/poc", tags=["poc"])

_SERVER_OWNED_CHARTER_FIELDS = frozenset({"id", "tenant", "topology"})
_RESTORE_OPERATIONS = frozenset({"compute.workload.revert"})
_STAGES = {
    "design": GateStage.DESIGN,
    "negative_stimulus": GateStage.NEGATIVE_STIMULUS,
    "enforcement": GateStage.ENFORCEMENT,
}


# ------------------------------------------------------------------------------- helpers


def _role(raw: str) -> Role:
    try:
        return Role(raw)
    except ValueError:
        raise DomainValidationError("unknown role", code="unknown_role") from None


def charter_actor(principal: Principal, record: CharterRecord) -> Principal:
    """The principal as the POC services must see it: the authenticated charter evaluator
    holds the ``EVALUATOR`` role for that charter's attestations (T15 review). A vendor
    operator is never mapped, even if named."""
    if (
        principal.id == record.charter.evaluator
        and principal.tenant == record.tenant
        and not principal.has_role(Role.VENDOR_OPERATOR)
        and not principal.has_role(Role.EVALUATOR)
    ):
        return principal.evolve(roles=(*principal.roles, Role.EVALUATOR))
    return principal


def _named(principal: Principal, record: CharterRecord) -> bool:
    charter = record.charter
    names = {charter.evaluator, charter.sponsor, *charter.stop_authority.names}
    if charter.active_operator is not None:
        names.add(charter.active_operator)
    return principal.id in names


def _charter_view(g: Gate, record: CharterRecord) -> p.CharterView:
    reasons: list[str] = []
    roles: list[str] = []
    approved = False
    if record.approval_request_id is None:
        reasons.append("the charter has not been submitted for approval")
    else:
        decision = g.s.charters.decision(record.charter.id)
        approved = decision.allowed
        reasons = list(decision.reasons)
        roles = [r.value for r in decision.required_approver_roles]
    charter = record.charter
    return p.CharterView(
        id=charter.id,
        tenant=record.tenant,
        title=charter.title,
        control_class=charter.control_class.value,
        safety_mode=charter.safety_mode.value,
        charter_hash=record.charter_hash,
        created_by=record.created_by,
        created_at=record.created_at,
        approval_request_id=record.approval_request_id,
        approved=approved,
        reasons=reasons,
        required_approver_roles=roles,
        charter=charter.to_data(),
    )


def _can_view_charter(g: Gate, record: CharterRecord | None) -> bool:
    if record is not None and _named(g.principal, record):
        return True
    return g.allowed(Action.POC_CHARTER_VIEW, resource_type="poc_charter")


def _require_charter_view(g: Gate, record: CharterRecord) -> None:
    if not _can_view_charter(g, record):
        g.require(
            Action.POC_CHARTER_VIEW, resource_type="poc_charter", resource_id=record.charter.id
        )


def _session_view(session: PocSession) -> p.PocSessionView:
    return p.PocSessionView(
        reservation_id=session.reservation_id,
        charter_id=session.charter_id,
        range_id=session.range_id,
        baseline_healthy=session.baseline_healthy,
        enforcement_enabled=session.enforcement_enabled,
        observe_run_ids=list(session.observe_run_ids()),
        session=session.to_data(),
    )


def _session_now(g: Gate, ctx: lookups.SessionContext) -> PocSession:
    return g.s.poc_sessions.get(ctx.reservation.id, tenant=g.principal.tenant)


def _revision_of(g: Gate, session: PocSession) -> TopologyRevision:
    try:
        return g.s.revisions.get(session.topology.id)
    except NotFoundError:
        raise not_found("revision", session.topology.id) from None


def _view_session(g: Gate, raw: str) -> lookups.SessionContext:
    """Look the session up and authorize reading it (``run.view`` on its reservation)."""
    ctx = lookups.poc_session(g, raw)
    g.require(
        Action.RUN_VIEW,
        resource_type="poc_session",
        resource_id=ctx.reservation.id,
        reservation=ctx.reservation,
    )
    return ctx


def _gate_view(reservation_id: str, result: GateResult) -> p.GateView:
    return p.GateView(
        reservation_id=reservation_id,
        stage=result.stage.name.lower(),
        passed=result.passed,
        failed=list(result.failed_codes),
        findings=[f.to_data() for f in result.findings],
    )


def _grant_view(grant: VendorGrant) -> p.VendorGrantView:
    return p.VendorGrantView(
        id=grant.id,
        reservation_id=grant.reservation_id,
        charter_id=grant.charter_id,
        principal=grant.principal,
        targets=list(grant.targets),
        status=grant.status.value,
        requested_seconds=grant.requested_seconds,
        expires_at=grant.expires_at,
        approval_request_id=grant.approval_request_id,
        grant=grant.to_data(),
    )


def _revision_ref(revision: TopologyRevision) -> RevisionRef:
    if revision.status is not RevisionStatus.APPROVED or revision.number is None:
        raise ConflictError(
            "only an approved topology revision can be pinned by a charter",
            code="revision_not_approved",
        )
    return RevisionRef(id=revision.id, number=revision.number, content_hash=revision.content_hash)


def _submit_job(
    g: Gate,
    *,
    kind: str,
    subject_type: str,
    subject_id: str,
    reservation_id: str,
    work: Callable[[], dict[str, Any]],
) -> m.JobView:
    return job_view(
        g.s.jobs.submit(
            g.principal,
            kind=kind,
            subject_type=subject_type,
            subject_id=subject_id,
            reservation_id=reservation_id,
            view_action=Action.RUN_VIEW.value,
            work=work,
        )
    )


# ------------------------------------------------------------------------------ charters


@router.post(
    "/charters",
    status_code=201,
    response_model=p.CharterView,
    summary="Create a POC charter (immutable; state it, submit it, have it approved as a whole)",
)
def create_charter(
    body: p.CharterCreateRequest, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    g.require(Action.POC_CHARTER_CREATE, resource_type="poc_charter")
    owned = sorted(_SERVER_OWNED_CHARTER_FIELDS & set(body.charter))
    if owned:
        raise DomainValidationError(
            "the server sets id, tenant and the topology pin; do not send them",
            code="charter_field_server_owned",
            details={"fields": owned},
        )
    ref = None
    if body.topology_revision_id is not None:
        revision = lookups.scenario_revision(g, body.topology_revision_id, Right.USE)
        ref = _revision_ref(revision).to_data()

    def work() -> p.CharterView:
        charter_id = g.s.charters.new_charter_id()
        charter = PocCharter.parse(
            {
                **body.charter,
                "id": charter_id,
                "tenant": g.principal.tenant,
                "topology": ref,
            }
        )
        idem = domain_key(g.principal, "POST /poc/charters", key) or derive_key(
            "api-charter", charter_id
        )
        record = g.s.charters.create(charter, principal=g.principal, idempotency_key=idem)
        return _charter_view(g, record)

    return run_idempotent(
        g.s,
        g.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/poc/charters/{b['id']}",
    )


_CHARTERS = ListSpec[p.CharterView](
    sorts=attr_sorts("created_at", "title", "control_class", "safety_mode"),
    default_sort="created_at",
    search=lambda v: (v.id, v.title, v.created_by),
)
_MEMBERS = ListSpec[Any](
    sorts=attr_sorts("recorded_at", "principal"),
    default_sort="recorded_at",
    search=lambda v: (v.id, v.principal),
)
_VENDOR_GRANTS = ListSpec[Any](
    sorts=attr_sorts("expires_at", "status", "principal"),
    default_sort="principal",
    search=lambda v: (v.id, v.principal),
)


@router.get("/charters", response_model=p.CharterList)
def list_charters(
    g: GateDep, query: ListQueryDep, control_class: str | None = None
) -> p.CharterList:
    items = [
        _charter_view(g, record)
        for record in g.s.charters.charters(g.principal.tenant)
        if _can_view_charter(g, record)
    ]
    if control_class is not None:
        items = [i for i in items if i.control_class == control_class]
    page = paginate(items, query, _CHARTERS)
    return p.CharterList(items=list(page.items), **page.meta())


@router.get("/charters/{charter_id}", response_model=p.CharterView)
def get_charter(charter_id: str, g: GateDep) -> p.CharterView:
    record = lookups.charter(g, charter_id)
    _require_charter_view(g, record)
    return _charter_view(g, record)


@router.post(
    "/charters/{charter_id}/submit",
    response_model=p.CharterView,
    summary="Raise the approval request for the charter's exact content",
)
def submit_charter(charter_id: str, g: GateDep):
    lookups.charter(g, charter_id)
    g.require(Action.POC_CHARTER_CREATE, resource_type="poc_charter", resource_id=charter_id)
    return _charter_view(g, g.s.charters.submit(charter_id, principal=g.principal))


@router.post(
    "/charters/{charter_id}/approve",
    response_model=p.CharterView,
    summary="Approve the charter's current hash as a security or network approver",
)
def approve_charter(charter_id: str, body: p.CharterApproveRequest, g: GateDep):
    record = lookups.charter(g, charter_id)
    g.require(Action.POC_CHARTER_APPROVE, resource_type="poc_charter", resource_id=charter_id)
    g.s.charters.approve(charter_id, approver=g.principal, role=_role(body.role))
    return _charter_view(g, g.s.charters.stored(record.charter.id))


@router.post("/charters/{charter_id}/reject", response_model=p.CharterView)
def reject_charter(charter_id: str, body: p.CharterRejectRequest, g: GateDep):
    lookups.charter(g, charter_id)
    g.require(Action.POC_CHARTER_APPROVE, resource_type="poc_charter", resource_id=charter_id)
    g.s.charters.reject(charter_id, approver=g.principal, role=_role(body.role), reason=body.reason)
    return _charter_view(g, g.s.charters.stored(charter_id))


@router.post(
    "/charters/{charter_id}/revoke",
    response_model=p.CharterView,
    summary="Withdraw the charter's approval; everything bound to it stops being approved",
)
def revoke_charter(charter_id: str, body: p.ReasonRequest, g: GateDep):
    lookups.charter(g, charter_id)
    g.require(Action.POC_CHARTER_APPROVE, resource_type="poc_charter", resource_id=charter_id)
    g.s.charters.revoke(charter_id, actor=g.principal, reason=body.reason)
    return _charter_view(g, g.s.charters.stored(charter_id))


# ------------------------------------------------------------------------------ sessions


@router.post(
    "/reservations/{reservation_id}/provision",
    status_code=202,
    response_model=m.JobView,
    summary="Provision the reservation's range under an approved charter (opens the session)",
)
def provision(
    reservation_id: str,
    body: p.PocProvisionRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    record = lookups.reservation(g, reservation_id)
    charter = lookups.charter(g, body.charter_id)
    g.require(
        Action.RANGE_PROVISION,
        resource_type="range",
        resource_id=record.id,
        reservation=record,
    )
    require_provisionable(record)
    plan = g.s.api_store.get_execution_plan(record.id)
    if plan is None:
        raise NotFoundError("the reservation has no compiled plan", code="plan_not_found")
    try:
        revision = g.s.revisions.get(plan.source_revision.id)
    except NotFoundError:
        raise not_found("revision", plan.source_revision.id) from None
    # The charter, safety rule, topology pin and design-stage gate are checked now, so a
    # refusal is an immediate answer and not a failed job. Opening the session is idempotent.
    g.s.poc_sessions.authorize_provisioning(
        charter.charter.id,
        reservation_id=record.id,
        revision=revision,
        actor=g.principal,
        correlation_id=plan.correlation_id,
    )
    principal = g.principal

    def work() -> dict[str, Any]:
        require_provisionable(g.s.reservations.get(record.id))
        return provision_result(
            g.s.poc_provisioner.provision(
                plan, revision=revision, charter_id=charter.charter.id, actor=principal
            )
        )

    def submit() -> m.JobView:
        return _submit_job(
            g,
            kind="poc.provision",
            subject_type="reservation",
            subject_id=record.id,
            reservation_id=record.id,
            work=work,
        )

    return run_idempotent(g.s, g.principal, request, key, body, 202, submit, location=job_location)


@router.get(
    "/reservations/{reservation_id}/session",
    response_model=p.PocSessionView,
    summary="The POC session of a reservation: baseline, observations, enforcement, runs",
)
def get_session(reservation_id: str, g: GateDep) -> p.PocSessionView:
    ctx = _view_session(g, reservation_id)
    return _session_view(_session_now(g, ctx))


@router.get(
    "/reservations/{reservation_id}/gate",
    response_model=p.GateView,
    summary="Evaluate the session's gate at a stage (baseline plus the control class's checks)",
)
def get_gate(
    reservation_id: str,
    g: GateDep,
    stage: str = Query(
        default="negative_stimulus", description="design, negative_stimulus or enforcement"
    ),
) -> p.GateView:
    ctx = _view_session(g, reservation_id)
    if stage not in _STAGES:
        raise DomainValidationError("unknown gate stage", code="unknown_gate_stage")
    revision = _revision_of(g, ctx.session)
    tenant = g.principal.tenant
    if _STAGES[stage] is GateStage.ENFORCEMENT:
        result = g.s.poc_sessions.enforcement_gate(ctx.reservation.id, revision, tenant=tenant)
    else:
        result = g.s.poc_sessions.gate(ctx.reservation.id, revision, _STAGES[stage], tenant=tenant)
    return _gate_view(ctx.reservation.id, result)


@router.post(
    "/reservations/{reservation_id}/baseline",
    response_model=p.PocSessionView,
    summary="Record the baseline readings (an attestation: poc.session_attest)",
)
def record_baseline(reservation_id: str, body: p.BaselineRequest, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    readings = [BaselineReading.parse(r.model_dump(mode="json")) for r in body.readings]
    session = g.s.poc_sessions.record_baseline(
        ctx.reservation.id, readings, actor=charter_actor(g.principal, ctx.charter)
    )
    return _session_view(session)


@router.post(
    "/reservations/{reservation_id}/baseline/revoke",
    response_model=p.PocSessionView,
    summary="The range is no longer known healthy: clear the baseline and disable enforcement",
)
def revoke_baseline(reservation_id: str, body: p.ReasonRequest, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    session = g.s.poc_sessions.revoke_baseline(
        ctx.reservation.id, actor=charter_actor(g.principal, ctx.charter), reason=body.reason
    )
    return _session_view(session)


@router.post(
    "/reservations/{reservation_id}/observations",
    response_model=p.PocSessionView,
    summary="Record the bypass-test and business-baseline observations (an attestation)",
)
def record_observations(reservation_id: str, body: p.ObservationsRequest, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    now = g.s.clock.now()
    bypass = (
        BypassTestResult.parse({**body.bypass_test.model_dump(mode="json"), "observed_at": now})
        if body.bypass_test is not None
        else None
    )
    business = (
        BusinessBaselineResult.parse(
            {**body.business_baseline.model_dump(mode="json"), "observed_at": now}
        )
        if body.business_baseline is not None
        else None
    )
    session = g.s.poc_sessions.record_observations(
        ctx.reservation.id,
        actor=charter_actor(g.principal, ctx.charter),
        bypass_test=bypass,
        business_baseline=business,
    )
    return _session_view(session)


@router.post(
    "/reservations/{reservation_id}/enforcement/request",
    response_model=p.EnforcementRequestView,
    summary="Raise the approval request for enabling enforcement (the gate must pass first)",
)
def request_enforcement(reservation_id: str, g: GateDep) -> p.EnforcementRequestView:
    ctx = lookups.poc_session(g, reservation_id)
    revision = _revision_of(g, ctx.session)
    request = g.s.poc_sessions.request_enforcement(
        ctx.reservation.id, revision, requester=charter_actor(g.principal, ctx.charter)
    )
    return p.EnforcementRequestView(
        reservation_id=ctx.reservation.id,
        approval_request_id=request.id,
        subject_hash=request.subject_hash,
        required_roles=[r.value for r in request.required_roles],
    )


@router.post(
    "/reservations/{reservation_id}/enforcement/approve",
    response_model=p.EnforcementRequestView,
    summary="Approve enabling enforcement, bound to the hash the approver names",
)
def approve_enforcement(reservation_id: str, body: p.EnforcementApproveRequest, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    g.require(Action.RUN_APPROVE, resource_type="poc_session", resource_id=ctx.reservation.id)
    request_id = ctx.session.enforcement_request_id
    if request_id is None:
        raise ConflictError(
            "enforcement has not been requested for approval", code="enforcement_not_requested"
        )
    g.s.approvals.approve(
        request_id, approver=g.principal, role=_role(body.role), subject_hash=body.subject_hash
    )
    return p.EnforcementRequestView(
        reservation_id=ctx.reservation.id,
        approval_request_id=request_id,
        subject_hash=body.subject_hash,
        required_roles=[],
    )


@router.post(
    "/reservations/{reservation_id}/enforcement/enable",
    response_model=p.PocSessionView,
    summary="Enable enforcement: the gate passes and the approval covers the current state",
)
def enable_enforcement(reservation_id: str, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    revision = _revision_of(g, ctx.session)
    session = g.s.poc_sessions.enable_enforcement(
        ctx.reservation.id, revision, actor=charter_actor(g.principal, ctx.charter)
    )
    return _session_view(session)


@router.post(
    "/reservations/{reservation_id}/enforcement/disable",
    response_model=p.PocSessionView,
    summary="Disable enforcement (always possible for an attester)",
)
def disable_enforcement(reservation_id: str, body: p.ReasonRequest, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    session = g.s.poc_sessions.disable_enforcement(
        ctx.reservation.id, actor=charter_actor(g.principal, ctx.charter), reason=body.reason
    )
    return _session_view(session)


# --------------------------------------------------------------------------------- runs


@router.post(
    "/reservations/{reservation_id}/runs",
    status_code=201,
    response_model=m.RunView,
    summary="Request a run on the session's range (charter, baseline and gates are checked)",
)
def create_run(
    reservation_id: str,
    body: p.PocRunCreateRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    ctx = lookups.poc_session(g, reservation_id)
    res = ctx.reservation
    stored = g.s.api_store.get_stimulus_plan(body.stimulus_plan_id)
    if stored is None or stored[0].tenant != g.principal.tenant:
        raise not_found("stimulus_plan", body.stimulus_plan_id)
    plan, plan_reservation = stored
    g.require(
        Action.RUN_CREATE,
        resource_type="run",
        resource_id=ctx.session.range_id or res.id,
        reservation=res,
    )
    if plan_reservation != res.id:
        raise ConflictError(
            "the plan was resolved for another reservation", code="plan_reservation_mismatch"
        )
    if res.state is not ReservationState.HELD:
        raise ConflictError("the reservation is closed", code="reservation_closed")
    range_id = ctx.session.range_id  # the one recorded at provisioning, never from the body
    if range_id is None:
        raise ConflictError(
            "the session has no provisioned range yet", code="poc_range_not_attached"
        )
    state = g.s.lifecycle.range_state(range_id)
    if state is not RangeState.ACTIVE:
        raise ConflictError(
            f"range {range_id} is {state.value}, not active",
            code="range_not_active",
            details={"state": state.value},
        )
    revision = g.s.revisions.get(plan.topology_revision.id)
    starts_at = body.starts_at or g.s.clock.now()
    if body.starts_at is not None and starts_at < g.s.clock.now():
        raise DomainValidationError("starts_at is in the past", code="starts_at_in_past")
    site = g.s.lifecycle.get_range(range_id).site

    def work() -> m.RunView:
        run_key = domain_key(g.principal, f"POST /poc/{res.id}/runs", key) or derive_key(
            "api-poc-run", g.s.ids.new_id(IdPrefix.CORRELATION)
        )
        run_request = RunRequest(
            idempotency_key=run_key,
            requested_by=g.principal,
            plan=plan,
            topology_revision=revision,
            reservation_id=res.id,
            site=site,
            seed=body.seed,
            starts_at=starts_at,
            range_id=range_id,
            snapshot_receipts=snapshot_receipts(g, plan, revision, res.id),
        )
        return render_run(g, g.s.poc_sessions.request_run(run_request))

    return run_idempotent(
        g.s,
        g.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/runs/{b['id']}",
    )


@router.post(
    "/runs/{run_id}/start",
    status_code=202,
    response_model=m.JobView,
    summary="Start an approved POC run (charter and gates re-checked; returns a job)",
)
def start_run(run_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    ctx = lookups.run(g, run_id)
    g.require(
        Action.RUN_START,
        reservation=ctx.reservation,
        resource_type="run",
        resource_id=ctx.record.id,
    )
    session = g.s.poc_store.fetch(K_SESSION, ctx.record.reservation_id, PocSession)
    if session is None or all(r.run_id != ctx.record.id for r in session.runs):
        raise OutsideCharterError(
            f"run {ctx.record.id} was not requested through a POC session",
            code="run_not_in_session",
            details={"run_id": ctx.record.id},
        )
    if ctx.record.state is RunState.DRAFT:
        decision = g.s.controller.approval_decision(ctx.record.id)
        missing = [] if decision is None else [r.value for r in decision.required_approver_roles]
        raise RunNotApprovedError(
            "the run has not been approved: required approvals bound to the manifest hash "
            "are missing",
            details={"run_id": ctx.record.id, "missing_roles": missing},
        )
    principal = g.principal

    def work() -> dict[str, Any]:
        record = g.s.poc_sessions.start_run(ctx.record.id, actor=principal)
        return {
            "run_id": record.id,
            "state": record.state.value,
            "end_condition": record.end_condition.value if record.end_condition else None,
            "validity": record.result.validity.value if record.result else None,
        }

    def submit() -> m.JobView:
        return _submit_job(
            g,
            kind="poc.run.start",
            subject_type="run",
            subject_id=ctx.record.id,
            reservation_id=ctx.reservation.id,
            work=work,
        )

    return run_idempotent(g.s, g.principal, request, key, None, 202, submit, location=job_location)


# ------------------------------------------------------------------------------- vendor


@router.post(
    "/reservations/{reservation_id}/vendor-access",
    status_code=201,
    response_model=p.VendorGrantView,
    summary="Request just-in-time vendor management access to the DUT (needs approval)",
)
def request_vendor_access(reservation_id: str, body: p.VendorAccessRequestBody, g: GateDep):
    ctx = lookups.poc_session(g, reservation_id)
    res = _with_vendor_members(g, ctx.reservation)
    decision = g.decide(
        Action.VENDOR_MANAGEMENT_ACCESS,
        reservation=res,
        resource_type="vendor_access",
        resource_id=res.id,
        site=res.reservation.site,
    )
    if decision.denied:  # approval_required is the expected effect; anything else is refused
        g.require(
            Action.VENDOR_MANAGEMENT_ACCESS,
            reservation=res,
            resource_type="vendor_access",
            resource_id=res.id,
            site=res.reservation.site,
        )
    grant = g.s.poc_vendor.request_access(
        principal=g.principal,
        reservation=res.reservation,
        revision=_revision_of(g, ctx.session),
        targets=[VendorTargetRef(tenant=g.principal.tenant, node=n) for n in body.targets],
        duration_seconds=body.duration_seconds,
    )
    return _grant_view(grant)


class VendorMemberRequest(m.StrictRequest):
    principal: str = Field(
        min_length=1, max_length=128, description="A party the approved charter names."
    )
    targets: list[str] = Field(
        min_length=1, description="DUT nodes the charter approves (never wider)."
    )


class VendorMemberView(m.View):
    id: str
    reservation_id: str
    principal: str
    targets: list[str]
    recorded_by: str
    recorded_at: datetime
    revoked_at: datetime | None


class VendorMemberList(m.ListView):
    items: list[VendorMemberView]


def _with_vendor_members(g: Gate, record: ReservationRecord) -> ReservationRecord:
    """The stored reservation with the recorded vendor members overlaid (for the vendor
    flow's policy checks only; nothing is written)."""
    return record.evolve(reservation=g.s.poc_vendor.with_members(record.reservation))


def _member_view(member: VendorMember) -> VendorMemberView:
    return VendorMemberView(
        id=member.id,
        reservation_id=member.reservation_id,
        principal=member.principal,
        targets=list(member.targets),
        recorded_by=member.recorded_by,
        recorded_at=member.recorded_at,
        revoked_at=member.revoked_at,
    )


@router.post(
    "/reservations/{reservation_id}/vendor-members",
    status_code=201,
    response_model=VendorMemberView,
    summary="Record a vendor operator as a member of the POC reservation (an approver)",
    description=(
        "Names the party that may later request just-in-time management access. The caller "
        "must hold an approver role (``poc.charter_approve``) and cannot record themselves; "
        "the party must be one the approved charter names, and the targets DUT nodes it "
        "approves. Tenant-scoped and audited. It grants nothing by itself: the vendor still "
        "requests access, an approver approves it, and the vendor activates it. Closeout ends "
        "the membership with the vendor grants."
    ),
)
def record_vendor_member(
    reservation_id: str, body: VendorMemberRequest, g: GateDep
) -> VendorMemberView:
    ctx = lookups.poc_session(g, reservation_id)
    res = ctx.reservation
    g.require(Action.POC_CHARTER_APPROVE, resource_type="vendor_access", resource_id=res.id)
    if res.state is not ReservationState.HELD:
        raise ConflictError(
            f"reservation {res.id} is {res.state.value}",
            code="reservation_closed",
            details={"state": res.state.value},
        )
    member = g.s.poc_vendor.record_member(
        actor=g.principal,
        reservation=res.reservation,
        principal=body.principal,
        targets=body.targets,
    )
    return _member_view(member)


@router.get(
    "/reservations/{reservation_id}/vendor-members",
    response_model=VendorMemberList,
    summary="The vendor members recorded on the POC reservation",
)
def list_vendor_members(reservation_id: str, g: GateDep, query: ListQueryDep) -> VendorMemberList:
    ctx = _view_session(g, reservation_id)
    items = [
        _member_view(member)
        for member in g.s.poc_vendor.members_for(ctx.reservation.id, tenant=g.principal.tenant)
    ]
    page = paginate(items, query, _MEMBERS)
    return VendorMemberList(items=list(page.items), **page.meta())


@router.get(
    "/reservations/{reservation_id}/vendor-access",
    response_model=p.VendorGrantList,
    summary="The vendor access grants of the reservation",
)
def list_vendor_access(
    reservation_id: str, g: GateDep, query: ListQueryDep, status: str | None = None
) -> p.VendorGrantList:
    ctx = _view_session(g, reservation_id)
    items = [
        _grant_view(grant)
        for grant in g.s.poc_vendor.grants_for(ctx.reservation.id, tenant=g.principal.tenant)
    ]
    if status is not None:
        items = [i for i in items if i.status == status]
    page = paginate(items, query, _VENDOR_GRANTS)
    return p.VendorGrantList(items=list(page.items), **page.meta())


@router.post(
    "/vendor-grants/{grant_id}/approve",
    response_model=p.VendorGrantView,
    summary="Approve the exact vendor access request (a security approver; not the requester)",
)
def approve_vendor_grant(grant_id: str, body: p.VendorApproveRequest, g: GateDep):
    grant = lookups.vendor_grant(g, grant_id)
    g.require(Action.POC_CHARTER_APPROVE, resource_type="vendor_access", resource_id=grant.id)
    g.s.poc_vendor.approve(grant.id, approver=g.principal, role=_role(body.role))
    return _grant_view(g.s.poc_vendor.get(grant.id, tenant=g.principal.tenant))


def _require_grantee_action(g: Gate, grant: VendorGrant) -> None:
    """Using vendor access is the vendor operator's: a member of the reservation (recorded
    at compile time or by :func:`record_vendor_member`), inside its window while it is held
    (the effect is ``approval_required``, which is the expected one; the grant itself carries
    the approval)."""
    res = _with_vendor_members(g, lookups.reservation_of(g, grant.reservation_id))
    kwargs: dict[str, Any] = {
        "resource_type": "vendor_access",
        "resource_id": grant.id,
        "site": res.reservation.site,
    }
    if g.decide(Action.VENDOR_MANAGEMENT_ACCESS, reservation=res, **kwargs).denied:
        g.require(Action.VENDOR_MANAGEMENT_ACCESS, reservation=res, **kwargs)


@router.post(
    "/vendor-grants/{grant_id}/activate",
    response_model=p.VendorGrantView,
    summary="Start approved vendor access (the grantee); it expires on its own",
)
def activate_vendor_grant(grant_id: str, g: GateDep):
    grant = lookups.vendor_grant(g, grant_id)
    _require_grantee_action(g, grant)
    return _grant_view(g.s.poc_vendor.activate(grant.id, actor=g.principal))


@router.post(
    "/vendor-grants/{grant_id}/check",
    response_model=p.VendorGrantView,
    summary="Authorise one use of the access against a target now, or refuse",
)
def check_vendor_grant(grant_id: str, body: p.VendorCheckRequest, g: GateDep):
    grant = lookups.vendor_grant(g, grant_id)
    _require_grantee_action(g, grant)
    return _grant_view(g.s.poc_vendor.check(grant.id, body.target, actor=g.principal))


@router.post(
    "/vendor-grants/{grant_id}/revoke",
    response_model=p.VendorGrantView,
    summary="Revoke one vendor grant now (never blocked by anything)",
)
def revoke_vendor_grant(grant_id: str, body: p.ReasonRequest, g: GateDep):
    grant = lookups.vendor_grant(g, grant_id)
    res = lookups.reservation_of(g, grant.reservation_id)
    g.require(
        Action.ACCESS_REVOKE,
        resource_type="vendor_access",
        resource_id=grant.id,
        reservation=res,
    )
    return _grant_view(
        g.s.poc_vendor.revoke(grant.id, actor=g.principal, reason=body.reason or "revoked")
    )


# ----------------------------------------------------------------------------- closeout


def _closeout_view(g: Gate, reservation_id: str) -> p.CloseoutView:
    record = g.s.poc_closeout.get(reservation_id, tenant=g.principal.tenant)
    done = [s.value for s in record.done_steps]
    return p.CloseoutView(
        reservation_id=reservation_id,
        charter_id=record.charter_id,
        done_steps=done,
        open_steps=[s.value for s in CloseoutStep if s.value not in done],
        complete=record.complete,
        closeout=record.to_data(),
    )


def _closeout_ctx(g: Gate, raw: str, action: Action) -> lookups.SessionContext:
    ctx = lookups.poc_session(g, raw)
    g.require(
        action,
        resource_type="poc_closeout",
        resource_id=ctx.reservation.id,
        reservation=ctx.reservation,
    )
    return ctx


@router.get(
    "/reservations/{reservation_id}/closeout",
    response_model=p.CloseoutView,
    summary="The six-step closeout checklist of the POC",
)
def get_closeout(reservation_id: str, g: GateDep) -> p.CloseoutView:
    ctx = _view_session(g, reservation_id)
    return _closeout_view(g, ctx.reservation.id)


@router.post(
    "/reservations/{reservation_id}/closeout/revoke-vendor-access",
    response_model=p.CloseoutView,
    summary="Closeout step 1: revoke every vendor grant of the reservation",
)
def closeout_revoke_vendor(reservation_id: str, g: GateDep) -> p.CloseoutView:
    ctx = _closeout_ctx(g, reservation_id, Action.ACCESS_REVOKE)
    g.s.poc_closeout.revoke_vendor_access(ctx.reservation.id, actor=g.principal)
    return _closeout_view(g, ctx.reservation.id)


@router.post(
    "/reservations/{reservation_id}/closeout/evidence-retained",
    response_model=p.CloseoutView,
    summary="Closeout step 2: every run of the session is closed with a verified package",
)
def closeout_evidence(reservation_id: str, g: GateDep) -> p.CloseoutView:
    ctx = _closeout_ctx(g, reservation_id, Action.RANGE_TEARDOWN)
    session = g.s.poc_sessions.get(ctx.reservation.id, tenant=g.principal.tenant)
    runs = [g.s.controller.get(entry.run_id) for entry in session.runs]  # from the run store
    g.s.poc_closeout.record_evidence_retained(ctx.reservation.id, runs, actor=g.principal)
    return _closeout_view(g, ctx.reservation.id)


@router.post(
    "/reservations/{reservation_id}/closeout/restore",
    response_model=p.CloseoutView,
    summary="Closeout step 3: DUT and targets restored (receipts come from the receipt store)",
)
def closeout_restore(reservation_id: str, body: p.RestoreRequest, g: GateDep) -> p.CloseoutView:
    ctx = _closeout_ctx(g, reservation_id, Action.RANGE_TEARDOWN)
    charter = ctx.charter.charter
    needed = {*charter.scope.dut_nodes, *charter.scope.target_nodes}
    receipts: dict[str, list[str]] = {}
    for receipt in g.s.compute_receipts.receipts(reservation_id=ctx.reservation.id):
        if (
            receipt.operation in _RESTORE_OPERATIONS
            and receipt.status.value == "succeeded"
            and receipt.target in needed
        ):
            receipts.setdefault(receipt.target, []).append(receipt.id)
    restores = [
        RestoreReceipt(
            node=node,
            receipt_ids=tuple(sorted(ids)),
            restored_policy_hash=body.restored_policy_hashes.get(node),
        )
        for node, ids in sorted(receipts.items())
    ]
    g.s.poc_closeout.record_restore(ctx.reservation.id, restores, actor=g.principal)
    return _closeout_view(g, ctx.reservation.id)


@router.post(
    "/reservations/{reservation_id}/closeout/secrets-removed",
    response_model=p.CloseoutView,
    summary="Closeout step 4: the charter's temporary secret references were removed",
)
def closeout_secrets(reservation_id: str, body: p.SecretRemovalRequest, g: GateDep):
    ctx = _closeout_ctx(g, reservation_id, Action.RANGE_TEARDOWN)
    removed = [SecretRef.parse({"ref": ref}) for ref in body.removed]
    g.s.poc_closeout.record_secret_removal(ctx.reservation.id, removed, actor=g.principal)
    return _closeout_view(g, ctx.reservation.id)


@router.post(
    "/reservations/{reservation_id}/closeout/licences-removed",
    response_model=p.CloseoutView,
    summary="Closeout step 5: the charter's temporary licences were removed",
)
def closeout_licences(reservation_id: str, body: p.LicenceRemovalRequest, g: GateDep):
    ctx = _closeout_ctx(g, reservation_id, Action.RANGE_TEARDOWN)
    g.s.poc_closeout.record_licence_removal(ctx.reservation.id, body.removed, actor=g.principal)
    return _closeout_view(g, ctx.reservation.id)


@router.post(
    "/reservations/{reservation_id}/closeout/release",
    status_code=202,
    response_model=m.JobView,
    summary="Closeout step 6: tear the range down and release the reservation (a job)",
)
def closeout_release(reservation_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    ctx = _closeout_ctx(g, reservation_id, Action.RANGE_TEARDOWN)
    session = g.s.poc_sessions.get(ctx.reservation.id, tenant=g.principal.tenant)
    if session.range_id is None:
        raise ConflictError(
            "the session has no provisioned range to release", code="poc_range_not_attached"
        )
    # Nothing is torn down while another step is open (the service re-checks afterwards).
    record = g.s.poc_closeout.get(ctx.reservation.id, tenant=g.principal.tenant)
    open_steps = [
        s.value
        for s in CloseoutStep
        if s is not CloseoutStep.RANGE_RELEASED and record.entry(s) is None
    ]
    if open_steps:
        raise CloseoutIncompleteError(
            "the range cannot be released with open closeout steps: " + ", ".join(open_steps),
            code="closeout_steps_open",
            details={"open_items": open_steps},
        )
    range_id = session.range_id
    principal = g.principal

    def work() -> dict[str, Any]:
        result = g.s.lifecycle.teardown(range_id, actor=principal.id, reason="poc closeout")
        done = g.s.poc_closeout.record_release(ctx.reservation.id, result, actor=principal)
        return {**teardown_result(result), "closeout_complete": done.complete}

    def submit() -> m.JobView:
        return _submit_job(
            g,
            kind="poc.closeout.release",
            subject_type="range",
            subject_id=range_id,
            reservation_id=ctx.reservation.id,
            work=work,
        )

    return run_idempotent(g.s, g.principal, request, key, None, 202, submit, location=job_location)


# --------------------------------------------------------------------------------- bake-off


def _bakeoff_run_ids(g: Gate, spec: Any) -> dict[str, str]:
    """Candidate -> its run, found by the derived idempotency key among its session's runs."""
    found: dict[str, str] = {}
    for cand in spec.candidates:
        key = derive_key("bakeoff-run", spec.id, cand.id)
        session = g.s.poc_store.fetch(K_SESSION, cand.reservation_id, PocSession)
        if session is None:
            continue
        for entry in session.runs:
            record = g.s.controller.get(entry.run_id)
            if record.idempotency_key == key:
                found[cand.id] = record.id
    return found


def _bakeoff_view(g: Gate, spec: Any) -> p.BakeOffView:
    return p.BakeOffView(
        id=spec.id,
        charter_id=spec.charter_id,
        tenant=spec.tenant,
        test_case_id=spec.test_case_id,
        candidates=[c.to_data() for c in spec.candidates],
        runs=_bakeoff_run_ids(g, spec),
        spec=spec.to_data(),
    )


def _authorize_bakeoff(g: Gate, spec: Any, *actions: Action) -> None:
    for cand in spec.candidates:
        res = lookups.reservation(g, cand.reservation_id)
        for action in actions:
            g.require(
                action,
                resource_type="bakeoff",
                resource_id=spec.id,
                reservation=res,
            )


@router.post(
    "/bakeoffs",
    status_code=201,
    response_model=p.BakeOffView,
    summary="Prepare a bake-off: identical pinned inputs per candidate, one draft run each",
    description=(
        "Each candidate runs on its own reservation and range, one after another on a shared "
        "clock, so each has its own start: a candidate's ``starts_at`` wins, else the "
        "request's ``starts_at``, else now. Start times affect scheduling only; they are not "
        "part of the pinned inputs, so candidates with different starts still compare."
    ),
)
def create_bakeoff(
    body: p.BakeOffCreateRequest, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    charter = lookups.charter(g, body.charter_id)
    contexts = {cand.id: lookups.poc_session(g, cand.reservation_id) for cand in body.candidates}
    for ctx in contexts.values():
        g.require(
            Action.RUN_CREATE,
            resource_type="bakeoff",
            resource_id=ctx.reservation.id,
            reservation=ctx.reservation,
        )
    sites = set()
    for ctx in contexts.values():
        if ctx.session.range_id is None:
            raise ConflictError(
                "every candidate needs its own provisioned range", code="poc_range_not_attached"
            )
        sites.add(g.s.lifecycle.get_range(ctx.session.range_id).site)
    if len(sites) != 1:
        raise ConflictError("the candidates' ranges are on different sites", code="bakeoff_sites")
    (site,) = sites
    revisions = {cid: _revision_of(g, ctx.session) for cid, ctx in contexts.items()}
    candidates = [
        BakeOffCandidate.parse(c.model_dump(mode="json", exclude={"starts_at"}))
        for c in body.candidates
    ]
    default_start = body.starts_at or g.s.clock.now()
    starts_at = {c.id: c.starts_at or default_start for c in body.candidates}

    def work() -> p.BakeOffView:
        idem = domain_key(g.principal, "POST /poc/bakeoffs", key) or derive_key(
            "api-bakeoff", g.s.ids.new_id(IdPrefix.CORRELATION)
        )
        prepared = g.s.poc_bakeoff.prepare(
            charter_id=charter.charter.id,
            candidates=candidates,
            revisions=revisions,
            test_case_id=body.test_case_id,
            requested_by=g.principal,
            site=site,
            seed=body.seed,
            starts_at=starts_at,
            idempotency_key=idem,
            variant_id=body.variant_id,
            enforcement_mode=body.enforcement_mode,
        )
        for request_ in prepared.requests.values():
            g.s.poc_sessions.request_run(request_)
        return _bakeoff_view(g, prepared.spec)

    return run_idempotent(
        g.s,
        g.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/poc/bakeoffs/{b['id']}",
    )


@router.get("/bakeoffs/{bakeoff_id}", response_model=p.BakeOffView)
def get_bakeoff(bakeoff_id: str, g: GateDep) -> p.BakeOffView:
    spec = lookups.bakeoff(g, bakeoff_id)
    _authorize_bakeoff(g, spec, Action.RUN_VIEW)
    return _bakeoff_view(g, spec)


def _stored_scorecard(g: Gate, record: Any) -> Scorecard:
    """The scorecard of a run's *verified* evidence package (never one from a request)."""
    root, package, verification = load_package(record)
    if not verification.ok:
        raise ConflictError(
            "the evidence package failed verification; its scorecard is not used",
            code="evidence_integrity_failed",
            details={"problems": list(verification.problems)},
        )
    if package.entry(SCORECARD_NAME) is None:
        raise not_found("scorecard", record.id)
    return Scorecard.from_json((root / ARTIFACT_DIR / SCORECARD_NAME).read_bytes())


@router.post(
    "/bakeoffs/{bakeoff_id}/compare",
    response_model=p.BakeOffReportView,
    summary="Compare the candidates' scorecards (same pins, valid evidence, own ranges)",
)
def compare_bakeoff(bakeoff_id: str, g: GateDep) -> p.BakeOffReportView:
    spec = lookups.bakeoff(g, bakeoff_id)
    _authorize_bakeoff(g, spec, Action.RUN_VIEW, Action.EVIDENCE_VIEW)
    run_ids = _bakeoff_run_ids(g, spec)
    runs = []
    for cand in spec.candidates:
        run_id = run_ids.get(cand.id)
        if run_id is None:
            raise ConflictError(
                f"candidate {cand.id} has no run in this bake-off", code="bakeoff_run_missing"
            )
        record = g.s.controller.get(run_id)
        runs.append(CandidateRun(cand.id, record, _stored_scorecard(g, record)))
    report = g.s.poc_bakeoff.compare(spec.id, runs, tenant=g.principal.tenant)
    return p.BakeOffReportView(bakeoff_id=spec.id, report=report.to_data())


__all__ = ["router"]
