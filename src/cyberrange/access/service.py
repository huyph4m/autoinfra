"""User access service: grants, sessions, expiry, revocation, emergency disconnect.

Safety properties (plan §8.1, §10.2):

* routes come from the reservation's targets (``route_policy``), never from the role;
* one live grant per identity per reservation; a repeat request returns it; key references
  are never shared (a provider that returns a reference twice is refused);
* a grant exists only inside the reservation window and is capped at its end; expiry is by
  the injected clock, and expired or revoked grants are never listed active or rendered;
* revocation disconnects sessions, marks the grant revoked (no more config, no login) and
  only then revokes and destroys the credentials; a failed credential step leaves the
  grant revoked and is retried by calling ``revoke_grant`` again;
* emergency disconnect sets the quarantine first, so nothing new can be issued, then
  revokes every grant. It touches access only: evidence and audit are untouched.

Audit actions (all under the reservation's correlation ID): ``access.grant.issue``,
``access.route.assign``, ``access.login``, ``access.session.start``, ``access.session.end``,
``access.violation``, ``access.config.render``, ``access.grant.revoke``,
``access.grant.expire``, ``access.emergency.disconnect``, ``access.quarantine.lift``.
"""

from __future__ import annotations

import ipaddress
import threading
from collections.abc import Mapping, Sequence
from datetime import timedelta

from cyberrange.access._audit import Auditor, check_actor, check_reason
from cyberrange.access.backends import VpnBackend, default_backends
from cyberrange.access.errors import (
    GRANT_NOT_REQUESTED,
    MFA_REQUIRED,
    RESERVATION_NOT_ACTIVE,
    RESERVATION_QUARANTINED,
    AccessDeniedError,
    AccessInvariantError,
    CredentialRevocationFailed,
    GatewayPeerFailed,
    GrantNotActiveError,
    RoutePolicyViolation,
)
from cyberrange.access.keys import KeyProvider
from cyberrange.access.models import (
    AccessGrant,
    AccessSession,
    AssignedRoute,
    EmergencyDisconnectResult,
    GatewaySettings,
    GrantStatus,
    QuarantineRecord,
    RenderedConfig,
    ReservationAccessScope,
)
from cyberrange.access.peers import GrantPeers
from cyberrange.access.route_policy import (
    AccessPolicy,
    RouteViolation,
    derive_routes,
    narrow_to_requested,
)
from cyberrange.access.store import AccessStore
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    VpnProtocol,
    canonical_hash,
)

SYSTEM_ACTOR = "access-service"


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


