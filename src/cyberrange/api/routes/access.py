"""Access-grant routes: user VPN grants for a reservation (plan §8, §10.2).

* RBAC runs *before* any access service is called (T08 integration note): ``access.request``
  needs reservation membership and the reservation window; ``range.connect`` guards the
  config download; ``access.revoke`` guards revocation.
* A grant is for the caller only: the principal and role come from the authenticated identity,
  never from the body, and routes are derived by the access service from the reservation's
  targets (never from the role). The caller must be a *recorded grantee*: the compiler
  records the requested grantees (trainees, plan §10.2) on the reservation, and the grant
  must match that record (role, protocol, targets within the recorded ones). The reservation
  owner, who needs no record to use their own reservation, may request their own grant.
  Anyone else is refused (``grant_not_requested``). A repeat with the same parameters returns
  the same grant; a repeat with different parameters is refused by the service.
* A released, expired or revoked reservation is refused by the policy itself (the route
  passes the stored reservation state), never approved again.
* Emergency disconnect (``POST /reservations/{id}/emergency-disconnect``) cuts every grant of
  the reservation and, by default, quarantines it. It is looked up tenant-scoped (a foreign
  reservation is the same 404 as a missing one), gated by ``access.revoke``, does *nothing
  but* cut access (no address is released, nothing is torn down, evidence and audit are
  untouched), and is idempotent: a repeat is a no-op that reports the same state. If a
  credential cannot be revoked the call fails (502, retry) after access is already cut.
* Lifting a quarantine (``POST /reservations/{id}/quarantine/lift``) is a separate action,
  ``access.quarantine.lift``, held by tenant admin and security approver only: not by
  ``access.revoke`` and never by the reservation's member trainer, so the party whose lab
  was contained cannot undo it. It needs a reason, is audited, is tenant-scoped (a foreign
  reservation is the same 404 as a missing one) and idempotent (lifting a reservation that
  is not quarantined changes nothing). It restores no grant: access is requested again.
* The rendered client config is returned to the grant's owner only. Key material is never
  present, only ``secret://`` references inside the service's own records.
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import Field

from cyberrange.access import CredentialRevocationFailed, QuarantineRecord
from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, IdempotencyKeyDep, not_found, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.api.views import grant_view
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    ConflictError,
    NotFoundError,
    PolicyDeniedError,
    RangeState,
    Role,
)
from cyberrange.domain.reservation import Reservation
from cyberrange.policy import Action

router = APIRouter(tags=["access"])

_REQUESTER_ROLES = (Role.TRAINEE, Role.TRAINER, Role.EVALUATOR)
_OVERSIGHT_ROLES = frozenset(
    {
        Role.RANGE_OPERATOR,
        Role.TENANT_ADMIN,
        Role.SECURITY_APPROVER,
        Role.NETWORK_APPROVER,
        Role.AUDITOR,
    }
)


def _grant_spec(
    principal: str, role: Role, body: m.AccessGrantRequest, reservation: Reservation
) -> AccessGrantSpec:
    """The grant to issue: the recorded one (narrowed to the requested targets), or, for the
    reservation owner without a record, the caller's own. Anything else is refused."""
    recorded = next(
        (
            s
            for s in reservation.access_grants
            if s.principal == principal and s.kind is AccessKind.USER_VPN
        ),
        None,
    )
    if recorded is None:
        if reservation.owner != principal:
            raise PolicyDeniedError(
                "the reservation did not record a grant for the caller",
                code="grant_not_requested",
            )
        return AccessGrantSpec(
            principal=principal,
            role=role,
            kind=AccessKind.USER_VPN,
            protocol=body.protocol,
            targets=tuple(body.targets),
        )
    if (
        recorded.role is not role
        or recorded.protocol is not body.protocol
        or not set(body.targets) <= set(recorded.targets)
    ):
        raise PolicyDeniedError(
            "the request does not match the grant recorded for the caller",
            code="grant_not_requested",
            details={"role": str(recorded.role), "targets": list(recorded.targets)},
        )
    return recorded.model_copy(update={"targets": tuple(sorted(set(body.targets)))})


def _grant_location(body: dict) -> str:
    return f"/api/v1/access-grants/{body['id']}"


