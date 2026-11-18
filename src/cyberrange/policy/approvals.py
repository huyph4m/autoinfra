"""Approval requests and approvals (plan §11 scenario safety, change and drift).

An :class:`ApprovalRequest` names the thing to approve by type, ID and **content hash**,
and the roles that must each approve it (one distinct approver per role). An
:class:`Approval` is bound to the same hash. Rules, enforced both when an approval is given
(:class:`ApprovalService`) and whenever approvals are evaluated
(:func:`evaluate_approvals`):

* no self-approval: the requester can never approve their own request;
* the approver must hold the role they approve as, and it must be a required role;
* one approver satisfies at most one role (separation of duties);
* requests and approvals expire;
* an approval counts only for the exact content hash it was given for: if the subject
  changes, its old approvals are void;
* the ``prohibited`` safety class can never even be put up for approval.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Protocol, Self, runtime_checkable

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    ApprovalId,
    ApprovalRecord,
    ApprovalStatus,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    ContentHash,
    DomainModel,
    DomainValidationError,
    EntityId,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    Name,
    NotFoundError,
    PolicyDeniedError,
    PolicyRef,
    Principal,
    Role,
    SafetyClass,
    Text,
    UtcDatetime,
    canonical_hash,
    derive_key,
    ensure_utc,
    is_entity_id,
)
from cyberrange.policy.actions import RULE_APPROVER_ROLES
from cyberrange.policy.bundle import PolicyBundle
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision


def _approval_request_id(value: str) -> str:
    if not is_entity_id(value, IdPrefix.APPROVAL_REQUEST):
        raise ValueError("expected an apq_ approval request ID")
    return value


ApprovalRequestId = Annotated[str, AfterValidator(_approval_request_id)]
SubjectId = Annotated[str, StringConstraints(min_length=1, max_length=200)]

RULE_SATISFIED = "approval.satisfied"
RULE_MISSING = "approval.missing"
RULE_SELF = "approval.self_approval"
RULE_WRONG_ROLE = "approval.wrong_role"
RULE_EXPIRED = "approval.expired"
RULE_SUBJECT_CHANGED = "approval.subject_changed"
RULE_TENANT = "approval.tenant_mismatch"
RULE_FUTURE = "approval.not_yet_decided"
RULE_DUPLICATE_APPROVER = "approval.duplicate_approver"
RULE_REQUEST_MISMATCH = "approval.request_mismatch"
RULE_REQUEST_EXPIRED = "approval.request_expired"
RULE_REQUEST_CLOSED = "approval.request_closed"


class ApprovalRequest(DomainModel):
    """A request for the ``required_roles`` to approve one subject's exact content."""

    id: ApprovalRequestId
    tenant: Name
    subject_type: Name
    subject_id: SubjectId
    subject_hash: ContentHash
    required_roles: tuple[Role, ...] = Field(min_length=1)
    safety_class: SafetyClass | None = None
    requested_by: Name
    requested_at: UtcDatetime
    expires_at: UtcDatetime
    correlation_id: EntityId
    reason: Text = ""
    status: ApprovalStatus = ApprovalStatus.PENDING
    idempotency_key: Annotated[str, StringConstraints(min_length=1, max_length=200)]

    @field_validator("required_roles")
    @classmethod
    def _roles(cls, roles: tuple[Role, ...]) -> tuple[Role, ...]:
        roles = tuple(sorted(set(roles)))
        bad = sorted(r.value for r in roles if r not in RULE_APPROVER_ROLES)
        if bad:
            raise PydanticCustomError(
                "not_an_approver_role",
                "roles that can never approve: {roles}",
                {"roles": ", ".join(bad)},
            )
        return roles

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.safety_class is SafetyClass.PROHIBITED:
            raise PydanticCustomError(
                "prohibited_safety_class", "prohibited content can never be approved"
            )
        if self.expires_at <= self.requested_at:
            raise PydanticCustomError("empty_lifetime", "a request must expire after it is made")
        return self


