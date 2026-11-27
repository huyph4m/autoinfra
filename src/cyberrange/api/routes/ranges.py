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
from cyberrange.domain import ConflictError, NotFoundError, RangeState
from cyberrange.policy import Action

router = APIRouter(tags=["ranges"])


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
    g.refuse_charter_bound(record.id)  # a charter-bound reservation goes through /poc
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
    g.require(
        Action.RANGE_RESET,
        resource_type="range",
        resource_id=ctx.record.id,
        reservation=ctx.reservation.reservation,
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
        record = g.s.lifecycle.reset(ctx.record.id, actor=actor)
        return {
            "range_id": record.id,
            "state": g.s.lifecycle.range_state(record.id).value,
        }

    def submit() -> m.JobView:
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
    actor = g.principal.id

    def work() -> dict[str, Any]:
        return teardown_result(
            g.s.lifecycle.teardown(ctx.record.id, actor=actor, reason=body.reason)
        )

    def submit() -> m.JobView:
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
