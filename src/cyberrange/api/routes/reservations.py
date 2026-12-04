"""Reservation routes (plan §4.3 steps 2-4, §10.1).

``POST /reservations`` is the platform's *reserve*: it compiles an approved revision for a
time window (T10: placement, locks, quota, allocations) and keeps the resulting execution plan
for provisioning. The reservation starts ``pending`` and must be approved before a range can
be provisioned on it.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from cyberrange.access import grantable_nodes
from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, IdempotencyKeyDep, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.api.views import plan_summary, reservation_view
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    ApprovalStatus,
    ConflictError,
    DomainValidationError,
    NotFoundError,
    RangeState,
    TimeWindow,
)
from cyberrange.inventory import ReservationState
from cyberrange.policy import Action
from cyberrange.scenarios import Right

router = APIRouter(tags=["reservations"])


def _location(body: dict[str, Any]) -> str:
    return f"/api/v1/reservations/{body['id']}"


def _full_view(g: Gate, record: Any) -> m.ReservationView:
    plan = g.s.api_store.get_execution_plan(record.id)
    allocations = g.s.allocations.list(reservation_id=record.id)
    return reservation_view(record, plan=plan, allocations=tuple(allocations))


def _grantee_specs(body: m.ReservationCreateRequest, topology: Any) -> tuple[AccessGrantSpec, ...]:
    """The requested grantees as domain specs, refused (422) before anything is reserved when
    one names a node the revision does not have, a node an access scope cannot grant (a
    collector, sensor, gateway...: only jump hosts and lab segments), or a principal appears
    twice. The compiler checks the node IDs again."""
    nodes = {n.id for n in topology.nodes}
    grantable = grantable_nodes(topology)
    seen: set[str] = set()
    specs: list[AccessGrantSpec] = []
    for grantee in body.access_grants:
        unknown = sorted(set(grantee.targets) - nodes)
        if unknown:
            raise DomainValidationError(
                f"access grant for {grantee.principal} names nodes the topology does not have",
                code="access_grant_invalid",
                details={"principal": grantee.principal, "unknown_targets": unknown},
            )
        ungrantable = sorted(set(grantee.targets) - grantable)
        if ungrantable:
            raise DomainValidationError(
                f"access grant for {grantee.principal} names nodes an access grant cannot reach",
                code="access_grant_invalid",
                details={"principal": grantee.principal, "ungrantable_targets": ungrantable},
            )
        if grantee.principal in seen:
            raise DomainValidationError(
                f"{grantee.principal} has more than one access grant",
                code="access_grant_invalid",
                details={"principal": grantee.principal, "reason": "duplicate"},
            )
        seen.add(grantee.principal)
        specs.append(
            AccessGrantSpec(
                principal=grantee.principal,
                role=grantee.role,
                kind=AccessKind.USER_VPN,
                protocol=grantee.protocol,
                targets=tuple(grantee.targets),
            )
        )
    return tuple(specs)


@router.post(
    "/reservations",
    status_code=201,
    response_model=m.ReservationView,
    summary="Reserve and compile an approved revision for a time window",
)
def create_reservation(
    body: m.ReservationCreateRequest, request: Request, g: GateDep, key: IdempotencyKeyDep
):
    revision = lookups.scenario_revision(g, body.revision_id, Right.USE)
    g.require(
        Action.RESERVATION_CREATE,
        resource_type="reservation",
        resource_id=revision.id,
        project=body.project,
    )
    window = TimeWindow.parse({"start": body.window.start, "end": body.window.end})
    grants = _grantee_specs(body, revision.topology)

    def work() -> m.ReservationView:
        result = g.s.compiler.compile(
            revision,
            window=window,
            actor=g.principal.id,
            owner=g.principal.id,
            project=body.project,
            access_grants=grants,
        )
        g.s.api_store.put_execution_plan(result.plan)
        return reservation_view(
            result.reservation, plan=result.plan, allocations=tuple(result.allocations)
        )

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_location)


_RESERVATIONS = ListSpec[m.ReservationView](
    sorts=attr_sorts("created_at", "state", "owner", "project", "site"),
    default_sort="created_at",
    search=lambda v: (v.id, v.owner, v.project, v.site),
)


@router.get("/reservations", response_model=m.ReservationList)
def list_reservations(
    g: GateDep, query: ListQueryDep, state: str | None = None
) -> m.ReservationList:
    items = []
    for record in g.s.reservations.list(tenant=g.principal.tenant):
        if g.allowed(
            Action.RESERVATION_VIEW,
            resource_type="reservation",
            resource_id=record.id,
            reservation=record,
            project=record.reservation.project,
        ):
            items.append(reservation_view(record))
    if state is not None:
        items = [i for i in items if i.state == state]
    page = paginate(items, query, _RESERVATIONS)
    return m.ReservationList(items=list(page.items), **page.meta())


@router.get("/reservations/{reservation_id}", response_model=m.ReservationView)
def get_reservation(reservation_id: str, g: GateDep) -> m.ReservationView:
    record = lookups.reservation(g, reservation_id)
    g.require(
        Action.RESERVATION_VIEW,
        resource_type="reservation",
        resource_id=record.id,
        reservation=record,
        project=record.reservation.project,
    )
    return _full_view(g, record)


@router.get(
    "/reservations/{reservation_id}/plan",
    response_model=m.PlanSummary,
    summary="The compiled execution plan: stages and steps (what provisioning will do)",
)
def get_plan(reservation_id: str, g: GateDep) -> m.PlanSummary:
    record = lookups.reservation(g, reservation_id)
    g.require(
        Action.RESERVATION_VIEW,
        resource_type="reservation",
        resource_id=record.id,
        reservation=record,
        project=record.reservation.project,
    )
    plan = g.s.api_store.get_execution_plan(record.id)
    if plan is None:
        raise NotFoundError("the reservation has no compiled plan", code="plan_not_found")
    summary = plan_summary(plan)
    return summary.model_copy(
        update={
            "step_details": [
                {
                    "id": s.id,
                    "stage": s.stage.value,
                    "operation": s.operation,
                    "family": s.adapter.family.value,
                    "target": s.request.target,
                    "depends_on": list(s.depends_on),
                    "summary": s.summary,
                }
                for s in plan.steps
            ]
        }
    )


def _admin(g: Gate, action: Action, reservation_id: str) -> Any:
    record = lookups.reservation(g, reservation_id)
    g.require(
        action,
        resource_type="reservation",
        resource_id=record.id,
        reservation=record,
        project=record.reservation.project,
    )
    return record


@router.post("/reservations/{reservation_id}/approve", response_model=m.ReservationView)
def approve_reservation(reservation_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    record = _admin(g, Action.RESERVATION_APPROVE, reservation_id)

    def work() -> m.ReservationView:
        return reservation_view(g.s.reservations.approve(record.id, actor=g.principal.id))

    return run_idempotent(g.s, g.principal, request, key, None, 200, work)


@router.post("/reservations/{reservation_id}/reject", response_model=m.ReservationView)
def reject_reservation(
    reservation_id: str,
    body: m.ReservationRejectRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    record = _admin(g, Action.RESERVATION_APPROVE, reservation_id)

    def work() -> m.ReservationView:
        done = g.s.reservations.reject(record.id, actor=g.principal.id, reason=body.reason)
        return reservation_view(done)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.post(
    "/reservations/{reservation_id}/extend",
    response_model=m.ReservationView,
    summary="Move the end of an approved reservation later",
)
def extend_reservation(
    reservation_id: str,
    body: m.ReservationExtendRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    record = _admin(g, Action.RESERVATION_EXTEND, reservation_id)

    def work() -> m.ReservationView:
        done = g.s.reservations.extend(record.id, new_end=body.new_end, actor=g.principal.id)
        return reservation_view(done)

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.post(
    "/reservations/{reservation_id}/cancel",
    response_model=m.ReservationView,
    summary="Release a reservation that has no live range (tear the range down first)",
)
def cancel_reservation(reservation_id: str, request: Request, g: GateDep, key: IdempotencyKeyDep):
    record = _admin(g, Action.RESERVATION_CANCEL, reservation_id)

    def work() -> m.ReservationView:
        # Never free addresses under work in flight: a queued or running provision, reset,
        # teardown or run start on this reservation must finish (or fail) first. Provisioning
        # also re-checks the reservation when it starts, so a cancel that wins a race fails
        # the job instead of leaving a range on a released reservation.
        busy = [j for j in g.s.api_store.active_jobs() if j.reservation_id == record.id]
        if busy:
            raise ConflictError(
                "an operation on this reservation is still queued or running",
                code="reservation_busy",
                details={"jobs": sorted(j.id for j in busy)},
            )
        # Never free addresses behind a range that still exists (invariant 3 and 7).
        for held in g.s.workflow_store.list_ranges():
            if held.reservation_id == record.id and (
                g.s.lifecycle.range_state(held.id) is not RangeState.ARCHIVED
            ):
                raise ConflictError(
                    "the reservation has a range that is not torn down; tear it down first",
                    code="range_exists",
                    details={"range_id": held.id},
                )
        done = g.s.reservations.release(
            record.id, actor=g.principal.id, reason=f"cancelled by {g.principal.id}"
        )
        return reservation_view(done)

    return run_idempotent(g.s, g.principal, request, key, None, 200, work)


def require_provisionable(record: Any) -> None:
    """A range may only be provisioned on a held, approved reservation (fail closed)."""
    if record.state is not ReservationState.HELD:
        raise ConflictError(
            f"reservation {record.id} is {record.state.value}",
            code="reservation_closed",
            details={"state": record.state.value},
        )
    if record.reservation.approval_status is not ApprovalStatus.APPROVED:
        raise ConflictError(
            f"reservation {record.id} is not approved",
            code="reservation_not_approved",
            details={"approval_status": record.reservation.approval_status.value},
        )