class Approval(DomainModel):
    """One approver's approval, as one role, of exactly ``subject_hash``."""

    id: ApprovalId
    request_id: ApprovalRequestId
    tenant: Name
    approver: Name
    approver_role: Role
    subject_hash: ContentHash
    decided_at: UtcDatetime
    expires_at: UtcDatetime

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.expires_at <= self.decided_at:
            raise PydanticCustomError("empty_lifetime", "an approval must expire after it is given")
        return self

    def to_record(self) -> ApprovalRecord:
        """The domain record a run manifest carries."""
        return ApprovalRecord(
            approval_id=self.id,
            approver=self.approver,
            approver_role=self.approver_role,
            decided_at=self.decided_at,
            expires_at=self.expires_at,
            subject_hash=self.subject_hash,
        )


def approval_problem(
    approval: Approval,
    *,
    subject_hash: str,
    tenant: str,
    requested_by: str,
    required_roles: Iterable[Role],
    at: datetime,
    request_id: str | None = None,
) -> tuple[str, str] | None:
    """``None`` if ``approval`` counts towards the subject, else ``(rule_id, reason)``."""
    moment = ensure_utc(at)
    if request_id is not None and approval.request_id != request_id:
        return RULE_REQUEST_MISMATCH, f"approval {approval.id} belongs to another request"
    if approval.tenant != tenant:
        return RULE_TENANT, f"approval {approval.id} was given in another tenant"
    if approval.subject_hash != subject_hash:
        return RULE_SUBJECT_CHANGED, (
            f"approval {approval.id} was given for different content; the subject has changed"
        )
    if approval.approver == requested_by:
        return RULE_SELF, f"approval {approval.id} is a self-approval by the requester"
    if approval.approver_role not in set(required_roles):
        return RULE_WRONG_ROLE, (
            f"approval {approval.id} is by role {approval.approver_role.value}, "
            f"which is not a required approver role"
        )
    if approval.decided_at > moment:
        return RULE_FUTURE, f"approval {approval.id} is dated after the evaluation time"
    if approval.expires_at <= moment:
        return RULE_EXPIRED, f"approval {approval.id} has expired"
    return None


def _assign(valid: Sequence[Approval], roles: Sequence[Role]) -> dict[Role, Approval]:
    """Maximum assignment of roles to approvals with distinct approvers (deterministic)."""
    by_role: dict[Role, list[Approval]] = {
        role: sorted((a for a in valid if a.approver_role is role), key=lambda a: a.id)
        for role in roles
    }
    holder: dict[str, Role] = {}  # approver -> role they currently satisfy
    chosen: dict[Role, Approval] = {}

    def augment(role: Role, seen: set[str]) -> bool:
        for approval in by_role[role]:
            if approval.approver in seen:
                continue
            seen.add(approval.approver)
            current = holder.get(approval.approver)
            if current is None or augment(current, seen):
                holder[approval.approver] = role
                chosen[role] = approval
                return True
        return False

    for role in sorted(roles):
        augment(role, set())
    return {role: chosen[role] for role in sorted(chosen)}


def evaluate_approvals(
    policy: PolicyRef,
    *,
    subject: str,
    subject_hash: str,
    tenant: str,
    requested_by: str,
    required_roles: Sequence[Role],
    approvals: Sequence[Approval],
    at: datetime,
    request_id: str | None = None,
    kind: DecisionKind = DecisionKind.APPROVAL,
    rule_prefix: str = "",
    context: Any = None,
) -> PolicyDecision:
    """``allow`` when every required role has a valid approval from a distinct approver.

    Otherwise ``approval_required`` naming the missing roles, with a reason (and rule ID)
    for every approval that did not count. ``context`` (any hashable model or JSON value)
    is folded into the decision's input hash.
    """
    moment = ensure_utc(at)
    roles = tuple(sorted(set(required_roles)))
    ordered = tuple(sorted(approvals, key=lambda a: a.id))
    input_hash = canonical_hash(
        {
            "subject": subject,
            "subject_hash": subject_hash,
            "tenant": tenant,
            "requested_by": requested_by,
            "required_roles": list(roles),
            "approvals": list(ordered),
            "at": moment,
            "request_id": request_id,
            "context": context,
        }
    )
    reasons: list[str] = []
    rule_ids: list[str] = []
    valid: list[Approval] = []
    for approval in ordered:
        problem = approval_problem(
            approval,
            subject_hash=subject_hash,
            tenant=tenant,
            requested_by=requested_by,
            required_roles=roles,
            at=moment,
            request_id=request_id,
        )
        if problem is None:
            valid.append(approval)
        else:
            rule_ids.append(problem[0])
            reasons.append(problem[1])
    assigned = _assign(valid, roles)
    used = {a.id for a in assigned.values()}
    for approval in valid:
        if approval.id not in used and approval.approver_role not in assigned:
            rule_ids.append(RULE_DUPLICATE_APPROVER)
            reasons.append(
                f"approval {approval.id} cannot count: approver {approval.approver} "
                f"already satisfies another role"
            )
    missing = tuple(r for r in roles if r not in assigned)
    prefix = f"{rule_prefix}." if rule_prefix else ""
    if missing:
        return make_decision(
            kind=kind,
            effect=Effect.APPROVAL_REQUIRED,
            subject=subject,
            reasons=[
                f"approval still required from [{', '.join(r.value for r in missing)}]",
                *reasons,
            ],
            rule_ids=[f"{prefix}{RULE_MISSING}", *rule_ids],
            policy=policy,
            input_hash=input_hash,
            required_approver_roles=missing,
        )
    return make_decision(
        kind=kind,
        effect=Effect.ALLOW,
        subject=subject,
        reasons=[
            "approved by " + ", ".join(f"{assigned[r].approver} as {r.value}" for r in roles),
            *reasons,
        ],
        rule_ids=[f"{prefix}{RULE_SATISFIED}", *rule_ids],
        policy=policy,
        input_hash=input_hash,
    )