@router.post(
    "/reservations/{reservation_id}/access-grants",
    status_code=201,
    response_model=m.AccessGrantView,
    summary="Request the caller's own VPN grant for an active reservation",
)
def issue_grant(
    reservation_id: str,
    body: m.AccessGrantRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    record = lookups.reservation(g, reservation_id)
    # The policy knows the reservation state: a released (or expired, revoked) reservation
    # has freed its addresses and is never approved, so no access is issued behind it.
    g.require(
        Action.ACCESS_REQUEST,
        reservation=record,
        resource_type="access_grant",
        resource_id=record.id,
    )
    live = [
        r
        for r in g.s.workflow_store.list_ranges()
        if r.reservation_id == record.id and g.s.lifecycle.range_state(r.id) is RangeState.ACTIVE
    ]
    if not live:
        raise ConflictError(f"reservation {record.id} has no active range", code="range_not_active")
    eligible = [r for r in _REQUESTER_ROLES if r in g.principal.roles]
    if body.role is None:
        if len(eligible) != 1:
            raise PolicyDeniedError(
                "name the role to request access as",
                code="role_required",
                details={"eligible": [r.value for r in eligible]},
            )
        role = eligible[0]
    else:
        role = body.role
        if role not in eligible:
            raise PolicyDeniedError("the caller does not hold that role", code="role_not_held")
    revision_id = record.reservation.topology_revision_id
    if revision_id is None:
        raise ConflictError("the reservation has no topology revision", code="no_revision")

    spec = _grant_spec(g.principal.id, role, body, record.reservation)

    def work() -> m.AccessGrantView:
        scope = g.s.access_space.scope(
            record.id,
            g.s.revisions.get(revision_id).topology,
            client_pool=g.s.settings.access_client_pool,
        ).model_copy(update={"requested_grants": (spec,)})
        grant = g.s.access.issue_grant(
            scope,
            spec,
            actor=g.principal.id,
            requested_routes=body.routes,
            ttl_seconds=body.ttl_seconds,
            bandwidth_mbps=body.bandwidth_mbps,
        )
        return grant_view(grant)

    return run_idempotent(g.s, g.principal, request, key, body, 201, work, location=_grant_location)


_GRANTS = ListSpec[m.AccessGrantView](
    sorts=attr_sorts("issued_at", "expires_at", "status", "identity"),
    default_sort="issued_at",
    search=lambda v: (v.id, v.identity, v.role, v.protocol),
)


@router.get(
    "/reservations/{reservation_id}/access-grants",
    response_model=m.AccessGrantList,
    summary="Grants of a reservation (own grants; oversight roles see all)",
)
def list_grants(
    reservation_id: str, g: GateDep, query: ListQueryDep, status: str | None = None
) -> m.AccessGrantList:
    record = lookups.reservation(g, reservation_id)
    g.require(
        Action.RANGE_VIEW,
        resource_type="access_grant",
        resource_id=record.id,
        reservation=record,
    )
    oversight = bool(set(g.principal.roles) & _OVERSIGHT_ROLES)
    items = [
        grant_view(grant)
        for grant in g.s.access.grants(record.id)
        if oversight or grant.identity == g.principal.id
    ]
    if status is not None:
        items = [i for i in items if i.status == status]
    page = paginate(items, query, _GRANTS)
    return m.AccessGrantList(items=list(page.items), **page.meta())


@router.get(
    "/access-grants/{grant_id}/config",
    response_model=m.RenderedConfigView,
    summary="The client configuration of the caller's own active grant",
)
def render_config(grant_id: str, g: GateDep) -> m.RenderedConfigView:
    grant = lookups.grant(g, grant_id)
    reservation = lookups.reservation_of(g, grant.reservation_id)
    g.require(
        Action.RANGE_CONNECT,
        reservation=reservation,
        resource_type="access_grant",
        resource_id=grant.id,
    )
    if grant.identity != g.principal.id:
        raise not_found("access_grant", grant.id)  # someone else's grant: no existence
    rendered = g.s.access.render_config(grant.id, actor=g.principal.id)
    return m.RenderedConfigView(
        grant_id=rendered.grant_id,
        protocol=rendered.protocol.value,
        filename=rendered.filename,
        client_config=rendered.client_text,
        routes=list(rendered.routes),
        content_hash=rendered.content_hash,
    )


@router.delete(
    "/access-grants/{grant_id}",
    response_model=m.AccessGrantView,
    summary="Revoke a grant (sessions end, then credentials are revoked)",
)
def revoke_grant(grant_id: str, g: GateDep) -> m.AccessGrantView:
    grant = lookups.grant(g, grant_id)
    reservation = lookups.reservation_of(g, grant.reservation_id)
    g.require(
        Action.ACCESS_REVOKE,
        resource_type="access_grant",
        resource_id=grant.id,
        reservation=reservation,
    )
    try:
        revoked = g.s.access.revoke_grant(
            grant.id, actor=g.principal.id, reason=f"revoked by {g.principal.id}"
        )
    except NotFoundError:
        raise not_found("access_grant", grant.id) from None
    return grant_view(revoked)


def _quarantine_view(record: QuarantineRecord) -> m.QuarantineView:
    return m.QuarantineView(
        reservation_id=record.reservation_id,
        quarantined_at=record.quarantined_at,
        actor=record.actor,
        reason=record.reason,
    )


@router.post(
    "/reservations/{reservation_id}/emergency-disconnect",
    response_model=m.EmergencyDisconnectView,
    summary="Emergency: end every session, revoke every grant and quarantine the reservation",
)
def emergency_disconnect(
    reservation_id: str,
    body: m.EmergencyDisconnectRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    record = lookups.reservation(g, reservation_id)
    # Not window-bound: an emergency works on an expired or released reservation too.
    g.require(
        Action.ACCESS_REVOKE,
        resource_type="reservation",
        resource_id=record.id,
        reservation=record,
    )

    def work() -> m.EmergencyDisconnectView:
        result = g.s.access.emergency_disconnect(
            record.id,
            correlation_id=record.reservation.correlation_id,
            actor=g.principal.id,
            reason=body.reason,
            quarantine=body.quarantine,
            tenant=record.tenant,
        )
        if result.failures:
            # Access is already cut and quarantined; fail loudly so the caller retries
            # (the retry only finishes the credentials) and no stale answer is replayed.
            raise CredentialRevocationFailed(
                "access is cut but some credentials could not be revoked; repeat the request",
                details={"grant_ids": list(result.failures)},
            )
        quarantine = g.s.access.quarantine_of(record.id)
        return m.EmergencyDisconnectView(
            reservation_id=record.id,
            revoked_grants=list(result.revoked_grants),
            ended_sessions=list(result.ended_sessions),
            quarantined=quarantine is not None,
            quarantine=None if quarantine is None else _quarantine_view(quarantine),
            active_grants=len(g.s.access.active_grants(record.id)),
        )

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


class QuarantineLiftRequest(m.StrictRequest):
    reason: str = Field(min_length=1, max_length=500)


class QuarantineLiftView(m.View):
    reservation_id: str
    lifted: bool = Field(description="False when the reservation was not quarantined (a no-op).")
    quarantined: bool = Field(description="Always false after the call.")
    active_grants: int = Field(
        description="Grants active after the call. A lift restores none: request access again."
    )


@router.post(
    "/reservations/{reservation_id}/quarantine/lift",
    response_model=QuarantineLiftView,
    summary="Lift a quarantine (tenant admin or security approver; restores no grant)",
)
def lift_quarantine(
    reservation_id: str,
    body: QuarantineLiftRequest,
    request: Request,
    g: GateDep,
    key: IdempotencyKeyDep,
):
    record = lookups.reservation(g, reservation_id)
    g.require(
        Action.ACCESS_QUARANTINE_LIFT,
        resource_type="reservation",
        resource_id=record.id,
        reservation=record,
    )

    def work() -> QuarantineLiftView:
        lifted = True
        try:
            g.s.access.lift_quarantine(record.id, actor=g.principal.id, reason=body.reason)
        except ConflictError as exc:
            if exc.code != "not_quarantined":
                raise
            lifted = False  # nothing was quarantined (or a concurrent lift won): a no-op
        return QuarantineLiftView(
            reservation_id=record.id,
            lifted=lifted,
            quarantined=g.s.access.quarantine_of(record.id) is not None,
            active_grants=len(g.s.access.active_grants(record.id)),
        )

    return run_idempotent(g.s, g.principal, request, key, body, 200, work)


@router.get(
    "/reservations/{reservation_id}/quarantine",
    response_model=m.QuarantineState,
    summary="Whether the reservation's access is quarantined",
)
def quarantine_state(reservation_id: str, g: GateDep) -> m.QuarantineState:
    record = lookups.reservation(g, reservation_id)
    g.require(
        Action.RANGE_VIEW,
        resource_type="access_grant",
        resource_id=record.id,
        reservation=record,
    )
    quarantine = g.s.access.quarantine_of(record.id)
    return m.QuarantineState(
        reservation_id=record.id,
        quarantined=quarantine is not None,
        quarantine=None if quarantine is None else _quarantine_view(quarantine),
    )