class AccessService:
    def __init__(
        self,
        *,
        store: AccessStore,
        keys: KeyProvider,
        gateway: GatewaySettings,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        policy: AccessPolicy | None = None,
        backends: Mapping[VpnProtocol, VpnBackend] | None = None,
        peers: GrantPeers | None = None,
    ) -> None:
        self._peers = peers
        self._store = store
        self._keys = keys
        self._gateway = gateway
        self._clock = clock
        self._ids = ids
        self._audit = Auditor(audit, clock, ids)
        self._policy = policy or AccessPolicy()
        self._backends = dict(backends) if backends is not None else default_backends()
        self._lock = threading.RLock()

    def attach_peers(self, peers: GrantPeers) -> None:
        """Late-bind the gateway bridge (composition time, once). From then on a grant is also
        a gateway peer: added before the grant is stored, removed before its keys are revoked."""
        if self._peers is not None:
            raise ConflictError("a gateway bridge is already attached", code="peers_attached")
        self._peers = peers

    # -- issuing --------------------------------------------------------------------

    def issue_grant(
        self,
        scope: ReservationAccessScope,
        spec: AccessGrantSpec,
        *,
        actor: str,
        requested_routes: Sequence[str] | None = None,
        ttl_seconds: int | None = None,
        bandwidth_mbps: int | None = None,
    ) -> AccessGrant:
        """Issue (or return) the individual grant for ``spec.principal`` in the reservation."""
        actor = check_actor(actor)
        with self._lock:
            now = self._clock.now()
            self._require_open(scope, spec, actor, now)
            assigned, ttl, bandwidth = self._validate_request(
                scope, spec, actor, requested_routes, ttl_seconds, bandwidth_mbps
            )
            existing = self._store.live_grant_for(scope.reservation_id, spec.principal)
            if existing is not None and existing.expires_at <= now:
                self._expire(existing, actor=SYSTEM_ACTOR)
                existing = None
            if existing is not None:
                same = (
                    existing.protocol is spec.protocol
                    and existing.targets == spec.targets
                    and existing.routes
                    == tuple(sorted(assigned, key=lambda r: (r.target, r.prefix)))
                    and existing.bandwidth_limit_mbps == bandwidth
                    and existing.expires_at
                    == min(existing.issued_at + timedelta(seconds=ttl), scope.window.end)
                )
                if not same:
                    raise IdempotencyConflictError(
                        "the identity already holds a different grant in this reservation",
                        code="grant_conflict",
                        details={"grant_id": existing.id},
                    )
                return existing
            expires_at = min(now + timedelta(seconds=ttl), scope.window.end)
            address = self._allocate_address(scope)
            assert spec.protocol is not None
            material = self._keys.issue(
                purpose="user_vpn",
                owner=spec.principal,
                reservation_id=scope.reservation_id,
                protocol=spec.protocol,
                expires_at=expires_at,
            )
            peer_attempted = False
            grant: AccessGrant | None = None
            try:
                self._require_unshared(material.key_id, material.private_key_ref, material.psk_ref)
                grant = AccessGrant(
                    id=self._ids.new_id(IdPrefix.ACCESS_GRANT),
                    reservation_id=scope.reservation_id,
                    tenant=scope.tenant,
                    correlation_id=scope.correlation_id,
                    identity=spec.principal,
                    role=spec.role,
                    protocol=spec.protocol,
                    targets=spec.targets,
                    routes=assigned,
                    client_address=address,
                    key_id=material.key_id,
                    private_key_ref=material.private_key_ref,
                    public_key=material.public_key,
                    psk_ref=material.psk_ref,
                    cert_ref=material.cert_ref,
                    dns=scope.dns,
                    mtu=self._policy.mtu,
                    bandwidth_limit_mbps=bandwidth,
                    issued_at=now,
                    expires_at=expires_at,
                )
                if self._peers is not None:
                    peer_attempted = True
                    self._ensure_peer(grant, actor)
                self._store.create_grant(grant)
            except Exception as failure:
                if peer_attempted and grant is not None and self._peers is not None:
                    dropped = self._drop_peer(grant)
                    if dropped is not None:
                        failure.add_note(f"the gateway peer could not be removed: {dropped}")
                self._keys.revoke(material.key_id)
                self._keys.destroy(material.key_id)
                raise
            self._emit(
                grant,
                actor,
                "access.grant.issue",
                {
                    "identity": grant.identity,
                    "protocol": grant.protocol.value,
                    "targets": list(grant.targets),
                    "expires_at": grant.expires_at.isoformat(),
                    "key_id": grant.key_id,
                    "bandwidth_limit_mbps": grant.bandwidth_limit_mbps,
                },
            )
            for route in grant.routes:
                self._emit(
                    grant,
                    actor,
                    "access.route.assign",
                    {"prefix": route.prefix, "target": route.target},
                )
            return grant

    def _validate_request(
        self,
        scope: ReservationAccessScope,
        spec: AccessGrantSpec,
        actor: str,
        requested_routes: Sequence[str] | None,
        ttl_seconds: int | None,
        bandwidth_mbps: int | None,
    ) -> tuple[tuple[AssignedRoute, ...], int, int]:
        """Routes, lifetime and bandwidth for a request; every violation is audited and
        raised, on first issue and on every repeat alike."""
        assigned, violations = derive_routes(scope, spec, self._policy)
        if requested_routes is not None and not violations:
            assigned, extra = narrow_to_requested(assigned, requested_routes, self._policy, scope)
            violations = extra
            if not violations and not assigned:
                violations = (
                    RouteViolation(code="access.no_routes", prefix="-", reason="no routes"),
                )
        if violations:
            self._violation(scope, spec.principal, actor, violations)
            raise RoutePolicyViolation(
                "the requested routes break the route policy",
                details={"violations": [v.to_data() for v in violations]},
            )
        try:
            ttl = self._ttl(ttl_seconds)
        except RoutePolicyViolation:
            v = RouteViolation(code="access.ttl_limit", prefix="-", reason="lifetime out of limits")
            self._violation(scope, spec.principal, actor, (v,))
            raise RoutePolicyViolation(
                "grant lifetime is outside the policy limits",
                code="grant_ttl_invalid",
                details={"violations": [v.to_data()]},
            ) from None
        bandwidth = (
            self._policy.default_bandwidth_mbps if bandwidth_mbps is None else bandwidth_mbps
        )
        if not 1 <= bandwidth <= self._policy.max_bandwidth_mbps:
            v = RouteViolation(
                code="access.bandwidth_limit",
                prefix="-",
                reason=f"bandwidth must be 1-{self._policy.max_bandwidth_mbps} Mbit/s",
            )
            self._violation(scope, spec.principal, actor, (v,))
            raise RoutePolicyViolation(
                "bandwidth is outside the policy limit", details={"violations": [v.to_data()]}
            )
        return assigned, ttl, bandwidth

    def _require_open(
        self, scope: ReservationAccessScope, spec: AccessGrantSpec, actor: str, now: object
    ) -> None:
        def deny(code: str, message: str) -> AccessDeniedError:
            self._audit.emit(
                actor=actor,
                action="access.grant.issue",
                subject_type="reservation",
                subject_id=scope.reservation_id,
                tenant=scope.tenant,
                correlation_id=scope.correlation_id,
                outcome=AuditOutcome.DENIED,
                details={"identity": spec.principal, "error_code": code},
            )
            return AccessDeniedError(message, code=code)

        quarantine = self._store.get_quarantine(scope.reservation_id)
        if quarantine is not None and quarantine.active:
            raise deny(RESERVATION_QUARANTINED, "the reservation's access is quarantined")
        if not scope.approved or not scope.window.contains(now):  # type: ignore[arg-type]
            raise deny(RESERVATION_NOT_ACTIVE, "the reservation is not approved and active")
        if spec not in scope.requested_grants:
            raise deny(GRANT_NOT_REQUESTED, "the reservation did not request this grant")
        if spec.kind is not AccessKind.USER_VPN or spec.protocol is None:
            raise deny("unsupported_access_kind", "only user VPN grants are issued here")

    def _ttl(self, ttl_seconds: int | None) -> int:
        ttl = ttl_seconds if ttl_seconds is not None else self._policy.default_ttl_seconds
        if not 60 <= ttl <= self._policy.max_ttl_seconds:
            raise RoutePolicyViolation(
                "grant lifetime is outside the policy limits",
                code="grant_ttl_invalid",
                details={"max_ttl_seconds": self._policy.max_ttl_seconds},
            )
        return ttl

    def _allocate_address(self, scope: ReservationAccessScope) -> str:
        pool = ipaddress.ip_network(scope.client_pool)
        used = {
            g.client_address
            for g in self._store.grants_for(scope.reservation_id)
            if g.status is GrantStatus.ACTIVE
        }
        for host in pool.hosts():
            candidate = f"{host}/{host.max_prefixlen}"
            if candidate not in used:
                return candidate
        raise ConflictError("the client address pool is exhausted", code="client_pool_exhausted")

    def _require_unshared(self, key_id: str, *refs: str | None) -> None:
        wanted = {r for r in refs if r}
        for grant in (
            g for res in self._store.reservations_with_grants() for g in self._store.grants_for(res)
        ):
            held = {grant.private_key_ref, grant.psk_ref, grant.cert_ref} - {None}
            if grant.key_id == key_id or held & wanted:
                raise AccessInvariantError(
                    "the key provider returned key references already held by another grant",
                    code="shared_key_reference",
                )

    # -- reading --------------------------------------------------------------------

    def get_grant(self, grant_id: str) -> AccessGrant:
        return self._store.get_grant(grant_id)

    def grants(self, reservation_id: str) -> tuple[AccessGrant, ...]:
        return self._store.grants_for(reservation_id)

    def active_grants(self, reservation_id: str) -> tuple[AccessGrant, ...]:
        now = self._clock.now()
        return tuple(g for g in self._store.grants_for(reservation_id) if g.is_active_at(now))

    def active_sessions(self, reservation_id: str) -> tuple[AccessSession, ...]:
        active = {g.id for g in self.active_grants(reservation_id)}
        return tuple(
            s
            for s in self._store.sessions_for(reservation_id)
            if s.is_open and s.grant_id in active
        )

    def render_config(self, grant_id: str, *, actor: str) -> RenderedConfig:
        """Client config and gateway peer stanza; only for a grant active right now."""
        actor = check_actor(actor)
        grant = self._store.get_grant(grant_id)
        if not grant.is_active_at(self._clock.now()):
            raise GrantNotActiveError(
                "the grant is expired or revoked and cannot be rendered",
                details={"grant_id": grant.id, "status": grant.status.value},
            )
        backend = self._backends[grant.protocol]
        client = backend.render_client(grant, self._gateway)
        server = backend.render_server(grant, self._gateway)
        rendered = RenderedConfig(
            grant_id=grant.id,
            protocol=grant.protocol,
            filename=backend.filename(grant),
            client_text=client,
            server_text=server,
            routes=grant.route_prefixes,
            content_hash=canonical_hash({"client": client, "server": server}),
        )
        self._emit(
            grant,
            actor,
            "access.config.render",
            {"protocol": grant.protocol.value, "content_hash": rendered.content_hash},
        )
        return rendered

    # -- sessions -------------------------------------------------------------------

    def start_session(
        self, grant_id: str, *, peer_address: str, mfa_verified: bool
    ) -> AccessSession:
        """Record a login and open a session; refused for an inactive grant, a quarantined
        reservation, or (policy) a login without MFA."""
        peer = ipaddress.ip_address(peer_address) if _is_ip(peer_address) else None
        if (
            peer is None
            or peer.is_unspecified
            or peer.is_loopback
            or peer.is_multicast
            or peer.is_reserved
            or peer.is_link_local
            or (peer.version == 6 and peer.ipv4_mapped is not None)
        ):
            raise DomainValidationError(
                "peer_address must be a usable unicast address", code="invalid_peer_address"
            )
        with self._lock:
            grant = self._store.get_grant(grant_id)
            now = self._clock.now()
            quarantine = self._store.get_quarantine(grant.reservation_id)
            problem: tuple[str, str] | None = None
            if quarantine is not None and quarantine.active:
                problem = (RESERVATION_QUARANTINED, "the reservation's access is quarantined")
            elif not grant.is_active_at(now):
                problem = ("grant_not_active", "the grant is expired or revoked")
            elif self._policy.require_mfa and not mfa_verified:
                problem = (MFA_REQUIRED, "multi-factor authentication is required")
            if problem is not None:
                self._emit(
                    grant,
                    grant.identity,
                    "access.login",
                    {"error_code": problem[0]},
                    outcome=AuditOutcome.DENIED,
                )
                raise AccessDeniedError(problem[1], code=problem[0])
            session = AccessSession(
                id=self._ids.new_id(IdPrefix.ACCESS_SESSION),
                grant_id=grant.id,
                reservation_id=grant.reservation_id,
                tenant=grant.tenant,
                correlation_id=grant.correlation_id,
                identity=grant.identity,
                peer_address=peer_address,
                mfa_verified=mfa_verified,
                started_at=now,
            )
            self._store.put_session(session)
            self._emit(grant, grant.identity, "access.login", {"mfa_verified": mfa_verified})
            self._emit(grant, grant.identity, "access.session.start", {"session_id": session.id})
            return session

    def end_session(
        self, session_id: str, *, actor: str, reason: str = "client disconnect"
    ) -> AccessSession:
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            return self._end_session(self._store.get_session(session_id), actor, reason)

    def _end_session(self, session: AccessSession, actor: str, reason: str) -> AccessSession:
        if not session.is_open:
            return session
        ended = session.evolve(ended_at=self._clock.now(), end_reason=reason)
        self._store.put_session(ended)
        self._audit.emit(
            actor=actor,
            action="access.session.end",
            subject_type="access_session",
            subject_id=ended.id,
            tenant=ended.tenant,
            correlation_id=ended.correlation_id,
            details={"grant_id": ended.grant_id, "reason": reason},
        )
        return ended

    def _end_sessions_of(self, grant: AccessGrant, actor: str, reason: str) -> list[str]:
        ended = []
        for s in self._store.sessions_for(grant.reservation_id):
            if s.grant_id == grant.id and s.is_open:
                self._end_session(s, actor, reason)
                ended.append(s.id)
        return ended

    # -- ending grants --------------------------------------------------------------

    def revoke_grant(self, grant_id: str, *, actor: str, reason: str) -> AccessGrant:
        """Disconnect, mark revoked, then revoke and destroy the credentials."""
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            grant = self._store.get_grant(grant_id)
            if grant.status is GrantStatus.ACTIVE:
                self._end_sessions_of(grant, actor, "grant revoked")
                grant = grant.evolve(
                    status=GrantStatus.REVOKED, revoked_at=self._clock.now(), end_reason=reason
                )
                self._store.update_grant(grant)
                self._emit(
                    grant,
                    actor,
                    "access.grant.revoke",
                    {"reason": reason, "routes_withdrawn": True},
                )
            return self._finish_credentials(grant, actor)

    def _ensure_peer(self, grant: AccessGrant, actor: str) -> None:
        assert self._peers is not None
        try:
            self._peers.ensure(grant)
        except Exception as exc:
            self._emit(
                grant,
                actor,
                "access.grant.issue",
                {"error_code": "gateway_peer_failed", "exception": type(exc).__name__},
                outcome=AuditOutcome.FAILURE,
            )
            raise GatewayPeerFailed(
                "the gateway could not hold the peer for this grant; no grant was issued",
                details={"cause": getattr(exc, "code", type(exc).__name__)},
            ) from exc

    def _drop_peer(self, grant: AccessGrant) -> str | None:
        """Remove a peer added for a grant that was not stored; the failure, if any, is
        returned (as a type name) for the caller to attach to the error it propagates."""
        assert self._peers is not None
        try:
            self._peers.remove(grant)
        except Exception as exc:
            return type(exc).__name__
        return None

    def _finish_credentials(self, grant: AccessGrant, actor: str) -> AccessGrant:
        if grant.credentials_revoked:
            return grant
        if self._peers is not None:  # the peer goes first, then the keys (invariant 7)
            try:
                self._peers.remove(grant)
            except Exception as exc:
                self._emit(
                    grant,
                    actor,
                    "access.grant.revoke",
                    {"error_code": "gateway_peer_failed", "exception": type(exc).__name__},
                    outcome=AuditOutcome.FAILURE,
                )
                raise GatewayPeerFailed(
                    "the grant is revoked but the gateway could not drop its peer; retry",
                    details={
                        "grant_id": grant.id,
                        "cause": getattr(exc, "code", type(exc).__name__),
                    },
                ) from exc
        try:
            self._keys.revoke(grant.key_id)
            self._keys.destroy(grant.key_id)
        except Exception as exc:
            self._emit(
                grant,
                actor,
                "access.grant.revoke",
                {"error_code": "credential_revocation_failed", "exception": type(exc).__name__},
                outcome=AuditOutcome.FAILURE,
            )
            raise CredentialRevocationFailed(
                "the grant is revoked but its credentials could not be revoked; retry",
                details={"grant_id": grant.id},
            ) from exc
        done = grant.evolve(credentials_revoked=True)
        self._store.update_grant(done)
        return done

    def _expire(self, grant: AccessGrant, *, actor: str) -> AccessGrant:
        self._end_sessions_of(grant, actor, "grant expired")
        grant = grant.evolve(
            status=GrantStatus.EXPIRED, revoked_at=self._clock.now(), end_reason="expired"
        )
        self._store.update_grant(grant)
        self._emit(
            grant, actor, "access.grant.expire", {"expires_at": grant.expires_at.isoformat()}
        )
        return self._finish_credentials(grant, actor)

    def sweep_expired(self, reservation_id: str | None = None) -> tuple[AccessGrant, ...]:
        """Expire (and revoke credentials of) every grant past its expiry.

        Attempts every due grant even if one peer or credential removal fails, then raises
        ``CredentialRevocationFailed`` listing any grants that still need retry."""
        out: list[AccessGrant] = []
        failed: list[str] = []
        with self._lock:
            now = self._clock.now()
            reservations = (
                (reservation_id,) if reservation_id else self._store.reservations_with_grants()
            )
            for res in reservations:
                for g in self._store.grants_for(res):
                    if g.status is GrantStatus.ACTIVE and g.expires_at <= now:
                        try:
                            out.append(self._expire(g, actor=SYSTEM_ACTOR))
                        except CredentialRevocationFailed:
                            failed.append(g.id)
                    elif g.status is GrantStatus.EXPIRED and not g.credentials_revoked:
                        try:
                            out.append(self._finish_credentials(g, SYSTEM_ACTOR))
                        except CredentialRevocationFailed:
                            failed.append(g.id)
        if failed:
            raise CredentialRevocationFailed(
                "some expired grant credentials could not be revoked; retry",
                details={"grant_ids": failed},
            )
        return tuple(out)

    # -- emergency ------------------------------------------------------------------

    def emergency_disconnect(
        self,
        reservation_id: str,
        *,
        correlation_id: str,
        actor: str,
        reason: str,
        quarantine: bool = True,
        tenant: str,
    ) -> EmergencyDisconnectResult:
        """Quarantine, then disconnect and revoke everything of the reservation. Evidence,
        compute and audit are not touched. Repeating it is a no-op. ``tenant`` is required
        (T34): it stamps the quarantine record and audit event, and a reservation that already
        has grants must belong to it, otherwise the call is refused as not found (fail
        closed: a cross-tenant call neither quarantines nor revokes anything)."""
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            grants = self._store.grants_for(reservation_id)
            if grants and any(g.tenant != tenant for g in grants):
                raise NotFoundError("reservation not found", code="reservation_not_found")
            record = self._store.get_quarantine(reservation_id)
            if quarantine and (record is None or not record.active):
                record = QuarantineRecord(
                    reservation_id=reservation_id,
                    tenant=tenant,
                    correlation_id=correlation_id,
                    actor=actor,
                    reason=reason,
                    quarantined_at=self._clock.now(),
                )
                self._store.set_quarantine(record)
            revoked: list[str] = []
            ended: list[str] = []
            failures: list[str] = []
            for grant in grants:
                if grant.status is not GrantStatus.ACTIVE and grant.credentials_revoked:
                    continue
                if grant.status is GrantStatus.ACTIVE:
                    ended += self._end_sessions_of(grant, actor, "emergency disconnect")
                    grant = grant.evolve(
                        status=GrantStatus.REVOKED,
                        revoked_at=self._clock.now(),
                        end_reason="emergency disconnect",
                    )
                    self._store.update_grant(grant)
                    revoked.append(grant.id)
                try:
                    self._finish_credentials(grant, actor)
                except CredentialRevocationFailed:
                    failures.append(grant.id)
            self._audit.emit(
                actor=actor,
                action="access.emergency.disconnect",
                subject_type="reservation",
                subject_id=reservation_id,
                tenant=tenant,
                correlation_id=correlation_id,
                outcome=AuditOutcome.FAILURE if failures else AuditOutcome.SUCCESS,
                details={
                    "reason": reason,
                    "revoked_grants": revoked,
                    "ended_sessions": ended,
                    "quarantined": bool(record and record.active),
                    "revocation_failures": failures,
                },
            )
            return EmergencyDisconnectResult(
                reservation_id=reservation_id,
                revoked_grants=tuple(revoked),
                ended_sessions=tuple(ended),
                quarantine=record,
                failures=tuple(failures),
            )

    def quarantine_of(self, reservation_id: str) -> QuarantineRecord | None:
        record = self._store.get_quarantine(reservation_id)
        return record if record is not None and record.active else None

    def lift_quarantine(self, reservation_id: str, *, actor: str, reason: str) -> QuarantineRecord:
        """Allow new grants again (after the lab is rebuilt or restored)."""
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            record = self._store.get_quarantine(reservation_id)
            if record is None or not record.active:
                raise ConflictError("the reservation is not quarantined", code="not_quarantined")
            lifted = record.evolve(lifted_at=self._clock.now(), lifted_by=actor, lift_reason=reason)
            self._store.set_quarantine(lifted)
            self._audit.emit(
                actor=actor,
                action="access.quarantine.lift",
                subject_type="reservation",
                subject_id=reservation_id,
                tenant=record.tenant,
                correlation_id=record.correlation_id,
                details={"reason": reason},
            )
            return lifted

    def revoke_reservation(
        self, reservation_id: str, *, correlation_id: str, actor: str
    ) -> tuple[str, ...]:
        """Closeout: revoke every live grant of the reservation; return their IDs. Raises
        ``CredentialRevocationFailed`` after revoking all if any credential step failed."""
        actor = check_actor(actor)
        with self._lock:
            ids: list[str] = []
            failed: list[str] = []
            for g in self._store.grants_for(reservation_id):
                if g.status is GrantStatus.ACTIVE or not g.credentials_revoked:
                    try:
                        self.revoke_grant(g.id, actor=actor, reason="reservation closeout")
                    except CredentialRevocationFailed:
                        failed.append(g.id)
                    ids.append(g.id)
            if failed:
                raise CredentialRevocationFailed(
                    "some credentials could not be revoked; retry",
                    details={"grant_ids": failed, "correlation_id": correlation_id},
                )
            return tuple(sorted(ids))

    # -- internals ------------------------------------------------------------------

    def _emit(
        self,
        grant: AccessGrant,
        actor: str,
        action: str,
        details: dict[str, object],
        *,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="access_grant",
            subject_id=grant.id,
            tenant=grant.tenant,
            correlation_id=grant.correlation_id,
            outcome=outcome,
            details={"reservation_id": grant.reservation_id, **details},
        )

    def _violation(
        self,
        scope: ReservationAccessScope,
        identity: str,
        actor: str,
        violations: Sequence[RouteViolation],
    ) -> None:
        self._audit.emit(
            actor=actor,
            action="access.violation",
            subject_type="reservation",
            subject_id=scope.reservation_id,
            tenant=scope.tenant,
            correlation_id=scope.correlation_id,
            outcome=AuditOutcome.DENIED,
            details={
                "identity": identity,
                "violations": [f"{v.code} {v.prefix}" for v in violations],
            },
        )