def evaluate_request(
    policy: PolicyRef,
    request: ApprovalRequest,
    approvals: Sequence[Approval],
    *,
    subject_hash: str,
    at: datetime,
) -> PolicyDecision:
    """Evaluate a stored request against the subject's *current* content hash.

    A closed (rejected/revoked/expired) or timed-out request, or one whose subject has
    changed since it was raised, is a denial: a new request is needed.
    """
    moment = ensure_utc(at)
    input_hash = canonical_hash(
        {
            "request": request,
            "approvals": sorted(approvals, key=lambda a: a.id),
            "subject_hash": subject_hash,
            "at": moment,
        }
    )
    subject = f"{request.subject_type}:{request.subject_id}"

    def deny(rule_id: str, reason: str) -> PolicyDecision:
        return make_decision(
            kind=DecisionKind.APPROVAL,
            effect=Effect.DENY,
            subject=subject,
            reasons=[reason],
            rule_ids=[rule_id],
            policy=policy,
            input_hash=input_hash,
        )

    if request.status in (
        ApprovalStatus.REJECTED,
        ApprovalStatus.REVOKED,
        ApprovalStatus.EXPIRED,
    ):
        return deny(RULE_REQUEST_CLOSED, f"approval request {request.id} is {request.status}")
    if request.expires_at <= moment:
        return deny(RULE_REQUEST_EXPIRED, f"approval request {request.id} has expired")
    if request.subject_hash != subject_hash:
        return deny(
            RULE_SUBJECT_CHANGED,
            f"{subject} changed after approval request {request.id}; its approvals are void",
        )
    return evaluate_approvals(
        policy,
        subject=subject,
        subject_hash=subject_hash,
        tenant=request.tenant,
        requested_by=request.requested_by,
        required_roles=request.required_roles,
        approvals=approvals,
        at=moment,
        request_id=request.id,
    )


# --------------------------------------------------------------------------- stores


@runtime_checkable
class ApprovalStore(Protocol):
    """Persistence for approval requests and approvals."""

    def add_request(self, request: ApprovalRequest) -> None:
        """Insert a new pending request; an existing ID is a ``ConflictError``."""
        ...

    def get_request(self, request_id: str) -> ApprovalRequest:
        """The request, or ``NotFoundError`` (``approval_request_not_found``)."""
        ...

    def update_request(self, request: ApprovalRequest) -> None:
        """Change a pending request's status, or revoke an approved one.

        Anything else (closed requests, identity changes) is a ``ConflictError``.
        """
        ...

    def find_open_request(self, idempotency_key: str) -> ApprovalRequest | None:
        """The pending request with this idempotency key, if there is one."""
        ...

    def add_approval(self, approval: Approval) -> None:
        """Append an approval to its (existing) request."""
        ...

    def list_approvals(self, request_id: str) -> tuple[Approval, ...]:
        """Approvals of the request, ordered by ID."""
        ...


def _request_not_found(request_id: str) -> NotFoundError:
    return NotFoundError(
        f"no approval request {request_id!r}",
        code="approval_request_not_found",
        details={"request_id": request_id},
    )


