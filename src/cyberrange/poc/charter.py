"""Charter service: create, submit, approve and bind a POC charter (plan §10.4 step 1, §11).

Approval goes through the T03 :class:`~cyberrange.policy.ApprovalService`, bound to the
charter's content hash. The required approvers are always the security approver and the
network approver (plan §11 live-fire row: "POC charter, security/network approval"), which
are also the live-fire safety class's approvers, so a live-fire charter's approvals satisfy
that class's rule for the charter hash. Approval is never cached: :meth:`CharterService.decision`
re-evaluates the stored request against the charter's current hash, so a rejected, revoked,
expired or changed charter stops being approved at once (invariant 1).

Every state-changing method emits an audit event with the charter's correlation ID.
"""

from __future__ import annotations

import threading
from typing import Any

from cyberrange.domain import (
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    IdempotencyKey,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    Principal,
    PrincipalKind,
    Role,
    SafetyClass,
    canonical_hash,
)
from cyberrange.poc._audit import Auditor, check_reason
from cyberrange.poc.errors import (
    CharterConflictError,
    CharterNotApprovedError,
    CharterNotFoundError,
)
from cyberrange.poc.models import PocCharter
from cyberrange.poc.records import CharterRecord, ReservationBinding
from cyberrange.poc.store import PocStore
from cyberrange.policy import (
    Action,
    Approval,
    ApprovalService,
    PolicyDecision,
    PolicyEngine,
    ResourceContext,
    SafetyContext,
)

K_CHARTER = "charter"
K_BINDING = "binding"
SUBJECT_TYPE = "poc_charter"
CHARTER_APPROVER_ROLES: tuple[Role, ...] = (Role.NETWORK_APPROVER, Role.SECURITY_APPROVER)
_SERVICE = "poc-service"


def service_principal(tenant: str) -> Principal:
    """The internal principal used to read approval state (never to give approvals)."""
    return Principal(
        id=_SERVICE, tenant=tenant, kind=PrincipalKind.SERVICE, roles=(Role.RANGE_OPERATOR,)
    )


