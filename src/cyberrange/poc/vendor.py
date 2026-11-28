"""Just-in-time vendor management access, scoped to a separate management boundary.

Plan §7 / §11: vendor users get management access to the DUT in a separate management
boundary, just in time, and never to a generator, another tenant, the control plane or a
target nobody approved. The service enforces that in four layers:

1. **Policy (T03).** ``vendor.management_access`` is an ``approval_required`` action for
   the vendor operator role with reservation membership and the reservation window; any
   other role, non-member, or time outside the window is denied by the policy engine.
2. **Scope.** Every requested target is checked against the approved charter's DUT nodes
   and the topology; *one* violation denies the whole request (never a partial grant).
   Violations: ``vendor_target_cross_tenant``, ``vendor_target_unknown``,
   ``vendor_target_generator``, ``vendor_target_control_plane``,
   ``vendor_target_unapproved``, ``vendor_target_no_management_port`` and
   ``vendor_boundary_not_separate`` (the DUT's management segment also reaches a node that
   is not an approved DUT, so the boundary is not separate).
3. **Approval.** A security approver approves the exact request (bound to its content
   hash); only then does :meth:`VendorAccessService.activate` start the clock.
4. **Time.** A grant expires ``requested_seconds`` after activation, never later than the
   reservation or charter window, and never beyond the charter's cap. Every use goes
   through :meth:`VendorAccessService.check`, which denies expired, revoked, ungranted
   targets and re-checks that the charter is still approved.

**Vendor membership.** Policy layer 1 needs the vendor operator to be a member of the
reservation, and the compiler records only the grantees named when the reservation is made.
:meth:`VendorAccessService.record_member` is the audited way to name a vendor later: an
approver (``poc.charter_approve`` roles) records a party the approved charter names (it is
in ``vendor.operators``, the explicit vendor-operator list the approvers approved with the
charter) for DUT nodes the charter approves, in the approver's own
tenant. The record is overlaid on the reservation by :meth:`VendorAccessService.with_members`
for the vendor flow only (it never widens the reservation's grants elsewhere), and
:meth:`VendorAccessService.revoke_all` ends it with the grants.

Revocation is never blocked by anything: :meth:`VendorAccessService.revoke_all` has no
prerequisites (closeout and emergency stop call it).
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from pydantic import PositiveInt

from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    AuditOutcome,
    AuditSink,
    Clock,
    DomainModel,
    IdFactory,
    IdPrefix,
    LinkType,
    Name,
    Node,
    NodeRole,
    NodeType,
    Plane,
    Principal,
    Reservation,
    Role,
    UtcDatetime,
    canonical_hash,
)
from cyberrange.poc._audit import Auditor, check_reason
from cyberrange.poc.charter import CharterService
from cyberrange.poc.errors import CharterNotApprovedError, VendorAccessDeniedError
from cyberrange.poc.records import (
    K_CLOSEOUT,
    CloseoutRecord,
    CloseoutStep,
    VendorGrant,
    VendorGrantStatus,
)
from cyberrange.poc.session import PocSessionService
from cyberrange.poc.store import PocStore
from cyberrange.policy import Action, ApprovalService, PolicyEngine, ResourceContext
from cyberrange.topology import TopologyRevision

K_VENDOR_GRANT = "vendor_grant"
SUBJECT_VENDOR = "vendor_access"
K_VENDOR_MEMBER = "poc_vendor_member"

V_CROSS_TENANT = "vendor_target_cross_tenant"
V_UNKNOWN = "vendor_target_unknown"
V_GENERATOR = "vendor_target_generator"
V_CONTROL_PLANE = "vendor_target_control_plane"
V_UNAPPROVED = "vendor_target_unapproved"
V_NO_MGMT_PORT = "vendor_target_no_management_port"
V_BOUNDARY = "vendor_boundary_not_separate"
V_NOT_GRANTED = "vendor_target_not_granted"
V_EXPIRED = "vendor_access_expired"
V_REVOKED = "vendor_access_revoked"
V_NOT_ACTIVE = "vendor_access_not_active"
V_NOT_APPROVED = "vendor_access_not_approved"
V_DURATION = "vendor_duration_exceeds_limit"
V_CLOSED = "vendor_access_closed"
V_MEMBER_NOT_NAMED = "vendor_member_not_named"
V_MEMBER_CONFLICT = "vendor_member_conflict"
V_MEMBER_TARGETS = "vendor_member_targets_unapproved"
V_MEMBER_SELF = "vendor_member_self_recorded"

_MGMT_TYPES = frozenset({LinkType.OOB_MANAGEMENT})
_BOUNDARY_OK_TYPES = frozenset({NodeType.SWITCH, NodeType.NETWORK})


class VendorMember(DomainModel):
    """A vendor operator recorded as a member of a POC reservation (T31)."""

    id: Name
    reservation_id: Name
    tenant: Name
    principal: Name
    targets: tuple[Name, ...]
    """DUT nodes the vendor may later ask management access to (never wider than the charter)."""
    recorded_by: Name
    recorded_at: UtcDatetime
    correlation_id: Name
    revoked_at: UtcDatetime | None = None
    revoked_by: Name | None = None

    @property
    def active(self) -> bool:
        return self.revoked_at is None


class VendorTargetRef(DomainModel):
    """A requested target, named with the tenant it is claimed to belong to."""

    tenant: Name
    node: Name


class Violation(DomainModel):
    target: str
    code: str
    detail: str


def management_boundary(revision: TopologyRevision, node_id: str) -> tuple[str, ...]:
    """Nodes in the management segment of ``node_id``: everything reachable over
    out-of-band management links (empty when the node has no management attachment)."""
    topology = revision.topology
    adjacency: dict[str, set[str]] = {}
    for link in topology.links:
        if link.type in _MGMT_TYPES or link.plane is Plane.MANAGEMENT:
            a, b = (ep.node for ep in link.endpoints)
            adjacency.setdefault(a, set()).add(b)
            adjacency.setdefault(b, set()).add(a)
    if node_id not in adjacency:
        return ()
    seen = {node_id}
    queue = deque([node_id])
    while queue:
        for nxt in sorted(adjacency.get(queue.popleft(), ())):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return tuple(sorted(seen))


def scope_violations(
    *,
    revision: TopologyRevision,
    dut_nodes: Sequence[str],
    tenant: str,
    targets: Sequence[VendorTargetRef],
) -> list[Violation]:
    """Every reason the requested targets are outside what a vendor may be given."""
    topology = revision.topology
    nodes: dict[str, Node] = {n.id: n for n in topology.nodes}
    found: list[Violation] = []
    for ref in sorted(targets, key=lambda t: (t.tenant, t.node)):
        if ref.tenant != tenant:
            found.append(
                Violation(
                    target=ref.node,
                    code=V_CROSS_TENANT,
                    detail="the target belongs to another tenant",
                )
            )
            continue
        node = nodes.get(ref.node)
        if node is None:
            found.append(
                Violation(target=ref.node, code=V_UNKNOWN, detail="no such node in the topology")
            )
            continue
        if node.role is NodeRole.GENERATOR or node.type.value == "traffic_source":
            found.append(
                Violation(
                    target=ref.node, code=V_GENERATOR, detail="a vendor never reaches a generator"
                )
            )
            continue
        if node.plane is Plane.CONTROL:
            found.append(
                Violation(
                    target=ref.node,
                    code=V_CONTROL_PLANE,
                    detail="a vendor never reaches the control plane",
                )
            )
            continue
        if ref.node not in dut_nodes:
            found.append(
                Violation(
                    target=ref.node,
                    code=V_UNAPPROVED,
                    detail="the node is not an approved device under test in the charter",
                )
            )
            continue
        boundary = management_boundary(revision, ref.node)
        if not boundary:
            found.append(
                Violation(
                    target=ref.node,
                    code=V_NO_MGMT_PORT,
                    detail="the node has no out-of-band management attachment",
                )
            )
            continue
        intruders = sorted(
            n
            for n in boundary
            if n not in dut_nodes
            and not (nodes[n].role is NodeRole.FORWARDING and nodes[n].type in _BOUNDARY_OK_TYPES)
        )
        if intruders:
            found.append(
                Violation(
                    target=ref.node,
                    code=V_BOUNDARY,
                    detail="the management segment also reaches: " + ", ".join(intruders),
                )
            )
    return found


class VendorAccessService:
    """Requests, approves, activates, checks and revokes vendor management access."""

    def __init__(
        self,
        *,
        store: PocStore,
        charters: CharterService,
        sessions: PocSessionService,
        policy: PolicyEngine,
        approvals: ApprovalService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._store = store
        self._charters = charters
        self._sessions = sessions
        self._policy = policy
        self._approvals = approvals
        self._clock = clock
        self._ids = ids
        self._audit = Auditor(audit, clock, ids)
        self._lock = threading.RLock()

    def _require_open(self, reservation_id: str) -> None:
        """No new access once closeout has revoked vendor access (invariant 7)."""
        closeout = self._store.fetch(K_CLOSEOUT, reservation_id, CloseoutRecord)
        if closeout is not None and closeout.entry(CloseoutStep.VENDOR_ACCESS_REVOKED):
            raise VendorAccessDeniedError(
                "closeout has revoked vendor access for this reservation; none is granted again",
                code=V_CLOSED,
                details={"reservation_id": reservation_id},
            )

    # -- membership ----------------------------------------------------------------

    def record_member(
        self,
        *,
        actor: Principal,
        reservation: Reservation,
        principal: str,
        targets: Sequence[str],
    ) -> VendorMember:
        """Record ``principal`` as a vendor member of the POC reservation (approved, audited).

        ``actor`` must be allowed ``poc.charter_approve`` (a security or network approver, a
        tenant admin) and cannot record themselves. The reservation, its session and the
        approved charter must be in the actor's tenant; the principal must be a party the
        charter names; every target must be a DUT node the charter approves. Recording the
        same member and targets again returns the record; other targets are a conflict.
        Nothing is granted by this: the vendor still needs a request, an approval and an
        activation."""
        now = self._clock.now()
        if reservation.tenant != actor.tenant:
            raise VendorAccessDeniedError(
                "no such vendor reservation", code="vendor_grant_not_found", details={}
            )
        session = self._sessions.get(reservation.id, tenant=actor.tenant)
        self._policy.require(
            actor,
            Action.POC_CHARTER_APPROVE,
            ResourceContext(
                tenant=actor.tenant,
                resource_type="vendor_access",
                resource_id=reservation.id,
            ),
            at=now,
        )
        record = self._charters.approved_charter_for_reservation(reservation.id)
        charter = record.charter
        names = tuple(sorted(set(targets)))

        def denied(code: str, message: str, details: dict[str, Any]) -> VendorAccessDeniedError:
            self._emit(
                session.correlation_id,
                actor,
                "vendor.member.record",
                reservation.id,
                actor.tenant,
                {"reason_code": code, "principal": principal, **details},
                AuditOutcome.DENIED,
            )
            return VendorAccessDeniedError(message, code=code, details=details)

        with self._lock:
            self._require_open(reservation.id)
            if principal == actor.id:
                raise denied(V_MEMBER_SELF, "an approver cannot record themselves", {})
            if principal not in charter.vendor.operators:
                raise denied(
                    V_MEMBER_NOT_NAMED, "the approved charter does not name this party", {}
                )
            outside = sorted(set(names) - set(charter.scope.dut_nodes))
            if not names or outside:
                raise denied(
                    V_MEMBER_TARGETS,
                    "targets must be approved device-under-test nodes of the charter",
                    {"targets": list(outside or names)},
                )
            existing = self._member(reservation.id, principal)
            if existing is not None:
                if existing.targets != names:
                    raise denied(
                        V_MEMBER_CONFLICT,
                        "the party is already recorded with other targets",
                        {"targets": list(existing.targets)},
                    )
                return existing
            member = VendorMember(
                id=self._ids.new_id(IdPrefix.ACCESS_GRANT),
                reservation_id=reservation.id,
                tenant=actor.tenant,
                principal=principal,
                targets=names,
                recorded_by=actor.id,
                recorded_at=now,
                correlation_id=session.correlation_id,
            )
            self._store.insert(
                K_VENDOR_MEMBER,
                member.id,
                member,
                group=reservation.id,
                unique=f"{reservation.id}:{principal}",
            )
        self._emit(
            member.correlation_id,
            actor,
            "vendor.member.record",
            member.id,
            member.tenant,
            {"principal": principal, "targets": list(names), "reservation": reservation.id},
        )
        return member

    def members_for(self, reservation_id: str, *, tenant: str) -> tuple[VendorMember, ...]:
        return tuple(
            m
            for m in self._store.fetch_all(K_VENDOR_MEMBER, VendorMember, group=reservation_id)
            if m.tenant == tenant
        )

    def with_members(self, reservation: Reservation) -> Reservation:
        """``reservation`` with the active recorded vendor members added as grants.

        For the vendor flow's own policy checks only; the stored reservation is unchanged.
        A principal the reservation already grants vendor management to is not added twice."""
        have = {(g.principal, g.kind) for g in reservation.access_grants}
        extra = tuple(
            AccessGrantSpec(
                principal=m.principal,
                role=Role.VENDOR_OPERATOR,
                kind=AccessKind.VENDOR_MANAGEMENT,
                targets=m.targets,
            )
            for m in self.members_for(reservation.id, tenant=reservation.tenant)
            if m.active and (m.principal, AccessKind.VENDOR_MANAGEMENT) not in have
        )
        if not extra:
            return reservation
        return reservation.evolve(access_grants=(*reservation.access_grants, *extra))

    def _member(self, reservation_id: str, principal: str) -> VendorMember | None:
        return next(
            (
                m
                for m in self._store.fetch_all(K_VENDOR_MEMBER, VendorMember, group=reservation_id)
                if m.principal == principal and m.active
            ),
            None,
        )

    # -- request -------------------------------------------------------------------

    def request_access(
        self,
        *,
        principal: Principal,
        reservation: Reservation,
        revision: TopologyRevision,
        targets: Sequence[VendorTargetRef],
        duration_seconds: PositiveInt,
    ) -> VendorGrant:
        """Ask for management access to ``targets``. Returns a ``requested`` grant with an
        approval request, or raises with the reason; nothing is granted until approved and
        activated."""
        now = self._clock.now()
        session = self._sessions.get(reservation.id, tenant=principal.tenant)
        self._require_open(reservation.id)
        reservation = self.with_members(reservation)
        record = self._charters.approved_charter_for_reservation(reservation.id)
        charter = record.charter
        self._sessions.check_revision(session, revision)

        def denied(code: str, message: str, details: dict[str, Any]) -> VendorAccessDeniedError:
            self._emit(
                session.correlation_id,
                principal,
                "vendor.access.request",
                reservation.id,
                record.tenant,
                {"reason_code": code, **{k: v for k, v in details.items() if k != "violations"}},
                AuditOutcome.DENIED,
            )
            return VendorAccessDeniedError(message, code=code, details=details)

        decision = self._policy.authorize(
            principal,
            Action.VENDOR_MANAGEMENT_ACCESS,
            ResourceContext(
                tenant=record.tenant,
                resource_type="vendor_access",
                resource_id=reservation.id,
                site=reservation.site,
                reservation=reservation,
            ),
            at=now,
        )
        if decision.denied:
            self._emit(
                session.correlation_id,
                principal,
                "vendor.access.request",
                reservation.id,
                record.tenant,
                {"rules": list(decision.rule_ids)},
                AuditOutcome.DENIED,
            )
            decision.enforce()
        if not decision.needs_approval:  # pragma: no cover - the bundle never allows outright
            raise denied(
                V_NOT_APPROVED,
                "vendor management access is only ever granted with an approval",
                {},
            )
        if not targets:
            raise denied(V_UNAPPROVED, "no target named", {})
        if duration_seconds > charter.vendor.max_access_seconds:
            raise denied(
                V_DURATION,
                f"the requested duration exceeds the charter's "
                f"{charter.vendor.max_access_seconds}s",
                {"limit_seconds": charter.vendor.max_access_seconds},
            )
        violations = scope_violations(
            revision=revision,
            dut_nodes=charter.scope.dut_nodes,
            tenant=record.tenant,
            targets=targets,
        )
        if violations:
            raise denied(
                violations[0].code,
                "vendor management access is limited to approved DUT management ports in a "
                "separate management boundary: "
                + "; ".join(f"{v.target}: {v.code}" for v in violations),
                {
                    "violations": [v.to_data() for v in violations],
                    "codes": sorted({v.code for v in violations}),
                },
            )
        nodes = tuple(sorted({t.node for t in targets}))
        boundary = tuple(sorted({n for t in nodes for n in management_boundary(revision, t)}))
        latest = min(reservation.window.end, charter.window.end)
        if latest <= now:
            raise denied(V_EXPIRED, "the reservation or charter window has ended", {})
        grant_id = self._ids.new_id(IdPrefix.ACCESS_GRANT)
        digest = canonical_hash(
            {
                "reservation": reservation.id,
                "charter_hash": record.charter_hash,
                "principal": principal.id,
                "targets": nodes,
                "boundary": boundary,
                "seconds": duration_seconds,
            }
        )
        with self._lock:
            approval = self._approvals.request(
                requester=principal,
                subject_type=SUBJECT_VENDOR,
                subject_id=grant_id,
                subject_hash=digest,
                correlation_id=session.correlation_id,
                required_roles=decision.required_approver_roles,
                reason="just-in-time vendor management access",
            )
            grant = VendorGrant(
                id=grant_id,
                reservation_id=reservation.id,
                charter_id=charter.id,
                tenant=record.tenant,
                principal=principal.id,
                targets=nodes,
                boundary_nodes=boundary,
                requested_seconds=duration_seconds,
                latest_expiry=latest,
                requested_at=now,
                request_hash=digest,
                approval_request_id=approval.id,
                correlation_id=session.correlation_id,
            )
            self._store.insert(K_VENDOR_GRANT, grant.id, grant, group=reservation.id)
        self._emit(
            grant.correlation_id,
            principal,
            "vendor.access.request",
            grant.id,
            grant.tenant,
            {"targets": list(nodes), "seconds": duration_seconds, "approval": approval.id},
        )
        return grant

    def approve(self, grant_id: str, *, approver: Principal, role: Role) -> VendorGrant:
        """A required approver approves the exact request (T03 rules: not the requester)."""
        with self._lock:
            grant = self._load(grant_id, tenant=approver.tenant)
            self._require_open(grant.reservation_id)
            self._require_approval_request(grant)
            self._approvals.approve(
                grant.approval_request_id,  # type: ignore[arg-type]
                approver=approver,
                role=role,
                subject_hash=grant.request_hash,
            )
            self._emit(
                grant.correlation_id,
                approver,
                "vendor.access.approve",
                grant.id,
                grant.tenant,
                {"role": role.value},
            )
            return grant

    def activate(self, grant_id: str, *, actor: Principal) -> VendorGrant:
        """Start the access: approved, the charter still approved, the window still open.
        The grant then expires ``requested_seconds`` later (never past ``latest_expiry``).
        Activating an active grant returns it unchanged."""
        with self._lock:
            grant = self._load(grant_id, tenant=actor.tenant)
            if grant.status is VendorGrantStatus.ACTIVE:
                return grant
            self._require_open(grant.reservation_id)
            if grant.status is not VendorGrantStatus.REQUESTED:
                raise self._deny(
                    grant, actor, "vendor.access.activate", V_NOT_ACTIVE, grant.status.value
                )
            self._charters.approved_charter_for_reservation(grant.reservation_id)
            self._require_approval_request(grant)
            decision = self._approvals.evaluate(
                grant.approval_request_id,  # type: ignore[arg-type]
                principal=actor,
                subject_hash=grant.request_hash,
            )
            if not decision.allowed:
                raise self._deny(
                    grant, actor, "vendor.access.activate", V_NOT_APPROVED, decision.reasons[0]
                )
            now = self._clock.now()
            expiry = min(now + timedelta(seconds=grant.requested_seconds), grant.latest_expiry)
            if expiry <= now:
                raise self._deny(grant, actor, "vendor.access.activate", V_EXPIRED, "window ended")
            active = grant.evolve(
                status=VendorGrantStatus.ACTIVE, activated_at=now, expires_at=expiry
            )
            self._store.replace(K_VENDOR_GRANT, grant.id, active)
            self._emit(
                active.correlation_id,
                actor,
                "vendor.access.activate",
                active.id,
                active.tenant,
                {"expires_at": expiry.isoformat()},
            )
            return active

    # -- use -----------------------------------------------------------------------

    def check(self, grant_id: str, target: str, *, actor: Principal) -> VendorGrant:
        """Authorise one use of the access against ``target`` now, or raise.

        Denied: not active, expired (the grant is then marked expired), revoked, a target
        the grant does not cover (a generator, another tenant's node, ...), the principal
        is not the grantee, or the charter is no longer approved."""
        with self._lock:
            grant = self._load(grant_id, tenant=actor.tenant)
            action = "vendor.access.use"
            if actor.id != grant.principal:
                raise self._deny(grant, actor, action, V_NOT_GRANTED, "not the grantee")
            if grant.status is VendorGrantStatus.REVOKED:
                raise self._deny(grant, actor, action, V_REVOKED, "access was revoked")
            if grant.status is VendorGrantStatus.EXPIRED:
                raise self._deny(grant, actor, action, V_EXPIRED, "access has expired")
            if grant.status is not VendorGrantStatus.ACTIVE or grant.expires_at is None:
                raise self._deny(grant, actor, action, V_NOT_ACTIVE, "access is not active")
            now = self._clock.now()
            if grant.expires_at <= now:
                self._store.replace(
                    K_VENDOR_GRANT,
                    grant.id,
                    grant.evolve(
                        status=VendorGrantStatus.EXPIRED, revoked_at=now, revoked_by="system"
                    ),
                )
                raise self._deny(grant, actor, action, V_EXPIRED, "access has expired")
            try:
                self._charters.approved_charter_for_reservation(grant.reservation_id)
            except CharterNotApprovedError as exc:
                raise self._deny(grant, actor, action, V_NOT_APPROVED, exc.code) from exc
            if target not in grant.targets:
                raise self._deny(grant, actor, action, V_NOT_GRANTED, f"target {target}")
            return grant

    # -- revocation ----------------------------------------------------------------

    def revoke(self, grant_id: str, *, actor: Principal, reason: str) -> VendorGrant:
        """Revoke one grant now (idempotent). No prerequisites."""
        why = check_reason(reason)
        with self._lock:
            grant = self._load(grant_id, tenant=actor.tenant)
            return self._revoke(grant, actor.id, actor, why)

    def revoke_all(
        self, reservation_id: str, *, actor: Principal, reason: str
    ) -> tuple[VendorGrant, ...]:
        """Revoke every grant of a reservation that is not already ended; returns them."""
        why = check_reason(reason)
        with self._lock:
            revoked = []
            for grant in self._store.fetch_all(K_VENDOR_GRANT, VendorGrant, group=reservation_id):
                if grant.tenant != actor.tenant:
                    continue
                if grant.status in (VendorGrantStatus.REQUESTED, VendorGrantStatus.ACTIVE):
                    revoked.append(self._revoke(grant, actor.id, actor, why))
            self._end_members(reservation_id, actor)
            return tuple(revoked)

    def sweep_expired(self, *, actor: Principal) -> tuple[VendorGrant, ...]:
        """Mark every active grant past its expiry as expired."""
        with self._lock:
            now = self._clock.now()
            out = []
            for grant in self._store.fetch_all(K_VENDOR_GRANT, VendorGrant):
                if (
                    grant.tenant == actor.tenant
                    and grant.status is VendorGrantStatus.ACTIVE
                    and grant.expires_at is not None
                    and grant.expires_at <= now
                ):
                    ended = grant.evolve(
                        status=VendorGrantStatus.EXPIRED, revoked_at=now, revoked_by="system"
                    )
                    self._store.replace(K_VENDOR_GRANT, grant.id, ended)
                    self._emit(
                        ended.correlation_id,
                        actor,
                        "vendor.access.expire",
                        ended.id,
                        ended.tenant,
                        {},
                    )
                    out.append(ended)
            return tuple(out)

    def grants_for(self, reservation_id: str, *, tenant: str) -> tuple[VendorGrant, ...]:
        return tuple(
            g
            for g in self._store.fetch_all(K_VENDOR_GRANT, VendorGrant, group=reservation_id)
            if g.tenant == tenant
        )

    def get(self, grant_id: str, *, tenant: str) -> VendorGrant:
        return self._load(grant_id, tenant=tenant)

    # -- internals -----------------------------------------------------------------

    def _load(self, grant_id: str, *, tenant: str) -> VendorGrant:
        grant = self._store.fetch(K_VENDOR_GRANT, grant_id, VendorGrant)
        if grant is None or grant.tenant != tenant:
            raise VendorAccessDeniedError(
                "no such vendor access grant", code="vendor_grant_not_found", details={}
            )
        return grant

    @staticmethod
    def _require_approval_request(grant: VendorGrant) -> None:
        if grant.approval_request_id is None:  # pragma: no cover - always set at request
            raise VendorAccessDeniedError(
                "the grant has no approval request", code=V_NOT_APPROVED, details={}
            )

    def _end_members(self, reservation_id: str, actor: Principal) -> None:
        now = self._clock.now()
        for member in self._store.fetch_all(K_VENDOR_MEMBER, VendorMember, group=reservation_id):
            if member.tenant != actor.tenant or not member.active:
                continue
            ended = member.evolve(revoked_at=now, revoked_by=actor.id)
            self._store.replace(K_VENDOR_MEMBER, member.id, ended)
            self._emit(
                ended.correlation_id,
                actor,
                "vendor.member.revoke",
                ended.id,
                ended.tenant,
                {"principal": ended.principal},
            )

    def _revoke(self, grant: VendorGrant, by: str, actor: Principal, reason: str) -> VendorGrant:
        if grant.status in (VendorGrantStatus.REVOKED, VendorGrantStatus.EXPIRED):
            return grant
        now = self._clock.now()
        ended = grant.evolve(
            status=VendorGrantStatus.REVOKED, revoked_at=now, revoked_by=by, revoke_reason=reason
        )
        self._store.replace(K_VENDOR_GRANT, grant.id, ended)
        self._emit(
            ended.correlation_id,
            actor,
            "vendor.access.revoke",
            ended.id,
            ended.tenant,
            {"reason": reason},
        )
        return ended

    def _deny(
        self, grant: VendorGrant, actor: Principal, action: str, code: str, detail: str
    ) -> VendorAccessDeniedError:
        self._emit(
            grant.correlation_id,
            actor,
            action,
            grant.id,
            grant.tenant,
            {"reason_code": code, "detail": detail[:200]},
            AuditOutcome.DENIED,
        )
        return VendorAccessDeniedError(
            f"vendor access denied: {code}", code=code, details={"grant_id": grant.id}
        )

    def _emit(
        self,
        correlation_id: str,
        actor: Principal,
        action: str,
        subject_id: str,
        tenant: str,
        details: dict[str, Any],
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
    ) -> None:
        self._audit.emit(
            actor=actor.id,
            action=action,
            subject_type="vendor_member" if action.startswith("vendor.member") else "vendor_grant",
            subject_id=subject_id,
            tenant=tenant,
            correlation_id=correlation_id,
            outcome=outcome,
            details=details,
        )


__all__ = [
    "K_VENDOR_GRANT",
    "K_VENDOR_MEMBER",
    "SUBJECT_VENDOR",
    "VendorAccessService",
    "VendorMember",
    "VendorTargetRef",
    "Violation",
    "management_boundary",
    "scope_violations",
]
