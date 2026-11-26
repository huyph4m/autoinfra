"""Site-to-site tunnel lifecycle (plan §8.2, §10.5).

``create_tunnel`` validates the route matrix (every finding rejects), then provisions a
per-POC tenant VRF, key material, the peer and a default-deny firewall built from the
matrix; no route is advertised yet. ``validate_tunnel`` checks health, selectors,
source-address validation, MTU and firewall, advertises the approved routes and probes
that the remote reaches only them; an unapproved reachable path withdraws the routes and
suspends the tunnel. ``teardown`` runs the mandated order and writes a hashed record:

1. withdraw routes  2. revoke credentials  3. remove keys  4. remove firewall rules (and
the VRF)  5. verify no path remains.

It fails closed. If route withdrawal fails, credentials are still revoked and keys removed
(cutting the tunnel), but the firewall rules are *kept* (they are the remaining protection
while a route might still exist), the record is marked incomplete and the tunnel stays
``teardown_incomplete`` until a retry succeeds.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from cyberrange.access._audit import Auditor, check_actor, check_reason
from cyberrange.access.dataplane import DEFAULT_DENY_ID, TunnelBackend, rules_for
from cyberrange.access.errors import (
    RESERVATION_NOT_ACTIVE,
    RESERVATION_QUARANTINED,
    STOP_NOT_AUTHORISED,
    AccessDeniedError,
    AccessError,
)
from cyberrange.access.keys import KeyProvider
from cyberrange.access.matrix import MatrixContext, RouteMatrix, validate_route_matrix
from cyberrange.access.models import ReservationAccessScope
from cyberrange.access.route_policy import AccessPolicy
from cyberrange.access.store import AccessStore
from cyberrange.access.tunnel_models import (
    TEARDOWN_ORDER,
    StepStatus,
    TeardownRecord,
    TeardownStep,
    TeardownStepName,
    Tunnel,
    TunnelState,
)
from cyberrange.domain import (
    AuditOutcome,
    AuditSink,
    Clock,
    DomainModel,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    canonical_hash,
)

SYSTEM_ACTOR = "access-service"


class ValidationCheck(DomainModel):
    name: str
    passed: bool
    detail: str = ""


class TunnelValidationReport(DomainModel):
    tunnel_id: str
    checks: tuple[ValidationCheck, ...]
    activated: bool

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


class SiteToSiteService:
    def __init__(
        self,
        *,
        store: AccessStore,
        keys: KeyProvider,
        backend: TunnelBackend,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        policy: AccessPolicy | None = None,
    ) -> None:
        self._store, self._keys, self._backend = store, keys, backend
        self._clock, self._ids = clock, ids
        self._audit = Auditor(audit, clock, ids)
        self._policy = policy or AccessPolicy()
        self._lock = threading.RLock()

    # -- creation -------------------------------------------------------------------

    def create_tunnel(
        self,
        scope: ReservationAccessScope,
        matrix: RouteMatrix,
        *,
        actor: str,
        peer_public_key: str | None = None,
    ) -> Tunnel:
        """Validate the matrix and provision the tunnel (idempotent per reservation+POC)."""
        actor = check_actor(actor)
        with self._lock:
            now = self._clock.now()
            existing = self._store.find_tunnel(scope.reservation_id, matrix.poc_id)
            if existing is not None:
                if existing.matrix_hash != matrix.compute_hash():
                    raise IdempotencyConflictError(
                        "this POC already has a tunnel with a different route matrix",
                        code="tunnel_conflict",
                        details={"tunnel_id": existing.id},
                    )
                return existing
            quarantine = self._store.get_quarantine(scope.reservation_id)
            code = None
            if quarantine is not None and quarantine.active:
                code = RESERVATION_QUARANTINED
            elif not scope.approved or not scope.window.contains(now):
                code = RESERVATION_NOT_ACTIVE
            if code is not None:
                self._emit_res(
                    scope,
                    actor,
                    "access.tunnel.create",
                    AuditOutcome.DENIED,
                    {"poc_id": matrix.poc_id, "error_code": code},
                )
                raise AccessDeniedError("the reservation cannot take a tunnel now", code=code)
            result = validate_route_matrix(
                matrix, MatrixContext.from_scope(scope), self._policy, now=now
            )
            if not result.ok:
                self._emit_res(
                    scope,
                    actor,
                    "access.violation",
                    AuditOutcome.DENIED,
                    {"poc_id": matrix.poc_id, "findings": list(result.codes)},
                )
                result.require()
            assert matrix.expires_at is not None
            tunnel = Tunnel(
                id=self._ids.new_id(IdPrefix.TUNNEL),
                poc_id=matrix.poc_id,
                reservation_id=scope.reservation_id,
                tenant=scope.tenant,
                correlation_id=scope.correlation_id,
                vrf=f"vrf-{matrix.poc_id}",
                protocol=matrix.protocol,
                matrix=matrix,
                matrix_hash=matrix.compute_hash(),
                peer_public_key=peer_public_key,
                created_at=now,
                expires_at=matrix.expires_at,
            )
            self._store.create_tunnel(tunnel)
            try:
                tunnel = self._provision(tunnel, actor)
            except Exception as exc:
                self._emit(
                    tunnel,
                    actor,
                    "access.tunnel.create",
                    AuditOutcome.FAILURE,
                    {"exception": type(exc).__name__},
                )
                self._teardown(tunnel.id, SYSTEM_ACTOR, "provisioning failed")
                raise AccessError(
                    "tunnel provisioning failed and was rolled back",
                    code="tunnel_provision_failed",
                    details={"tunnel_id": tunnel.id},
                ) from exc
            self._emit(
                tunnel,
                actor,
                "access.tunnel.create",
                AuditOutcome.SUCCESS,
                {
                    "poc_id": tunnel.poc_id,
                    "vrf": tunnel.vrf,
                    "matrix_hash": tunnel.matrix_hash,
                    "expires_at": tunnel.expires_at.isoformat(),
                },
            )
            return tunnel

    def _provision(self, tunnel: Tunnel, actor: str) -> Tunnel:
        self._backend.create_vrf(tunnel.id, tunnel.vrf)
        material = self._keys.issue(
            purpose="site_to_site",
            owner=tunnel.poc_id,
            reservation_id=tunnel.reservation_id,
            protocol=tunnel.protocol,
            expires_at=tunnel.expires_at,
        )
        tunnel = tunnel.evolve(key_id=material.key_id)
        self._store.update_tunnel(tunnel)
        self._backend.install_peer(
            tunnel.id, key_id=material.key_id, peer_public_key=tunnel.peer_public_key
        )
        rules = rules_for(tunnel.matrix)
        self._backend.install_firewall_rules(tunnel.id, rules)
        tunnel = tunnel.transition(
            TunnelState.PROVISIONED,
            at=self._clock.now(),
            actor=actor,
            reason="provisioned",
            firewall_rule_ids=tuple(r.id for r in rules),
        )
        self._store.update_tunnel(tunnel)
        return tunnel

    # -- validation and activation ------------------------------------------------------

    def validate_tunnel(self, tunnel_id: str, *, actor: str) -> TunnelValidationReport:
        actor = check_actor(actor)
        with self._lock:
            tunnel = self._store.get_tunnel(tunnel_id)
            now = self._clock.now()
            if not tunnel.matrix.window.contains(now) or now >= tunnel.expires_at:
                raise AccessDeniedError(
                    "the tunnel may only be activated inside its maintenance window",
                    code="outside_window",
                )
            tunnel = tunnel.transition(
                TunnelState.VALIDATING, at=now, actor=actor, reason="validating"
            )
            self._store.update_tunnel(tunnel)
            m, b, tid = tunnel.matrix, self._backend, tunnel.id
            expected = tuple(r.id for r in rules_for(m))
            rules = b.firewall_rules(tid)
            checks = [
                ValidationCheck(name="tunnel_health", passed=b.probe_health(tid)),
                ValidationCheck(
                    name="source_address_validation", passed=b.source_validation_enabled(tid)
                ),
                ValidationCheck(
                    name="mtu",
                    passed=b.measure_mtu(tid) >= m.mtu,
                    detail=f"measured {b.measure_mtu(tid)} needs {m.mtu}",
                ),
                ValidationCheck(
                    name="firewall_policy",
                    passed=tuple(r.id for r in rules) == expected
                    and bool(rules)
                    and rules[-1].id == DEFAULT_DENY_ID,
                ),
                ValidationCheck(
                    name="no_routes_before_validation",
                    passed=not b.advertised_routes(tid),
                ),
            ]
            if not all(c.passed for c in checks):
                self._store.update_tunnel(
                    tunnel.transition(
                        TunnelState.PROVISIONED, at=now, actor=actor, reason="validation failed"
                    )
                )
                self._emit(
                    tunnel,
                    actor,
                    "access.tunnel.validate",
                    AuditOutcome.FAILURE,
                    {"failed": [c.name for c in checks if not c.passed]},
                )
                return TunnelValidationReport(tunnel_id=tid, checks=tuple(checks), activated=False)
            try:
                for prefix in m.destination_prefixes:
                    b.announce_route(tid, prefix)
                reachable = set(b.reachable_prefixes(tid))
            except Exception:
                self._withdraw_all(tunnel)
                raise
            approved = set(m.destination_prefixes)
            extra = sorted(reachable - approved)
            if extra:
                self._withdraw_all(tunnel)
                checks.append(
                    ValidationCheck(
                        name="only_approved_paths", passed=False, detail=",".join(extra)
                    )
                )
                self._store.update_tunnel(
                    tunnel.transition(
                        TunnelState.SUSPENDED,
                        at=now,
                        actor=actor,
                        reason="unapproved path found",
                        advertised_routes=(),
                    )
                )
                self._emit(
                    tunnel,
                    actor,
                    "access.violation",
                    AuditOutcome.DENIED,
                    {"unapproved_paths": extra, "routes_withdrawn": True},
                )
                return TunnelValidationReport(tunnel_id=tid, checks=tuple(checks), activated=False)
            checks.append(ValidationCheck(name="only_approved_paths", passed=True))
            tunnel = tunnel.transition(
                TunnelState.ACTIVE,
                at=now,
                actor=actor,
                reason="validated",
                advertised_routes=tuple(sorted(approved)),
                activated_at=now,
            )
            self._store.update_tunnel(tunnel)
            self._emit(
                tunnel,
                actor,
                "access.tunnel.activate",
                AuditOutcome.SUCCESS,
                {"routes": list(tunnel.advertised_routes)},
            )
            return TunnelValidationReport(tunnel_id=tid, checks=tuple(checks), activated=True)

    def _withdraw_all(self, tunnel: Tunnel) -> None:
        for prefix in self._backend.advertised_routes(tunnel.id):
            self._backend.withdraw_route(tunnel.id, prefix)

    # -- suspend / stop ---------------------------------------------------------------

    def suspend_tunnel(self, tunnel_id: str, *, actor: str, reason: str) -> Tunnel:
        """Withdraw the routes and pause (violation response). Credentials stay."""
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            tunnel = self._store.get_tunnel(tunnel_id)
            self._withdraw_all(tunnel)  # a failure propagates: the tunnel stays as it is
            tunnel = tunnel.transition(
                TunnelState.SUSPENDED,
                at=self._clock.now(),
                actor=actor,
                reason=reason,
                advertised_routes=(),
            )
            self._store.update_tunnel(tunnel)
            self._emit(
                tunnel, actor, "access.tunnel.suspend", AuditOutcome.SUCCESS, {"reason": reason}
            )
            return tunnel

    def report_violation(self, tunnel_id: str, *, kind: str, actor: str) -> Tunnel:
        """Record an out-of-scope observation and suspend (routes withdrawn first)."""
        actor, kind = check_actor(actor), check_reason(kind)
        with self._lock:
            tunnel = self._store.get_tunnel(tunnel_id)
            self._emit(tunnel, actor, "access.violation", AuditOutcome.DENIED, {"kind": kind})
            return self.suspend_tunnel(tunnel_id, actor=actor, reason=f"violation {kind}")

    def request_stop(self, tunnel_id: str, *, actor: str, reason: str) -> TeardownRecord:
        """Emergency stop by a named stop authority of the matrix; tears the tunnel down."""
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            tunnel = self._store.get_tunnel(tunnel_id)
            if actor not in tunnel.matrix.stop_authority:
                self._emit(
                    tunnel,
                    actor,
                    "access.tunnel.stop",
                    AuditOutcome.DENIED,
                    {"error_code": STOP_NOT_AUTHORISED},
                )
                raise AccessDeniedError(
                    "the actor is not a stop authority of this route matrix",
                    code=STOP_NOT_AUTHORISED,
                )
            return self._teardown(tunnel_id, actor, reason)

    def sweep_expired(self) -> tuple[TeardownRecord, ...]:
        """Tear down every tunnel past its expiry."""
        with self._lock:
            now = self._clock.now()
            out = []
            for res in self._reservations():
                for t in self._store.tunnels_for(res):
                    if not t.terminal and t.expires_at <= now:
                        out.append(self._teardown(t.id, SYSTEM_ACTOR, "tunnel expired"))
            return tuple(out)

    def _reservations(self) -> tuple[str, ...]:
        return self._store.reservations_with_tunnels()

    # -- teardown ---------------------------------------------------------------------

    def teardown(self, tunnel_id: str, *, actor: str, reason: str) -> TeardownRecord:
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            return self._teardown(tunnel_id, actor, reason)

    def teardown_reservation(
        self, reservation_id: str, *, actor: str, reason: str = "reservation closeout"
    ) -> tuple[TeardownRecord, ...]:
        actor, reason = check_actor(actor), check_reason(reason)
        with self._lock:
            return tuple(
                self._teardown(t.id, actor, reason)
                for t in self._store.tunnels_for(reservation_id)
                if not t.terminal
            )

    def get_tunnel(self, tunnel_id: str) -> Tunnel:
        return self._store.get_tunnel(tunnel_id)

    def teardown_records(self, tunnel_id: str) -> tuple[TeardownRecord, ...]:
        return self._store.teardown_records(tunnel_id)

    def _teardown(self, tunnel_id: str, actor: str, reason: str) -> TeardownRecord:
        tunnel = self._store.get_tunnel(tunnel_id)
        previous = self._store.teardown_records(tunnel_id)
        if tunnel.state is TunnelState.CLOSED:
            return previous[-1]
        started = self._clock.now()
        snapshot = canonical_hash(
            {
                "tunnel": tunnel.compute_hash(),
                "backend_routes": list(self._backend.advertised_routes(tunnel.id)),
            }
        )
        if tunnel.state is not TunnelState.TEARING_DOWN:  # else: resume after a crash
            tunnel = tunnel.transition(
                TunnelState.TEARING_DOWN, at=started, actor=actor, reason=reason
            )
            self._store.update_tunnel(tunnel)
        steps: list[TeardownStep] = []
        errors: dict[TeardownStepName, bool] = {}

        def run(name: TeardownStepName, action: Callable[[], None]) -> bool:
            try:
                action()
            except Exception:
                steps.append(self._step(name, StepStatus.FAILED, "step_error"))
                errors[name] = True
                return False
            steps.append(self._step(name, StepStatus.OK))
            return True

        tid, b = tunnel.id, self._backend

        def withdraw() -> None:
            failed = None
            for prefix in sorted({*tunnel.advertised_routes, *b.advertised_routes(tid)}):
                try:
                    b.withdraw_route(tid, prefix)
                except Exception as exc:
                    failed = exc
            if failed is not None:
                raise failed

        routes_ok = run(TeardownStepName.WITHDRAW_ROUTES, withdraw)
        key_id = tunnel.key_id
        run(TeardownStepName.REVOKE_CREDENTIALS, lambda: key_id and self._keys.revoke(key_id))

        def remove_keys() -> None:
            b.remove_peer(tid)
            if key_id:
                self._keys.destroy(key_id)

        run(TeardownStepName.REMOVE_KEYS, remove_keys)
        if routes_ok:

            def remove_rules() -> None:
                b.remove_firewall_rules(tid)
                b.delete_vrf(tid)

            run(TeardownStepName.REMOVE_FIREWALL_RULES, remove_rules)
        else:
            steps.append(
                self._step(
                    TeardownStepName.REMOVE_FIREWALL_RULES,
                    StepStatus.SKIPPED,
                    "route_withdrawal_failed",
                )
            )
        residual: list[str] = []

        def verify() -> None:
            residual.extend(b.remaining_paths(tid))
            if key_id and self._keys.exists(key_id):
                residual.append(f"key:{key_id}")
            if residual:
                raise AccessError("a path remains", code="residual_path")

        try:
            verify()
            steps.append(self._step(TeardownStepName.VERIFY_NO_PATH, StepStatus.OK))
        except Exception:
            if not residual:  # the verification itself failed: nothing proves absence
                residual.append("verification_failed")
            steps.append(
                self._step(
                    TeardownStepName.VERIFY_NO_PATH, StepStatus.FAILED, "residual_path_present"
                )
            )
        complete = all(s.status is StepStatus.OK for s in steps) and not residual
        record = TeardownRecord(
            id=self._ids.new_id(IdPrefix.TEARDOWN_RECORD),
            tunnel_id=tunnel.id,
            poc_id=tunnel.poc_id,
            reservation_id=tunnel.reservation_id,
            tenant=tunnel.tenant,
            correlation_id=tunnel.correlation_id,
            matrix_hash=tunnel.matrix_hash,
            final_state_hash=snapshot,
            attempt=len(previous) + 1,
            actor=actor,
            reason=reason,
            started_at=started,
            finished_at=self._clock.now(),
            steps=tuple(steps),
            complete=complete,
            residual_paths=tuple(sorted(residual)),
            operator_action=None
            if complete
            else "retry the teardown and remove the residual paths",
        ).seal()
        self._store.add_teardown_record(record)
        now = self._clock.now()
        if complete:
            tunnel = tunnel.transition(
                TunnelState.CLOSED,
                at=now,
                actor=actor,
                reason="teardown complete",
                advertised_routes=(),
                closed_at=now,
            )
        else:
            tunnel = tunnel.transition(
                TunnelState.TEARDOWN_INCOMPLETE,
                at=now,
                actor=actor,
                reason="teardown incomplete",
                advertised_routes=tuple(b.advertised_routes(tid)),
            )
        self._store.update_tunnel(tunnel)
        self._emit(
            tunnel,
            actor,
            "access.tunnel.teardown",
            AuditOutcome.SUCCESS if complete else AuditOutcome.FAILURE,
            {
                "record_id": record.id,
                "record_hash": record.record_hash,
                "complete": complete,
                "phases": [f"{s.name.value}:{s.status.value}" for s in record.steps],
                "residual_paths": list(record.residual_paths),
            },
        )
        return record

    def _step(
        self, name: TeardownStepName, status: StepStatus, detail: str = "done"
    ) -> TeardownStep:
        assert name in TEARDOWN_ORDER
        return TeardownStep(name=name, status=status, detail=detail, at=self._clock.now())

    # -- audit ------------------------------------------------------------------------

    def _emit(
        self,
        tunnel: Tunnel,
        actor: str,
        action: str,
        outcome: AuditOutcome,
        details: dict[str, object],
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="tunnel",
            subject_id=tunnel.id,
            tenant=tunnel.tenant,
            correlation_id=tunnel.correlation_id,
            outcome=outcome,
            details={"reservation_id": tunnel.reservation_id, **details},
        )

    def _emit_res(
        self,
        scope: ReservationAccessScope,
        actor: str,
        action: str,
        outcome: AuditOutcome,
        details: dict[str, object],
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="reservation",
            subject_id=scope.reservation_id,
            tenant=scope.tenant,
            correlation_id=scope.correlation_id,
            outcome=outcome,
            details=details,
        )
