"""VPN sessions across a tenant's instances: listing and single-session revocation (T56).

A *session* here is a live grant: one user's WireGuard peer into one instance (reservation).
Rows join the platform's grants with what the gateway reports for the peer (last handshake,
connected since). A peer with no handshake inside ``handshake_interval_seconds`` is shown
**not connected**; a gateway that cannot be read shows every session not connected (never
connected by guess).

Rules
    * Tenant scope on every read path (invariant 16): only the caller's tenant's grants are
      considered; another tenant's session and a missing one are the same ``not found``.
    * ``vpn.session.view`` lists (a caller without it gets an empty list); ``vpn.session.revoke``
      revokes one session and also reveals the remote endpoint in the list.
    * Revocation cuts access first (the gateway peer is removed), then revokes the grant and
      its credentials. If the gateway cannot be reached nothing changes and the error says so.
    * Every revocation attempt is audited with the grant's correlation ID; no key or address
      of the client appears in an event.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from cyberrange.access._audit import Auditor, check_reason
from cyberrange.access.errors import (
    CredentialRevocationFailed,
    GatewayPeerFailed,
    SessionRevocationFailed,
    VpnPermissionError,
    VpnSessionNotFound,
)
from cyberrange.access.models import AccessGrant, GrantStatus
from cyberrange.access.service import AccessService
from cyberrange.access.store import AccessStore
from cyberrange.domain import (
    AuditOutcome,
    AuditSink,
    Clock,
    CyberRangeError,
    DomainModel,
    IdFactory,
    IdPrefix,
    NotFoundError,
    Principal,
)

VPN_SESSION_VIEW = "vpn.session.view"
VPN_SESSION_REVOKE = "vpn.session.revoke"
DEFAULT_HANDSHAKE_INTERVAL_SECONDS = 180
"""WireGuard rekeys every 120 s while traffic flows; a handshake older than this is stale."""


@dataclass(frozen=True)
class PeerObservation:
    last_handshake: datetime | None = None
    connected_since: datetime | None = None
    rx_bytes: int = 0
    tx_bytes: int = 0
    remote_endpoint: str | None = None


class SessionGateway(Protocol):
    """What the session service needs of the gateway (``access_gateway.SessionBridge``)."""

    def observe(self) -> Mapping[str, PeerObservation]:
        """Public key -> live state of every peer the gateway holds."""
        ...

    def disconnect(self, public_key: str) -> None:
        """Remove the peer if it exists and the platform created it; idempotent."""
        ...


class VpnSession(DomainModel):
    id: str
    """The grant's ID (one peer per grant)."""
    user: str
    instance_id: str
    tenant: str
    connected: bool
    connected_since: datetime | None = None
    last_seen: datetime | None = None
    issued_at: datetime
    expires_at: datetime
    rx_bytes: int = 0
    tx_bytes: int = 0
    remote_endpoint: str | None = None
    """Only for callers who may revoke."""
    peer_present: bool = False
    gateway_readable: bool = True


class Permissions(Protocol):
    def holds(self, principal: Principal, permission: str) -> bool: ...