class CharterService:
    """Creates, submits, approves, revokes and binds charters."""

    def __init__(
        self,
        *,
        store: PocStore,
        policy: PolicyEngine,
        approvals: ApprovalService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._store = store
        self._policy = policy
        self._approvals = approvals
        self._clock = clock
        self._ids = ids
        self._audit = Auditor(audit, clock, ids)
        self._lock = threading.RLock()

    # -- creation ------------------------------------------------------------------

    def new_charter_id(self) -> str:
        """A fresh ``poc_`` ID for a charter being drafted."""
        return self._ids.new_id(IdPrefix.POC)

    def create(
        self, charter: PocCharter, *, principal: Principal, idempotency_key: IdempotencyKey
    ) -> CharterRecord:
        """Store a charter (idempotently per tenant and key). Needs ``poc.charter_create``.

        The same key with the same content returns the stored record; with different
        content it is a conflict. A charter is immutable: to change one, create another.
        """
        digest = charter.compute_hash()
        resource = ResourceContext(
            tenant=charter.tenant, resource_type="poc_charter", resource_id=charter.id
        )
        decision = self._policy.authorize(
            principal, Action.POC_CHARTER_CREATE, resource, at=self._clock.now()
        )
        if principal.tenant != charter.tenant or not decision.allowed:
            self._audit_denied(
                principal, "poc.charter.create", charter.id, charter.tenant, decision
            )
            decision.enforce()
            raise CharterNotFoundError(  # tenant mismatch: never reveal the other tenant
                "no such charter", details={"charter_id": charter.id}
            )
        unique = f"{charter.tenant}|{idempotency_key}"
        with self._lock:
            existing = self._store.find_unique(K_CHARTER, unique, CharterRecord)
            if existing is not None:
                if existing.charter_hash != digest:
                    raise CharterConflictError(
                        "the idempotency key was already used for a different charter",
                        code="charter_idempotency_conflict",
                        details={"charter_id": existing.charter.id},
                    )
                return existing
            correlation = self._ids.new_id(IdPrefix.CORRELATION)
            record = CharterRecord(
                charter=charter,
                charter_hash=digest,
                tenant=charter.tenant,
                idempotency_key=idempotency_key,
                created_by=principal.id,
                created_at=self._clock.now(),
                correlation_id=correlation,
            )
            try:
                self._store.insert(K_CHARTER, charter.id, record, unique=unique)
            except ConflictError:
                winner = self._store.find_unique(K_CHARTER, unique, CharterRecord)
                if winner is not None and winner.charter_hash == digest:
                    return winner
                raise CharterConflictError(
                    "a charter with this ID or key already exists",
                    code="charter_exists",
                    details={"charter_id": charter.id},
                ) from None
            self._emit(record, principal.id, "poc.charter.create", {"charter_hash": digest})
            return record

    # -- lookup --------------------------------------------------------------------

    def get(self, charter_id: str, *, principal: Principal) -> CharterRecord:
        """The charter, if it belongs to the principal's tenant (else not found)."""
        record = self._load(charter_id)
        if record.tenant != principal.tenant:
            raise CharterNotFoundError("no such charter", details={"charter_id": charter_id})
        return record

    def _load(self, charter_id: str) -> CharterRecord:
        record = self._store.fetch(K_CHARTER, charter_id, CharterRecord)
        if record is None:
            raise CharterNotFoundError("no such charter", details={"charter_id": charter_id})
        if record.charter_hash != record.charter.compute_hash():
            raise InvariantViolationError(
                "the stored charter does not match its recorded hash",
                code="charter_hash_mismatch",
                details={"charter_id": charter_id},
            )
        return record

    def stored(self, charter_id: str) -> CharterRecord:
        """The stored record without any approval check (for fail-safe revocations)."""
        return self._load(charter_id)

    def charters(self, tenant: str) -> tuple[CharterRecord, ...]:
        return tuple(
            r for r in self._store.fetch_all(K_CHARTER, CharterRecord) if r.tenant == tenant
        )

    # -- approval ------------------------------------------------------------------

    def submit(self, charter_id: str, *, principal: Principal) -> CharterRecord:
        """Raise the approval request for the charter's exact content (idempotent)."""
        with self._lock:
            record = self.get(charter_id, principal=principal)
            request = self._approvals.request(
                requester=principal,
                subject_type=SUBJECT_TYPE,
                subject_id=record.charter.id,
                subject_hash=record.charter_hash,
                correlation_id=record.correlation_id,
                required_roles=CHARTER_APPROVER_ROLES,
                reason=f"POC charter {record.charter.title}"[:200],
            )
            if record.approval_request_id != request.id:
                record = record.evolve(approval_request_id=request.id)
                self._store.replace(K_CHARTER, charter_id, record, unique=self._unique(record))
                self._emit(
                    record, principal.id, "poc.charter.submit", {"approval_request": request.id}
                )
            return record

    def approve(self, charter_id: str, *, approver: Principal, role: Role) -> CharterRecord:
        """Give ``approver``'s approval as ``role`` for the charter's current hash.

        Needs ``poc.charter_approve`` (T03 authorization) and an approver role the request
        requires; self-approval and a second role from one approver are refused by T03."""
        with self._lock:
            record = self.get(charter_id, principal=approver)
            if record.approval_request_id is None:
                raise CharterNotApprovedError(
                    "the charter has not been submitted for approval",
                    code="charter_not_submitted",
                    details={"charter_id": charter_id},
                )
            decision = self._policy.authorize(
                approver,
                Action.POC_CHARTER_APPROVE,
                ResourceContext(
                    tenant=record.tenant, resource_type="poc_charter", resource_id=charter_id
                ),
                at=self._clock.now(),
            )
            if not decision.allowed:
                self._audit_denied(
                    approver, "poc.charter.approve", charter_id, record.tenant, decision
                )
                decision.enforce()
            approval = self._approvals.approve(
                record.approval_request_id,
                approver=approver,
                role=role,
                subject_hash=record.charter_hash,
            )
            self._emit(
                record,
                approver.id,
                "poc.charter.approve",
                {"approval_id": approval.id, "role": role.value},
            )
            return record

    def reject(self, charter_id: str, *, approver: Principal, role: Role, reason: str = "") -> None:
        with self._lock:
            record = self.get(charter_id, principal=approver)
            if record.approval_request_id is None:
                raise CharterNotApprovedError(
                    "the charter has not been submitted for approval",
                    code="charter_not_submitted",
                )
            self._approvals.reject(
                record.approval_request_id, approver=approver, role=role, reason=reason
            )
            self._emit(record, approver.id, "poc.charter.reject", {"role": role.value})

    def revoke(self, charter_id: str, *, actor: Principal, reason: str = "") -> None:
        """Withdraw the charter's approval; everything bound to it stops being approved."""
        with self._lock:
            record = self.get(charter_id, principal=actor)
            if record.approval_request_id is None:
                raise CharterNotApprovedError(
                    "the charter has not been submitted for approval",
                    code="charter_not_submitted",
                )
            why = check_reason(reason or "revoked")
            self._approvals.revoke(record.approval_request_id, actor=actor, reason=why)
            self._emit(record, actor.id, "poc.charter.revoke", {"reason": why})

    def decision(self, charter_id: str) -> PolicyDecision:
        """Is the charter approved right now, for its current content hash?"""
        record = self._load(charter_id)
        if record.approval_request_id is None:
            raise CharterNotApprovedError(
                "the charter has not been submitted for approval",
                code="charter_not_submitted",
                details={"charter_id": charter_id},
            )
        return self._approvals.evaluate(
            record.approval_request_id,
            principal=service_principal(record.tenant),
            subject_hash=record.charter.compute_hash(),
        )

    def is_approved(self, charter_id: str) -> bool:
        try:
            return self.decision(charter_id).allowed
        except CharterNotApprovedError:
            return False

    def require_approved(self, charter_id: str) -> CharterRecord:
        """The charter record, only if approved for its current hash; else
        :class:`CharterNotApprovedError` (never a default allow)."""
        record = self._load(charter_id)
        decision = self.decision(charter_id)
        if not decision.allowed:
            raise CharterNotApprovedError(
                f"charter {charter_id} is not approved: {decision.reasons[0]}",
                details={
                    "charter_id": charter_id,
                    "effect": decision.effect.value,
                    "reasons": list(decision.reasons),
                    "rule_ids": list(decision.rule_ids),
                    "required_approver_roles": [r.value for r in decision.required_approver_roles],
                },
            )
        return record

    # -- reservation binding -------------------------------------------------------

    def bind_reservation(
        self, charter_id: str, reservation_id: str, *, actor: Principal
    ) -> ReservationBinding:
        """Bind a reservation to an approved charter (idempotent; never rebinds)."""
        with self._lock:
            record = self.require_approved(charter_id)
            if record.tenant != actor.tenant:
                raise CharterNotFoundError("no such charter", details={"charter_id": charter_id})
            existing = self._store.fetch(K_BINDING, reservation_id, ReservationBinding)
            if existing is not None:
                if (
                    existing.charter_id != charter_id
                    or existing.charter_hash != record.charter_hash
                ):
                    raise CharterConflictError(
                        "the reservation is already bound to a different charter",
                        code="reservation_bound_elsewhere",
                        details={
                            "reservation_id": reservation_id,
                            "charter_id": existing.charter_id,
                        },
                    )
                return existing
            binding = ReservationBinding(
                reservation_id=reservation_id,
                charter_id=charter_id,
                charter_hash=record.charter_hash,
                tenant=record.tenant,
                bound_by=actor.id,
                bound_at=self._clock.now(),
            )
            self._store.insert(K_BINDING, reservation_id, binding)
            self._emit(
                record,
                actor.id,
                "poc.charter.bind",
                {"reservation_id": reservation_id},
            )
            return binding

    def binding_for(self, reservation_id: str) -> ReservationBinding | None:
        return self._store.fetch(K_BINDING, reservation_id, ReservationBinding)

    def approved_charter_for_reservation(self, reservation_id: str) -> CharterRecord:
        """The approved charter bound to the reservation, or an error (fail closed)."""
        binding = self.binding_for(reservation_id)
        if binding is None:
            raise CharterNotApprovedError(
                f"reservation {reservation_id} is not bound to a POC charter",
                code="no_charter_bound",
                details={"reservation_id": reservation_id},
            )
        record = self.require_approved(binding.charter_id)
        if record.charter_hash != binding.charter_hash:
            raise CharterNotApprovedError(
                "the charter changed since the reservation was bound",
                code="charter_changed",
                details={"reservation_id": reservation_id},
            )
        return record

    def approved_for_revision(self, tenant: str, revision_id: str) -> tuple[CharterRecord, ...]:
        """The tenant's charters that pin ``revision_id`` and are approved right now."""
        return tuple(
            r
            for r in self.charters(tenant)
            if r.charter.topology is not None
            and r.charter.topology.id == revision_id
            and self.is_approved(r.charter.id)
        )

    # -- safety --------------------------------------------------------------------

    def safety_decision(self, record: CharterRecord) -> PolicyDecision:
        """The T03 safety evaluation of the charter itself (plan §11 class rule).

        For live fire this is the full rule: approved charter, route matrix, named stop
        authority, active operator, named target and bounded duration, with the charter's
        own approvals as the class approvals (same roles, same hash). The stored record is
        reloaded so a stale ``record`` never hides a later submission."""
        record = self._load(record.charter.id)
        charter = record.charter
        matrices = tuple(r.matrix for r in charter.route_matrices)
        approved = self.is_approved(charter.id)
        context = SafetyContext(
            subject_type=SUBJECT_TYPE,
            subject_id=charter.id,
            subject_hash=record.charter_hash,
            tenant=charter.tenant,
            safety_class=charter.safety_mode,
            requested_by=record.created_by,
            targets=charter.scope.target_nodes,
            duration_seconds=charter.max_run_duration_seconds,
            rate_pps=charter.max_rate_pps,
            range_isolated=True,
            charter_hash=record.charter_hash,
            charter_approved=approved,
            route_matrix_hash=canonical_hash(matrices) if matrices else None,
            route_matrix_approved=approved and bool(matrices),
            stop_authority=charter.stop_authority.primary,
            active_operator=charter.active_operator,
        )
        approvals: tuple[Approval, ...] = ()
        if record.approval_request_id is not None:
            approvals = self._approvals.approvals(
                record.approval_request_id, principal=service_principal(record.tenant)
            )
        return self._policy.evaluate_safety(context, approvals, at=self._clock.now())

    def require_safe(self, record: CharterRecord) -> PolicyDecision:
        """Raise unless the charter passes the plan §11 safety rule of its class.

        Live fire needs the full rule to *allow*. A controlled-validation charter only needs
        to not be *denied*: its class approvers (test owner, range operator) approve runs,
        not the charter, so an approval-required answer there is expected."""
        decision = self.safety_decision(record)
        needs_allow = record.charter.safety_mode is SafetyClass.LIVE_FIRE_POC
        if decision.denied or (needs_allow and not decision.allowed):
            decision.enforce()
        return decision

    # -- internals -----------------------------------------------------------------

    @staticmethod
    def _unique(record: CharterRecord) -> str:
        return f"{record.tenant}|{record.idempotency_key}"

    def _emit(
        self, record: CharterRecord, actor: str, action: str, details: dict[str, Any]
    ) -> None:
        self._audit.emit(
            actor=actor,
            action=action,
            subject_type="poc_charter",
            subject_id=record.charter.id,
            tenant=record.tenant,
            correlation_id=record.correlation_id,
            details=details,
        )

    def _audit_denied(
        self, principal: Principal, action: str, subject: str, tenant: str, decision: PolicyDecision
    ) -> None:
        self._audit.emit(
            actor=principal.id,
            action=action,
            subject_type="poc_charter",
            subject_id=subject,
            tenant=tenant,
            correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
            outcome=AuditOutcome.DENIED,
            details={"rules": list(decision.rule_ids)},
        )


__all__ = [
    "CHARTER_APPROVER_ROLES",
    "K_BINDING",
    "K_CHARTER",
    "SUBJECT_TYPE",
    "CharterService",
    "service_principal",
]