def _check_update(stored: ApprovalRequest, new: ApprovalRequest) -> None:
    """Pending requests may change status; approved ones may only be revoked."""
    revoking_approved = (
        stored.status is ApprovalStatus.APPROVED and new.status is ApprovalStatus.REVOKED
    )
    if stored.status is not ApprovalStatus.PENDING and not revoking_approved:
        raise ConflictError(
            f"approval request {stored.id} is {stored.status.value} and cannot change",
            code="approval_request_closed",
            details={"request_id": stored.id, "status": stored.status.value},
        )
    if stored.evolve(status=new.status) != new:
        raise ConflictError(
            f"approval request {stored.id}: only the status can change",
            code="approval_request_identity_changed",
            details={"request_id": stored.id},
        )


class InMemoryApprovalStore:
    """Thread-safe in-memory store."""

    def __init__(self) -> None:
        self._requests: dict[str, ApprovalRequest] = {}
        self._approvals: dict[str, list[Approval]] = {}
        self._lock = threading.RLock()

    def add_request(self, request: ApprovalRequest) -> None:
        with self._lock:
            if request.id in self._requests:
                raise ConflictError(
                    f"approval request {request.id} already exists",
                    code="approval_request_exists",
                    details={"request_id": request.id},
                )
            if request.status is not ApprovalStatus.PENDING:
                raise ConflictError(
                    "only pending requests can be added", code="approval_request_not_pending"
                )
            self._requests[request.id] = request
            self._approvals[request.id] = []

    def get_request(self, request_id: str) -> ApprovalRequest:
        with self._lock:
            try:
                return self._requests[request_id]
            except KeyError:
                raise _request_not_found(request_id) from None

    def update_request(self, request: ApprovalRequest) -> None:
        with self._lock:
            _check_update(self.get_request(request.id), request)
            self._requests[request.id] = request

    def find_open_request(self, idempotency_key: str) -> ApprovalRequest | None:
        with self._lock:
            found = sorted(
                (
                    r
                    for r in self._requests.values()
                    if r.idempotency_key == idempotency_key and r.status is ApprovalStatus.PENDING
                ),
                key=lambda r: r.id,
            )
        return found[0] if found else None

    def add_approval(self, approval: Approval) -> None:
        with self._lock:
            if approval.request_id not in self._requests:
                raise _request_not_found(approval.request_id)
            existing = self._approvals[approval.request_id]
            if any(a.id == approval.id for a in existing):
                raise ConflictError(
                    f"approval {approval.id} already exists", code="approval_exists"
                )
            existing.append(approval)

    def list_approvals(self, request_id: str) -> tuple[Approval, ...]:
        with self._lock:
            if request_id not in self._requests:
                raise _request_not_found(request_id)
            return tuple(sorted(self._approvals[request_id], key=lambda a: a.id))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS approval_requests (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS approval_requests_key ON approval_requests (idempotency_key);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES approval_requests (id),
    document TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS approvals_no_update BEFORE UPDATE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals are immutable'); END;
CREATE TRIGGER IF NOT EXISTS approvals_no_delete BEFORE DELETE ON approvals
BEGIN SELECT RAISE(ABORT, 'approvals are immutable'); END;
CREATE TRIGGER IF NOT EXISTS approval_requests_closed BEFORE UPDATE ON approval_requests
WHEN OLD.status NOT IN ('pending', 'approved')
    OR (OLD.status = 'approved' AND NEW.status != 'revoked')
BEGIN SELECT RAISE(ABORT, 'closed approval requests are immutable'); END;
CREATE TRIGGER IF NOT EXISTS approval_requests_no_delete BEFORE DELETE ON approval_requests
BEGIN SELECT RAISE(ABORT, 'approval requests are never deleted'); END;
"""


class SqliteApprovalStore:
    """Durable store; approvals are append-only and closed requests immutable.

    Database triggers enforce it too, so even direct SQL cannot rewrite an approval or
    reopen a closed request.
    """

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _load_request(self, row: Any) -> ApprovalRequest:
        request = ApprovalRequest.from_json(row[1])
        if request.id != row[0] or request.status.value != row[2]:
            raise InvariantViolationError(
                f"stored approval request {row[0]} does not match its columns",
                code="corrupt_approval_request",
            )
        return request

    def add_request(self, request: ApprovalRequest) -> None:
        if request.status is not ApprovalStatus.PENDING:
            raise ConflictError(
                "only pending requests can be added", code="approval_request_not_pending"
            )
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO approval_requests (id, idempotency_key, status, document) "
                    "VALUES (?, ?, ?, ?)",
                    (request.id, request.idempotency_key, request.status.value, request.to_json()),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    f"approval request {request.id} already exists",
                    code="approval_request_exists",
                    details={"request_id": request.id},
                ) from None

    def get_request(self, request_id: str) -> ApprovalRequest:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, document, status FROM approval_requests WHERE id = ?", (request_id,)
            ).fetchone()
        if row is None:
            raise _request_not_found(request_id)
        return self._load_request(row)

    def update_request(self, request: ApprovalRequest) -> None:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                _check_update(self.get_request(request.id), request)
                self._conn.execute(
                    "UPDATE approval_requests SET status = ?, document = ? WHERE id = ?",
                    (request.status.value, request.to_json(), request.id),
                )
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def find_open_request(self, idempotency_key: str) -> ApprovalRequest | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, document, status FROM approval_requests "
                "WHERE idempotency_key = ? AND status = 'pending' ORDER BY id LIMIT 1",
                (idempotency_key,),
            ).fetchone()
        return None if row is None else self._load_request(row)

    def add_approval(self, approval: Approval) -> None:
        with self._lock:
            self.get_request(approval.request_id)
            try:
                self._conn.execute(
                    "INSERT INTO approvals (id, request_id, document) VALUES (?, ?, ?)",
                    (approval.id, approval.request_id, approval.to_json()),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    f"approval {approval.id} already exists", code="approval_exists"
                ) from None

    def list_approvals(self, request_id: str) -> tuple[Approval, ...]:
        with self._lock:
            self.get_request(request_id)
            rows = self._conn.execute(
                "SELECT id, request_id, document FROM approvals WHERE request_id = ? ORDER BY id",
                (request_id,),
            ).fetchall()
        approvals = []
        for row in rows:
            approval = Approval.from_json(row[2])
            if approval.id != row[0] or approval.request_id != row[1]:
                raise InvariantViolationError(
                    f"stored approval {row[0]} does not match its columns",
                    code="corrupt_approval",
                )
            approvals.append(approval)
        return tuple(approvals)


# --------------------------------------------------------------------------- service


class ApprovalService:
    """Raises, gives, rejects and revokes approvals; every change is audited.

    The service checks the approval rules. Whether a principal may call it at all for a
    given subject (e.g. ``run.approve``) is an authorization question for the caller.
    """

    def __init__(
        self,
        bundle: PolicyBundle,
        store: ApprovalStore,
        *,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._bundle = bundle
        self._policy = bundle.ref
        self._store = store
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._lock = threading.RLock()

    @property
    def store(self) -> ApprovalStore:
        return self._store

    def _emit(
        self,
        *,
        actor: str,
        action: str,
        request: ApprovalRequest | None,
        subject_id: str,
        tenant: str,
        correlation_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: dict[str, Any] | None = None,
    ) -> None:
        base: dict[str, Any] = {
            "policy_version": self._policy.version,
            "policy_hash": self._policy.content_hash,
        }
        if request is not None:
            base |= {
                "subject_type": request.subject_type,
                "subject_ref": request.subject_id,
                "subject_hash": request.subject_hash,
            }
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type="approval_request",
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=base | (details or {}),
            )
        )

    def _deny(
        self,
        request: ApprovalRequest,
        actor: str,
        action: str,
        code: str,
        message: str,
        extra: dict[str, Any] | None = None,
    ) -> PolicyDeniedError:
        self._emit(
            actor=actor,
            action=action,
            request=request,
            subject_id=request.id,
            tenant=request.tenant,
            correlation_id=request.correlation_id,
            outcome=AuditOutcome.DENIED,
            details={"reason_code": code, **(extra or {})},
        )
        return PolicyDeniedError(message, code=code, details={"request_id": request.id})

    def required_roles(self, safety_class: SafetyClass) -> tuple[Role, ...]:
        """The approver roles the bundle requires for a class (``prohibited`` raises)."""
        if safety_class is SafetyClass.PROHIBITED:
            raise PolicyDeniedError(
                "prohibited content can never be approved", code="prohibited_safety_class"
            )
        return self._bundle.safety.for_class(safety_class).approver_roles

    def request(
        self,
        *,
        requester: Principal,
        subject_type: str,
        subject_id: str,
        subject_hash: str,
        correlation_id: str,
        safety_class: SafetyClass | None = None,
        required_roles: Sequence[Role] = (),
        reason: str = "",
    ) -> ApprovalRequest:
        """Raise (or return the existing open) request for this exact subject content.

        Required roles are the union of ``required_roles`` and the safety class's
        approvers; extra roles can be added, the class's roles never removed.
        """
        if safety_class is SafetyClass.PROHIBITED:
            self._emit(
                actor=requester.id,
                action="approval.request",
                request=None,
                subject_id=f"{subject_type}:{subject_id}"[:200],
                tenant=requester.tenant,
                correlation_id=correlation_id,
                outcome=AuditOutcome.DENIED,
                details={"reason_code": "prohibited_safety_class"},
            )
            raise PolicyDeniedError(
                "prohibited content can never be approved; it requires a separate authorized "
                "program outside this platform",
                code="prohibited_safety_class",
            )
        roles = set(required_roles)
        if safety_class is not None:
            roles |= set(self.required_roles(safety_class))
        if not roles:
            raise DomainValidationError(
                "an approval request needs a safety class or explicit approver roles",
                code="approver_roles_required",
            )
        ordered_roles = tuple(sorted(roles))
        key = derive_key(
            "approval_request",
            requester.tenant,
            requester.id,
            subject_type,
            subject_id,
            subject_hash,
            ",".join(ordered_roles),
            safety_class.value if safety_class else "",
        )
        with self._lock:
            now = self._clock.now()
            existing = self._store.find_open_request(key)
            if existing is not None and existing.expires_at > now:
                return existing
            if existing is not None:
                self._store.update_request(existing.evolve(status=ApprovalStatus.EXPIRED))
            created = ApprovalRequest(
                id=self._ids.new_id(IdPrefix.APPROVAL_REQUEST),
                tenant=requester.tenant,
                subject_type=subject_type,
                subject_id=subject_id,
                subject_hash=subject_hash,
                required_roles=ordered_roles,
                safety_class=safety_class,
                requested_by=requester.id,
                requested_at=now,
                expires_at=now + timedelta(seconds=self._bundle.approvals.request_ttl_seconds),
                correlation_id=correlation_id,
                reason=reason,
                idempotency_key=key,
            )
            self._store.add_request(created)
            self._emit(
                actor=requester.id,
                action="approval.request",
                request=created,
                subject_id=created.id,
                tenant=created.tenant,
                correlation_id=correlation_id,
                details={"required_roles": [r.value for r in ordered_roles]},
            )
            return created

    def _visible(self, request_id: str, principal: Principal) -> ApprovalRequest:
        request = self._store.get_request(request_id)
        if request.tenant != principal.tenant:
            raise _request_not_found(request_id)  # never reveal other tenants' requests
        return request

    def approve(
        self,
        request_id: str,
        *,
        approver: Principal,
        role: Role,
        subject_hash: str,
    ) -> Approval:
        """Give ``approver``'s approval as ``role`` for the subject's *current* hash."""
        action = "approval.approve"
        with self._lock:
            request = self._visible(request_id, approver)
            now = self._clock.now()
            if request.status is not ApprovalStatus.PENDING:
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approval_request_closed",
                    f"approval request {request.id} is {request.status.value}",
                )
            if request.expires_at <= now:
                self._store.update_request(request.evolve(status=ApprovalStatus.EXPIRED))
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approval_request_expired",
                    f"approval request {request.id} has expired",
                )
            if subject_hash != request.subject_hash:
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approval_subject_changed",
                    "the subject changed since the request was raised; raise a new request",
                )
            if approver.id == request.requested_by:
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "self_approval_forbidden",
                    "the requester cannot approve their own request",
                )
            if not approver.has_role(role):
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approver_role_not_held",
                    f"approver does not hold role {role.value}",
                    {"role": role.value},
                )
            if role not in request.required_roles:
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approver_role_not_required",
                    f"role {role.value} is not a required approver for this request",
                    {"role": role.value},
                )
            current = [
                a
                for a in self._store.list_approvals(request.id)
                if approval_problem(
                    a,
                    subject_hash=request.subject_hash,
                    tenant=request.tenant,
                    requested_by=request.requested_by,
                    required_roles=request.required_roles,
                    at=now,
                    request_id=request.id,
                )
                is None
            ]
            for existing in current:
                if existing.approver == approver.id and existing.approver_role is role:
                    return existing  # idempotent repeat
            if any(a.approver == approver.id for a in current):
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "duplicate_approver",
                    "one approver can satisfy only one required role",
                    {"role": role.value},
                )
            if any(a.approver_role is role for a in current):
                raise ConflictError(
                    f"role {role.value} has already approved request {request.id}",
                    code="approver_role_satisfied",
                    details={"request_id": request.id, "role": role.value},
                )
            approval = Approval(
                id=self._ids.new_id(IdPrefix.APPROVAL),
                request_id=request.id,
                tenant=request.tenant,
                approver=approver.id,
                approver_role=role,
                subject_hash=request.subject_hash,
                decided_at=now,
                expires_at=now + timedelta(seconds=self._bundle.approvals.approval_ttl_seconds),
            )
            self._store.add_approval(approval)
            satisfied = {a.approver_role for a in current} | {role}
            if satisfied >= set(request.required_roles):
                self._store.update_request(request.evolve(status=ApprovalStatus.APPROVED))
            self._emit(
                actor=approver.id,
                action=action,
                request=request,
                subject_id=request.id,
                tenant=request.tenant,
                correlation_id=request.correlation_id,
                details={"approval_id": approval.id, "role": role.value},
            )
            return approval

    def reject(
        self, request_id: str, *, approver: Principal, role: Role, reason: str = ""
    ) -> ApprovalRequest:
        """A required approver rejects the request; it is closed for good."""
        action = "approval.reject"
        with self._lock:
            request = self._visible(request_id, approver)
            if request.status is not ApprovalStatus.PENDING:
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approval_request_closed",
                    f"approval request {request.id} is {request.status.value}",
                )
            if not approver.has_role(role) or role not in request.required_roles:
                raise self._deny(
                    request,
                    approver.id,
                    action,
                    "approver_role_not_required",
                    "only a required approver holding the role can reject",
                    {"role": role.value},
                )
            closed = request.evolve(status=ApprovalStatus.REJECTED)
            self._store.update_request(closed)
            self._emit(
                actor=approver.id,
                action=action,
                request=request,
                subject_id=request.id,
                tenant=request.tenant,
                correlation_id=request.correlation_id,
                details={"role": role.value, "reason": reason[:500]},
            )
            return closed

    def revoke(self, request_id: str, *, actor: Principal, reason: str = "") -> ApprovalRequest:
        """Withdraw a pending or approved request (the requester or a required approver)."""
        action = "approval.revoke"
        with self._lock:
            request = self._visible(request_id, actor)
            allowed = actor.id == request.requested_by or any(
                actor.has_role(r) for r in request.required_roles
            )
            if not allowed:
                raise self._deny(
                    request,
                    actor.id,
                    action,
                    "revoke_not_permitted",
                    "only the requester or a required approver can revoke",
                )
            if request.status not in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED):
                raise self._deny(
                    request,
                    actor.id,
                    action,
                    "approval_request_closed",
                    f"approval request {request.id} is {request.status.value}",
                )
            revoked = request.evolve(status=ApprovalStatus.REVOKED)
            self._store.update_request(revoked)
            self._emit(
                actor=actor.id,
                action=action,
                request=request,
                subject_id=request.id,
                tenant=request.tenant,
                correlation_id=request.correlation_id,
                details={"reason": reason[:500]},
            )
            return revoked

    def get(self, request_id: str, *, principal: Principal) -> ApprovalRequest:
        """The request, if visible to ``principal`` (same tenant), else ``NotFoundError``."""
        return self._visible(request_id, principal)

    def approvals(self, request_id: str, *, principal: Principal) -> tuple[Approval, ...]:
        self._visible(request_id, principal)
        return self._store.list_approvals(request_id)

    def evaluate(
        self, request_id: str, *, principal: Principal, subject_hash: str
    ) -> PolicyDecision:
        """Is the subject, with its current ``subject_hash``, approved right now?"""
        request = self._visible(request_id, principal)
        return evaluate_request(
            self._policy,
            request,
            self._store.list_approvals(request_id),
            subject_hash=subject_hash,
            at=self._clock.now(),
        )