class VpnSessionService:
    def __init__(
        self,
        *,
        store: AccessStore,
        access: AccessService,
        gateway: SessionGateway,
        permissions: Permissions,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        handshake_interval_seconds: int = DEFAULT_HANDSHAKE_INTERVAL_SECONDS,
    ) -> None:
        self._store = store
        self._access = access
        self._gateway = gateway
        self._permissions = permissions
        self._clock = clock
        self._ids = ids
        self._audit = Auditor(audit, clock, ids)
        self._interval = timedelta(seconds=handshake_interval_seconds)

    def can_view(self, principal: Principal) -> bool:
        return self._permissions.holds(principal, VPN_SESSION_VIEW) or self.can_revoke(principal)

    def can_revoke(self, principal: Principal) -> bool:
        return self._permissions.holds(principal, VPN_SESSION_REVOKE)

    def _grants(self, tenant: str) -> list[AccessGrant]:
        now = self._clock.now()
        out = [
            g
            for res in self._store.reservations_with_grants()
            for g in self._store.grants_for(res)
            if g.tenant == tenant and g.status is GrantStatus.ACTIVE and g.expires_at > now
        ]
        return sorted(out, key=lambda g: (g.reservation_id, g.identity, g.id))

    def _observe(self) -> tuple[Mapping[str, PeerObservation], bool]:
        try:
            return self._gateway.observe(), True
        except CyberRangeError:
            return {}, False

    def _row(
        self,
        grant: AccessGrant,
        seen: Mapping[str, PeerObservation],
        readable: bool,
        *,
        reveal: bool,
    ) -> VpnSession:
        peer = seen.get(grant.public_key)
        now = self._clock.now()
        connected = bool(
            peer is not None
            and peer.last_handshake is not None
            and timedelta(0) <= now - peer.last_handshake <= self._interval
        )
        return VpnSession(
            id=grant.id,
            user=grant.identity,
            instance_id=grant.reservation_id,
            tenant=grant.tenant,
            connected=connected,
            connected_since=peer.connected_since if peer and connected else None,
            last_seen=peer.last_handshake if peer else None,
            issued_at=grant.issued_at,
            expires_at=grant.expires_at,
            rx_bytes=peer.rx_bytes if peer else 0,
            tx_bytes=peer.tx_bytes if peer else 0,
            remote_endpoint=peer.remote_endpoint if peer and reveal else None,
            peer_present=peer is not None,
            gateway_readable=readable,
        )

    def list_for(self, principal: Principal) -> tuple[VpnSession, ...]:
        """The tenant's live sessions; empty for a caller who may not view them."""
        if not self.can_view(principal):
            return ()
        seen, readable = self._observe()
        reveal = self.can_revoke(principal)
        return tuple(
            self._row(g, seen, readable, reveal=reveal) for g in self._grants(principal.tenant)
        )

    def _require(self, principal: Principal, permission: str) -> None:
        allowed = (
            self.can_view(principal)
            if permission == VPN_SESSION_VIEW
            else self.can_revoke(principal)
        )
        if allowed:
            return
        self._audit.emit(
            actor=principal.id,
            action="vpn.session.denied",
            subject_type="vpn_session",
            subject_id="-",
            tenant=principal.tenant,
            correlation_id=self._correlation(),
            outcome=AuditOutcome.DENIED,
            details={"permission": permission},
        )
        raise VpnPermissionError(
            f"the {permission} permission is required",
            details={"permission": permission, "rule_ids": [f"permission.{permission}"]},
        )

    def get(self, principal: Principal, session_id: str) -> VpnSession:
        self._require(principal, VPN_SESSION_VIEW)
        grant = self._visible(principal, session_id)
        seen, readable = self._observe()
        return self._row(grant, seen, readable, reveal=self.can_revoke(principal))

    def _visible(
        self, principal: Principal, session_id: str, *, finishing: bool = False
    ) -> AccessGrant:
        """The caller's tenant's live session. With ``finishing`` (revoke only) a grant that
        is already revoked or expired but whose credentials were not revoked also resolves,
        so a retry after a credential failure can finish the job."""
        try:
            grant = self._store.get_grant(session_id)
        except NotFoundError:
            raise VpnSessionNotFound("VPN session not found") from None
        live = grant.status is GrantStatus.ACTIVE and grant.expires_at > self._clock.now()
        unfinished = (
            finishing and grant.status is not GrantStatus.ACTIVE and not grant.credentials_revoked
        )
        if grant.tenant != principal.tenant or not (live or unfinished):
            raise VpnSessionNotFound("VPN session not found")
        return grant

    def revoke(self, principal: Principal, session_id: str, *, reason: str) -> VpnSession:
        """Revoke one session: drop the peer, then revoke the grant and its credentials."""
        reason = check_reason(reason)
        self._require(principal, VPN_SESSION_REVOKE)
        grant = self._visible(principal, session_id, finishing=True)
        seen, readable = self._observe()
        before = self._row(grant, seen, readable, reveal=True)
        details = {"reservation_id": grant.reservation_id, "identity": grant.identity}
        try:
            self._gateway.disconnect(grant.public_key)
        except CyberRangeError as exc:
            self._audit.emit(
                actor=principal.id,
                action="vpn.session.revoke",
                subject_type="vpn_session",
                subject_id=grant.id,
                tenant=grant.tenant,
                correlation_id=grant.correlation_id,
                outcome=AuditOutcome.FAILURE,
                details={**details, "error_code": exc.code},
            )
            raise SessionRevocationFailed(
                "the gateway could not drop the peer, so the session was not revoked; retry",
                details={"session_id": grant.id, "gateway_error": exc.code},
            ) from None
        try:
            self._access.revoke_grant(grant.id, actor=principal.id, reason=reason)
        except CredentialRevocationFailed as exc:
            self._audit.emit(
                actor=principal.id,
                action="vpn.session.revoke",
                subject_type="vpn_session",
                subject_id=grant.id,
                tenant=grant.tenant,
                correlation_id=grant.correlation_id,
                outcome=AuditOutcome.FAILURE,
                details={
                    **details,
                    "error_code": exc.code,
                    "peer_removed": not isinstance(exc, GatewayPeerFailed),
                },
            )
            raise
        self._audit.emit(
            actor=principal.id,
            action="vpn.session.revoke",
            subject_type="vpn_session",
            subject_id=grant.id,
            tenant=grant.tenant,
            correlation_id=grant.correlation_id,
            details={**details, "reason": reason, "was_connected": before.connected},
        )
        return before.evolve(connected=False, connected_since=None, peer_present=False)

    def sweep_expired(self) -> tuple[str, ...]:
        """Drop the gateway peer of every expired grant, then expire it (credentials revoked).
        A reservation whose peer cannot be dropped is skipped and retried by the next sweep.
        Returns the expired grant IDs."""
        now = self._clock.now()
        expired: list[str] = []
        for res in self._store.reservations_with_grants():
            due = [
                g
                for g in self._store.grants_for(res)
                if (g.status is GrantStatus.ACTIVE and g.expires_at <= now)
                or (g.status is GrantStatus.EXPIRED and not g.credentials_revoked)
            ]
            try:
                for grant in due:
                    self._gateway.disconnect(grant.public_key)
            except CyberRangeError:
                continue
            if due:
                try:
                    done = self._access.sweep_expired(res)
                except CredentialRevocationFailed as exc:
                    bad = set(exc.details.get("grant_ids", ()))
                    expired += [g.id for g in due if g.id not in bad]
                    continue
                expired += [g.id for g in done]
        return tuple(sorted(expired))

    def _correlation(self) -> str:
        return self._ids.new_id(IdPrefix.CORRELATION)
