"""VPN sessions (task T56; decision D16; invariants 13, 16).

``/vpn/sessions`` lists the live VPN sessions of the caller's tenant's instances: user,
instance, connected since, last seen, and whether the peer shook hands inside the configured
interval. A peer the gateway does not report as recently seen is shown not connected.

* ``vpn.session.view`` lists and reads; a caller without it lists nothing and gets an audited
  403 when reading one session (the same answer for every ID, so it reveals nothing).
* ``vpn.session.revoke`` revokes one session (the gateway peer is removed first, then the
  grant and its credentials), audited. Another tenant's session and a missing one are the
  same 404.

No key, tunnel address or credential is ever returned. The remote endpoint is shown only to
callers who may revoke.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from cyberrange.access import VpnSession, VpnSessionService
from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, authorizes
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.policy.catalog import VPN_SESSION_REVOKE, VPN_SESSION_VIEW
from cyberrange.rbac import requires_permission

router = APIRouter(tags=["vpn"])


def get_vpn_sessions(request: Request) -> VpnSessionService:
    state = request.app.state
    service = getattr(state, "vpn_session_service", None) or state.services.vpn_sessions
    assert isinstance(service, VpnSessionService)
    return service


SessionsDep = Annotated[VpnSessionService, Depends(get_vpn_sessions)]


@authorizes
def view_gate(g: GateDep) -> Gate:
    """No refusal here: the service answers an empty list (list) or an audited 403 (read) to a
    caller without ``vpn.session.view``."""
    return g


@authorizes
def revoke_gate(g: GateDep) -> Gate:
    """The service refuses (403, audited) a caller without ``vpn.session.revoke``."""
    return g


requires_permission(view_gate, VPN_SESSION_VIEW)
requires_permission(revoke_gate, VPN_SESSION_REVOKE)
ViewDep = Annotated[Gate, Depends(view_gate)]
RevokeDep = Annotated[Gate, Depends(revoke_gate)]


class VpnSessionView(m.View):
    id: str = Field(description="The session ID (the grant it belongs to).")
    user: str
    instance_id: str
    connected: bool = Field(description="A handshake was seen inside the configured interval.")
    connected_since: datetime | None
    last_seen: datetime | None = Field(description="The last handshake the gateway reported.")
    issued_at: datetime
    expires_at: datetime
    rx_bytes: int
    tx_bytes: int
    remote_endpoint: str | None = Field(description="Only shown to callers who may revoke.")
    gateway_readable: bool = Field(
        description="False when the gateway could not be read; no session is then shown connected."
    )


class VpnSessionList(m.ListView):
    items: list[VpnSessionView]


class RevokeRequest(m.StrictRequest):
    reason: str = Field(min_length=1, max_length=200)


def _view(s: VpnSession) -> VpnSessionView:
    return VpnSessionView(
        id=s.id,
        user=s.user,
        instance_id=s.instance_id,
        connected=s.connected,
        connected_since=s.connected_since,
        last_seen=s.last_seen,
        issued_at=s.issued_at,
        expires_at=s.expires_at,
        rx_bytes=s.rx_bytes,
        tx_bytes=s.tx_bytes,
        remote_endpoint=s.remote_endpoint,
        gateway_readable=s.gateway_readable,
    )


_SESSIONS = ListSpec[VpnSessionView](
    sorts={
        **attr_sorts("connected", "connected_since", "last_seen", "expires_at", "instance_id"),
        "user": lambda s: s.user.lower(),
    },
    default_sort="user",
    search=lambda s: (s.user, s.instance_id),
)


@router.get(
    "/vpn/sessions",
    response_model=VpnSessionList,
    summary="VPN sessions across the caller's tenant's instances",
)
def list_sessions(
    g: ViewDep,
    service: SessionsDep,
    query: ListQueryDep,
    instance_id: str | None = None,
    user: str | None = None,
    connected: bool | None = None,
) -> VpnSessionList:
    views = [
        _view(s)
        for s in service.list_for(g.principal)
        if (instance_id is None or s.instance_id == instance_id)
        and (user is None or s.user == user)
        and (connected is None or s.connected is connected)
    ]
    page = paginate(views, query, _SESSIONS)
    return VpnSessionList(items=list(page.items), **page.meta())


@router.get("/vpn/sessions/{session_id}", response_model=VpnSessionView, summary="One session")
def get_session(session_id: str, g: ViewDep, service: SessionsDep) -> VpnSessionView:
    return _view(service.get(g.principal, session_id))


@router.post(
    "/vpn/sessions/{session_id}/revoke",
    response_model=VpnSessionView,
    summary="Revoke one session (audited): the gateway peer is removed, then the grant",
)
def revoke_session(
    session_id: str, body: RevokeRequest, g: RevokeDep, service: SessionsDep
) -> VpnSessionView:
    return _view(service.revoke(g.principal, session_id, reason=body.reason))
