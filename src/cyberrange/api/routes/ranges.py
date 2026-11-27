"""Range routes (plan §4.3 steps 5-6, §10.1) and the job resource of long operations.

Provision, reset and teardown answer ``202`` with a job (see :mod:`cyberrange.api.jobs`);
reconcile is read-only and answers inline. Teardown results are surfaced exactly as the
lifecycle reports them (``reservation_released``, ``already_absent``,
``empty_evidence_exports``, ``unverified_steps``, the reconciliation and any operator actions).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, IdempotencyKeyDep, run_idempotent
from cyberrange.api.routes.reservations import require_provisionable
from cyberrange.api.store import JobRecord
from cyberrange.api.views import (
    provision_result,
    range_view,
    reconcile_data,
    teardown_result,
)
from cyberrange.domain import (
    ConflictError,
    CyberRangeError,
    NotFoundError,
    RangeState,
    RunState,
)
from cyberrange.inventory import ReservationRecord
from cyberrange.policy import (
    Action,
    PolicyDecision,
    ResourceContext,
    decision_audit_event,
)

router = APIRouter(tags=["ranges"])


def decide_for_record(
    g: Gate,
    action: Action,
    record: ReservationRecord,
    *,
    resource_type: str,
    resource_id: str,
    site: str | None = None,
) -> PolicyDecision:
    """Authorize ``action`` on a resource of the stored reservation ``record``.

    Unlike ``Gate.decide`` this tells the policy the reservation's lifecycle state, so a
    released, expired or revoked reservation is never active, whatever its approval status
    says (T31: the policy fails closed at the source, no per-route state check needed)."""
    return g.s.policy.authorize(
        g.principal,
        action,
        ResourceContext(
            tenant=g.principal.tenant,
            resource_type=resource_type,
            resource_id=resource_id[:200],
            site=site,
            reservation=record.reservation,
            reservation_state=record.state.value,
        ),
        at=g.s.clock.now(),
    )


def require_for_record(
    g: Gate,
    action: Action,
    record: ReservationRecord,
    *,
    resource_type: str,
    resource_id: str,
    site: str | None = None,
) -> PolicyDecision:
    """:func:`decide_for_record`, auditing and raising ``PolicyDeniedError`` on a refusal."""
    decision = decide_for_record(
        g, action, record, resource_type=resource_type, resource_id=resource_id, site=site
    )
    if not decision.allowed:
        g.s.audit.emit(
            decision_audit_event(
                decision,
                clock=g.s.clock,
                ids=g.s.ids,
                actor=g.principal.id,
                tenant=g.principal.tenant,
                correlation_id=record.reservation.correlation_id,
                subject_type=resource_type,
                subject_id=resource_id[:200],
            )
        )
    return decision.enforce()


class PocGuardUnavailableError(CyberRangeError):
    """The POC guard could not be consulted. The request is refused (fail closed)."""

    default_code = "poc_guard_unavailable"


def poc_bound(g: Gate, reservation_id: str) -> bool:
    """Whether the reservation is POC (charter) bound.

    A store error inside the guard is a typed, fail-closed refusal (``poc_guard_unavailable``),
    never an untyped 500 and never "not bound" (T29 nit 3)."""
    try:
        return bool(g.s.poc_guard.refuses(reservation_id))
    except Exception as exc:
        raise PocGuardUnavailableError(
            "the POC guard could not be consulted; the request is refused",
            details={"reservation_id": reservation_id},
        ) from exc


def refuse_charter_bound(g: Gate, reservation_id: str) -> None:
    """:meth:`Gate.refuse_charter_bound` with the guard failure typed."""
    if poc_bound(g, reservation_id):
        g.refuse_charter_bound(reservation_id)


def refuse_poc_teardown(g: Gate, reservation_id: str) -> None:
    """409 ``poc_closeout_required``: a charter-bound range ends through the six-step closeout.

    Plain teardown would skip the vendor-access revocation that must precede release
    (safety invariant 7); the POC closeout revokes vendor access, retains evidence, and only
    then releases the range."""
    if poc_bound(g, reservation_id):
        raise ConflictError(
            "the reservation is bound to a POC charter: end it through the POC closeout",
            code="poc_closeout_required",
            details={"reservation_id": reservation_id},
        )


def busy_with(g: Gate, reservation_id: str, *, own_kind: str, own_subject: str) -> list[str]:
    """What keeps a range from being torn down or reverted: other queued or running jobs on
    the reservation, and runs that are not closed (a run can outlive its job record after a
    restart). A repeat of the same operation on the same subject is not "busy": the job
    runner returns the active one."""
    busy = [
        f"job:{j.id}"
        for j in g.s.api_store.active_jobs()
        if j.reservation_id == reservation_id
        and not (j.kind == own_kind and j.subject_id == own_subject)
    ]
    busy += [
        f"run:{r.id}"
        for r in g.s.controller.list_runs(g.principal.tenant)
        if r.reservation_id == reservation_id and r.state is not RunState.CLOSED
    ]
    return sorted(busy)


def require_idle(g: Gate, reservation_id: str, *, kind: str, subject: str) -> None:
    busy = busy_with(g, reservation_id, own_kind=kind, own_subject=subject)
    if busy:
        raise ConflictError(
            "an operation or run is active on this reservation: wait for it, or stop the run first",
            code="range_busy",
            details={"busy": busy},
        )


def job_view(job: JobRecord) -> m.JobView:
    return m.JobView(
        id=job.id,
        kind=job.kind,
        status=job.status.value,  # type: ignore[arg-type]
        subject_type=job.subject_type,
        subject_id=job.subject_id,
        requested_by=job.requested_by,
        created_at=job.created_at,
        updated_at=job.updated_at,
        result=job.result,
        error=m.Problem.model_validate(job.error) if job.error else None,
    )


def job_location(body: dict[str, Any]) -> str:
    return f"/api/v1/jobs/{body['id']}"


def _range_view(g: Gate, ctx: lookups.RangeContext) -> m.RangeView:
    return range_view(
        ctx.record,
        g.s.lifecycle.range_state(ctx.record.id),
        g.s.workflow_store.transitions(ctx.record.id),
    )


@router.post(
    "/ranges",
    status_code=202,
    response_model=m.JobView,
    summary="Provision a range on an approved reservation (asynchronous: returns a job)",
)
def provision_range(body: m.ProvisionRequest, request: Request, g: GateDep, key: IdempotencyKeyDep):
    record = lookups.reservation(g, body.reservation_id)
    g.require(
        Action.RANGE_PROVISION,
        resource_type="range",
        resource_id=record.id,
        reservation=record.reservation,
    )
    require_provisionable(record)
    refuse_charter_bound(g, record.id)  # a charter-bound reservation goes through /poc
    plan = g.s.api_store.get_execution_plan(record.id)
    if plan is None:
        raise NotFoundError("the reservation has no compiled plan", code="plan_not_found")
    actor = g.principal.id

    def work() -> dict[str, Any]:
        # The reservation may have been cancelled since the request was accepted.
        require_provisionable(g.s.reservations.get(record.id))
        return provision_result(g.s.lifecycle.provision(plan, actor=actor))

    def submit() -> m.JobView:
        return job_view(
            g.s.jobs.submit(
                g.principal,
                kind="range.provision",
                subject_type="reservation",
                subject_id=record.id,
                reservation_id=record.id,
                view_action=Action.RANGE_VIEW.value,
                work=work,
            )
        )

    return run_idempotent(g.s, g.principal, request, key, body, 202, submit, location=job_location)


@router.get("/ranges", response_model=m.RangeList)
def list_ranges(g: GateDep) -> m.RangeList:
    items = []
    for record in g.s.workflow_store.list_ranges():
        if record.tenant != g.principal.tenant:
            continue
        reservation = lookups.reservation_of(g, record.reservation_id)
        if g.allowed(
            Action.RANGE_VIEW,
            resource_type="range",
            resource_id=record.id,
            reservation=reservation.reservation,
        ):
            ctx = lookups.RangeContext(record, reservation)
            items.append(_range_view(g, ctx))
    return m.RangeList(items=items, count=len(items))


@router.get("/ranges/{range_id}", response_model=m.RangeView)
def get_range(range_id: str, g: GateDep) -> m.RangeView:
    ctx = lookups.range_(g, range_id)
    g.require(
        Action.RANGE_VIEW,
        resource_type="range",
        resource_id=ctx.record.id,
        reservation=ctx.reservation.reservation,
    )
    return _range_view(g, ctx)


@router.post(
    "/ranges/{range_id}/reset",
    status_code=202,
    response_model=m.JobView,
    summary="Revert an active range to its checkpoint (asynchronous: returns a job)",
)
def reset_range(range_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    ctx = lookups.range_(g, range_id)
    require_for_record(
        g, Action.RANGE_RESET, ctx.reservation, resource_type="range", resource_id=ctx.record.id
    )
    state = g.s.lifecycle.range_state(ctx.record.id)
    if state is not RangeState.ACTIVE:
        raise ConflictError(
            f"range {ctx.record.id} is {state.value}, not active; cannot reset",
            code="range_not_active",
            details={"state": state.value},
        )
    actor = g.principal.id

    def work() -> dict[str, Any]:
        require_idle(g, ctx.reservation.id, kind="range.reset", subject=ctx.record.id)
        record = g.s.lifecycle.reset(ctx.record.id, actor=actor)
        return {
            "range_id": record.id,
            "state": g.s.lifecycle.range_state(record.id).value,
        }

    def submit() -> m.JobView:
        require_idle(g, ctx.reservation.id, kind="range.reset", subject=ctx.record.id)
        return job_view(
            g.s.jobs.submit(
                g.principal,
                kind="range.reset",
                subject_type="range",
                subject_id=ctx.record.id,
                reservation_id=ctx.reservation.id,
                view_action=Action.RANGE_VIEW.value,
                work=work,
            )
        )

    return run_idempotent(g.s, g.principal, request, key, None, 202, submit, location=job_location)


@router.post(
    "/ranges/{range_id}/teardown",
    status_code=202,
    response_model=m.JobView,
    summary="Tear a range down and release its reservation (asynchronous: returns a job)",
)
def teardown_range(
    range_id: str,
    body: m.TeardownRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    ctx = lookups.range_(g, range_id)
    g.require(
        Action.RANGE_TEARDOWN,
        resource_type="range",
        resource_id=ctx.record.id,
        reservation=ctx.reservation.reservation,
    )
    refuse_poc_teardown(g, ctx.reservation.id)
    actor = g.principal.id

    def work() -> dict[str, Any]:
        require_idle(g, ctx.reservation.id, kind="range.teardown", subject=ctx.record.id)
        return teardown_result(
            g.s.lifecycle.teardown(ctx.record.id, actor=actor, reason=body.reason)
        )

    def submit() -> m.JobView:
        require_idle(g, ctx.reservation.id, kind="range.teardown", subject=ctx.record.id)
        return job_view(
            g.s.jobs.submit(
                g.principal,
                kind="range.teardown",
                subject_type="range",
                subject_id=ctx.record.id,
                reservation_id=ctx.reservation.id,
                view_action=Action.RANGE_VIEW.value,
                work=work,
            )
        )

    return run_idempotent(g.s, g.principal, request, key, body, 202, submit, location=job_location)


@router.post(
    "/ranges/{range_id}/reconcile",
    response_model=m.ReconcileView,
    summary="Compare provider truth with the recorded resources (read-only, never deletes)",
)
def reconcile_range(range_id: str, g: GateDep) -> dict[str, Any]:
    ctx = lookups.range_(g, range_id)
    g.require(
        Action.RANGE_RECONCILE,
        resource_type="range",
        resource_id=ctx.record.id,
        reservation=ctx.reservation.reservation,
    )
    return reconcile_data(ctx.record.id, g.s.lifecycle.reconcile(ctx.record.id))


@router.get(
    "/jobs/{job_id}",
    response_model=m.JobView,
    summary="Status and result of a long-running operation",
)
def get_job(job_id: str, g: GateDep) -> m.JobView:
    job = lookups.job(g, job_id)
    reservation = (
        lookups.reservation_of(g, job.reservation_id).reservation if job.reservation_id else None
    )
    g.require(
        Action(job.view_action),
        resource_type="job",
        resource_id=job.id,
        reservation=reservation,
    )
    return job_view(job)
