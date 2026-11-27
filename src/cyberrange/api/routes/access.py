"""Access-grant routes: user VPN grants for a reservation (plan §8, §10.2).

* RBAC runs *before* any access service is called (T08 integration note): ``access.request``
  needs reservation membership and the reservation window; ``range.connect`` guards the
  config download; ``access.revoke`` guards revocation.
* A grant is for the caller only: the principal and role come from the authenticated identity,
  never from the body, and routes are derived by the access service from the reservation's
  targets (never from the role). A repeat with the same parameters returns the same grant; a
  repeat with different parameters is refused by the service.
* The rendered client config is returned to the grant's owner only. Key material is never
  present, only ``secret://`` references inside the service's own records.

Known gap (follow-up for the compiler, T10): ``TopologyCompiler.compile`` does not carry
requested access grants into the reservation, so only the reservation's owner is a
reservation member and can request access, and the reservation quota does not count grants.
This route treats an authorised request as the grant request itself.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import GateDep, IdempotencyKeyDep, not_found, run_idempotent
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
from cyberrange.inventory import ReservationState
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
    g.require(
        Action.ACCESS_REQUEST,
        resource_type="access_grant",
        resource_id=record.id,
        reservation=record.reservation,
    )
    # Access is only ever granted on a held reservation whose range is active: a released
    # reservation has freed its addresses, and new access behind them would outlive it.
    if record.state is not ReservationState.HELD:
        raise ConflictError(
            f"reservation {record.id} is {record.state.value}",
            code="reservation_closed",
            details={"state": record.state.value},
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

    def work() -> m.AccessGrantView:
        spec = AccessGrantSpec(
            principal=g.principal.id,
            role=role,
            kind=AccessKind.USER_VPN,
            protocol=body.protocol,
            targets=tuple(body.targets),
        )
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


@router.get(
    "/reservations/{reservation_id}/access-grants",
    response_model=m.AccessGrantList,
    summary="Grants of a reservation (own grants; oversight roles see all)",
)
def list_grants(reservation_id: str, g: GateDep) -> m.AccessGrantList:
    record = lookups.reservation(g, reservation_id)
    g.require(
        Action.RANGE_VIEW,
        resource_type="access_grant",
        resource_id=record.id,
        reservation=record.reservation,
    )
    oversight = bool(set(g.principal.roles) & _OVERSIGHT_ROLES)
    items = [
        grant_view(grant)
        for grant in g.s.access.grants(record.id)
        if oversight or grant.identity == g.principal.id
    ]
    return m.AccessGrantList(items=items, count=len(items))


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
        resource_type="access_grant",
        resource_id=grant.id,
        reservation=reservation.reservation,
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
        reservation=reservation.reservation,
    )
    try:
        revoked = g.s.access.revoke_grant(
            grant.id, actor=g.principal.id, reason=f"revoked by {g.principal.id}"
        )
    except NotFoundError:
        raise not_found("access_grant", grant.id) from None
    return grant_view(revoked)
