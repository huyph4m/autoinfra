"""Reservation service (plan §4.2, §4.3 steps 2-3, §9 duplicate requests).

``reserve`` does, inside one store transaction and in this order:

1. idempotency: same tenant + key + identical request returns the existing reservation
   (whatever its state) and allocates nothing; a different request is rejected;
2. inventory checks: the site and every claimed resource exist, the window is in the
   future, avoids maintenance and does not outlive a claimed licence;
3. quota: the tenant's (and project's) peak concurrent usage plus this request must stay
   within its limit - checked before any lock or allocation is made;
4. exclusive locks: an overlapping held lock on the same DUT / generator port /
   appliance interface (a DUT covers its interfaces) is a conflict naming the holder;
   licences have a seat count;
5. site capacity: peak concurrent vCPU / memory / storage at the site stays within it;
6. allocations requested with the reservation.

Any failure rolls the whole transaction back, so a failed request leaves no lock or
allocation behind. Releasing, rejecting, revoking or expiring a reservation frees its
locks (they stop counting once it is no longer ``held``) and every live allocation it
holds, in one transaction, and nothing belonging to another reservation.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta
from typing import Any

from cyberrange.domain import (
    ApprovalStatus,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    PolicyDeniedError,
    QuotaRequest,
    Reservation,
    ResourceKind,
    ResourceLock,
    TimeWindow,
    ensure_utc,
    find_forbidden_content,
)
from cyberrange.inventory import accounting
from cyberrange.inventory.allocations import allocate_in, allocation_summary, release_all_in
from cyberrange.inventory.models import Inventory, Site
from cyberrange.inventory.quotas import ApprovalGate, QuotaLimits, RequireApproval
from cyberrange.inventory.records import (
    Allocation,
    ReservationRecord,
    ReservationRequest,
    ReservationState,
    ReserveResult,
    ResourceClaim,
    SiteAvailability,
)
from cyberrange.inventory.store import InventoryStore, InventoryTransaction

DEFAULT_APPROVAL_TIMEOUT = timedelta(hours=24)


def reservation_not_found(reservation_id: str) -> NotFoundError:
    return NotFoundError(
        f"no reservation {reservation_id!r}",
        code="reservation_not_found",
        details={"reservation_id": reservation_id},
    )


def _quota_of(site: Site, request: ReservationRequest) -> QuotaRequest:
    # A DUT is charged once however it is claimed: a direct DUT claim and an
    # appliance-interface claim on it both occupy the same device, so count the distinct
    # DUTs touched by either kind. Otherwise an appliance-interface claim would occupy a
    # DUT for free, letting a tenant with no DUT quota monopolise one (finding 2).
    duts: set[str] = set()
    for claim in request.resources:
        if claim.kind is ResourceKind.PHYSICAL_DUT:
            duts.add(claim.resource_id)
        elif claim.kind is ResourceKind.APPLIANCE_INTERFACE:
            duts.add(site.appliance_interface(claim.resource_id).dut)
    return QuotaRequest(
        vcpu=request.compute.vcpu,
        memory_mb=request.compute.memory_mb,
        storage_gb=request.compute.storage_gb,
        physical_duts=len(duts),
        generator_ports=request.count(ResourceKind.GENERATOR_PORT),
        licenses=request.count(ResourceKind.LICENSE),
        access_grants=len(request.access_grants),
    )


def _window_details(window: TimeWindow) -> dict[str, str]:
    return {"start": window.start.isoformat(), "end": window.end.isoformat()}


class ReservationService:
    """Time-window-aware reservations with locks, capacity, quotas and idempotency."""

    def __init__(
        self,
        *,
        inventory: Inventory,
        store: InventoryStore,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        quotas: QuotaLimits,
        approvals: ApprovalGate | None = None,
        approval_timeout: timedelta = DEFAULT_APPROVAL_TIMEOUT,
    ) -> None:
        if approval_timeout <= timedelta(0):
            raise DomainValidationError(
                "approval timeout must be positive", code="invalid_approval_timeout"
            )
        self._inventory = inventory
        self._store = store
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._quotas = quotas
        self._approvals = approvals if approvals is not None else RequireApproval()
        self._approval_timeout = approval_timeout

    # ------------------------------------------------------------------ audit

    def _emit(
        self,
        *,
        actor: str,
        action: str,
        subject_id: str,
        tenant: str | None,
        correlation_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type="reservation",
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details or {},
            )
        )

    def _emit_record(
        self,
        record: ReservationRecord,
        *,
        actor: str,
        action: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._emit(
            actor=actor,
            action=action,
            subject_id=record.id,
            tenant=record.tenant,
            correlation_id=record.reservation.correlation_id,
            details={"state": record.state.value, **(details or {})},
        )

    # ---------------------------------------------------------------- reserve

    def reserve(self, request: ReservationRequest, *, actor: str) -> ReserveResult:
        """Create a reservation atomically, or return the one for an identical replay."""
        if not isinstance(request, ReservationRequest):
            request = ReservationRequest.parse(request)
        correlation_id = request.correlation_id or self._ids.new_id(IdPrefix.CORRELATION)
        try:
            with self._store.transaction() as txn:
                if request.idempotency_key is not None:
                    prior = txn.find_by_idempotency_key(request.tenant, request.idempotency_key)
                    if prior is not None:
                        if prior.request_hash != request.fingerprint:
                            raise IdempotencyConflictError(
                                "idempotency key was already used for a different request",
                                details={"reservation_id": prior.id},
                            )
                        allocations = txn.allocations(reservation_id=prior.id, live_only=False)
                        replay = ReserveResult(record=prior, allocations=allocations, created=False)
                        return replay
                result = self._create(txn, request, correlation_id)
        except CyberRangeError as exc:
            self._emit(
                actor=actor,
                action="reservation.create",
                subject_id=request.idempotency_key or "unassigned",
                tenant=request.tenant,
                correlation_id=correlation_id,
                outcome=(
                    AuditOutcome.DENIED
                    if isinstance(exc, PolicyDeniedError)
                    else AuditOutcome.FAILURE
                ),
                details={"site": request.site, "error": exc.code, "error_details": _safe(exc)},
            )
            raise
        self._emit_record(
            result.record,
            actor=actor,
            action="reservation.create",
            details={
                "site": request.site,
                "window": _window_details(request.window),
                "approval_status": result.record.reservation.approval_status.value,
                "locks": [
                    {"kind": lk.kind.value, "resource": lk.resource_id}
                    for lk in result.record.reservation.locks
                ],
                "allocations": allocation_summary(result.allocations),
                "idempotency_key": request.idempotency_key,
            },
        )
        return result

    def _create(
        self, txn: InventoryTransaction, request: ReservationRequest, correlation_id: str
    ) -> ReserveResult:
        now = self._clock.now()
        site = self._inventory.site(request.site)
        if request.window.start < now:
            raise DomainValidationError(
                "reservation window starts in the past",
                code="window_in_past",
                details=_window_details(request.window),
            )
        self._check_request(site, request, now)
        quota = _quota_of(site, request)
        held_all = txn.reservations(state=ReservationState.HELD)
        held_site = tuple(r for r in held_all if r.site == site.name)
        occupancy = TimeWindow(
            start=request.window.start,
            end=request.window.end + timedelta(seconds=request.expiry.grace_seconds),
        )
        self._check_quota(request, quota, occupancy, held_all)
        locks = tuple(
            ResourceLock(
                kind=claim.kind,
                resource_id=claim.resource_id,
                site=site.name,
                window=request.window,
            )
            for claim in request.resources
        )
        self._check_locks(site, locks, occupancy, held_site)
        self._check_capacity(site, request, occupancy, held_site)
        approved = not self._approvals.requires_approval(request)
        reservation = Reservation.parse(
            dict(
                id=self._ids.new_id(IdPrefix.RESERVATION),
                tenant=request.tenant,
                owner=request.owner,
                project=request.project,
                site=site.name,
                topology_revision_id=request.topology_revision_id,
                window=request.window,
                quota=quota,
                locks=locks,
                access_grants=request.access_grants,
                approval_status=ApprovalStatus.APPROVED if approved else ApprovalStatus.PENDING,
                expiry=request.expiry,
                correlation_id=correlation_id,
                idempotency_key=request.idempotency_key,
                created_at=now,
            )
        )
        record = ReservationRecord.parse(
            dict(
                reservation=reservation,
                compute=request.compute,
                state=ReservationState.HELD,
                request_hash=request.fingerprint,
                updated_at=now,
                approval_deadline=None if approved else now + self._approval_timeout,
            )
        )
        txn.insert_reservation(record)
        results = allocate_in(
            txn,
            site=site,
            record=record,
            requests=request.allocations,
            clock=self._clock,
            ids=self._ids,
        )
        return ReserveResult(record=record, allocations=tuple(a for a, _ in results), created=True)

    # ----------------------------------------------------------------- checks

    def _check_request(self, site: Site, request: ReservationRequest, now: datetime) -> None:
        if request.window.end <= now:
            raise DomainValidationError(
                "reservation window has already ended",
                code="window_in_past",
                details=_window_details(request.window),
            )
        # Resources are held until the grace period ends, so the licence and maintenance
        # checks both look at the occupancy window (window + grace), not just the window.
        occupancy = TimeWindow(
            start=request.window.start,
            end=request.window.end + timedelta(seconds=request.expiry.grace_seconds),
        )
        for claim in request.resources:
            if not site.has_resource(claim.kind, claim.resource_id):
                raise NotFoundError(
                    f"site {site.name} has no {claim.kind.value} {claim.resource_id!r}",
                    code="resource_not_found",
                    details={
                        "site": site.name,
                        "kind": claim.kind.value,
                        "resource": claim.resource_id,
                    },
                )
            if claim.kind is ResourceKind.LICENSE:
                lic = site.license(claim.resource_id)
                if lic.expires_at is not None and lic.expires_at < occupancy.end:
                    raise PolicyDeniedError(
                        f"licence {lic.id} expires before the reservation ends",
                        code="license_expired",
                        details={"resource": lic.id, "expires_at": lic.expires_at.isoformat()},
                    )
        maintenance = site.maintenance_overlapping(occupancy)
        if maintenance:
            raise ConflictError(
                f"site {site.name} has maintenance during the requested window",
                code="site_maintenance",
                details={
                    "site": site.name,
                    "maintenance": [_window_details(m.window) for m in maintenance],
                },
            )

    def _check_quota(
        self,
        request: ReservationRequest,
        quota: QuotaRequest,
        occupancy: TimeWindow,
        held: Sequence[ReservationRecord],
        *,
        exclude: str | None = None,
    ) -> None:
        tenant_held = [r for r in held if r.tenant == request.tenant]
        limit = self._quotas.tenant_limit(request.tenant)
        if limit is None:
            raise PolicyDeniedError(
                f"no quota is defined for tenant {request.tenant}",
                code="quota_undefined",
                details={"tenant": request.tenant},
            )
        checks: list[tuple[str, QuotaRequest, QuotaRequest]] = [
            (
                "tenant",
                limit,
                accounting.tenant_peak_quota(occupancy, tenant_held, exclude=exclude),
            )
        ]
        if request.project is not None:
            project_limit = self._quotas.project_limit(request.tenant, request.project)
            if project_limit is not None:
                checks.append(
                    (
                        "project",
                        project_limit,
                        accounting.tenant_peak_quota(
                            occupancy, tenant_held, project=request.project, exclude=exclude
                        ),
                    )
                )
        for scope, lim, used in checks:
            over = used.plus(quota).exceeding(lim)
            if over:
                raise PolicyDeniedError(
                    f"{scope} quota exceeded for {', '.join(over)}",
                    code="quota_exceeded",
                    details={
                        "scope": scope,
                        "tenant": request.tenant,
                        "project": request.project,
                        "dimensions": list(over),
                        "limit": {d: getattr(lim, d) for d in over},
                        "in_use": {d: getattr(used, d) for d in over},
                        "requested": {d: getattr(quota, d) for d in over},
                    },
                )

    def _check_locks(
        self,
        site: Site,
        locks: Sequence[ResourceLock],
        occupancy: TimeWindow,
        held: Sequence[ReservationRecord],
        *,
        exclude: str | None = None,
    ) -> None:
        for lock in locks:
            claim = lock.evolve(window=occupancy)
            if lock.kind is ResourceKind.LICENSE:
                holders = accounting.license_holders(claim, held, exclude=exclude)
                seats = site.license(lock.resource_id).seats
                used = accounting.peak_count(occupancy, [hl.window for _, hl in holders])
                if used + 1 > seats:
                    raise ConflictError(
                        f"licence {lock.resource_id} has no free seat in the window",
                        code="license_seats_exhausted",
                        details={
                            "resource": lock.resource_id,
                            "seats": seats,
                            "holders": sorted({r.id for r, _ in holders}),
                        },
                    )
                continue
            conflicts = accounting.lock_conflicts(site, claim, held, exclude=exclude)
            if conflicts:
                holder, held_lock = conflicts[0]
                raise ConflictError(
                    f"{lock.kind.value} {lock.resource_id} is held by reservation {holder.id} "
                    "in an overlapping window",
                    code="lock_conflict",
                    details={
                        "kind": lock.kind.value,
                        "resource": lock.resource_id,
                        "holder": holder.id,
                        "holder_lock": {
                            "kind": held_lock.kind.value,
                            "resource": held_lock.resource_id,
                        },
                        "holder_window": _window_details(held_lock.window),
                        "holders": sorted({r.id for r, _ in conflicts}),
                    },
                )

    def _check_capacity(
        self,
        site: Site,
        request: ReservationRequest,
        occupancy: TimeWindow,
        held: Sequence[ReservationRecord],
        *,
        exclude: str | None = None,
    ) -> None:
        capacity = site.capacity
        used = accounting.site_peak_compute(occupancy, held, exclude=exclude)
        over = used.plus(request.compute).exceeding(capacity)
        if over:
            raise ConflictError(
                f"site {site.name} lacks capacity for {', '.join(over)} in the window",
                code="capacity_exceeded",
                details={
                    "site": site.name,
                    "dimensions": list(over),
                    "capacity": {d: getattr(capacity, d) for d in over},
                    "in_use": {d: getattr(used, d) for d in over},
                    "requested": {d: getattr(request.compute, d) for d in over},
                    "holders": sorted(
                        r.id for r in held if r.id != exclude and r.occupancy.overlaps(occupancy)
                    ),
                },
            )

    # ------------------------------------------------------------- lifecycle

    def _held(self, txn: InventoryTransaction, reservation_id: str) -> ReservationRecord:
        record = txn.get_reservation(reservation_id)
        if record is None:
            raise reservation_not_found(reservation_id)
        if not record.is_held:
            raise ConflictError(
                f"reservation {reservation_id} is already {record.state.value}",
                code="reservation_closed",
                details={"reservation_id": reservation_id, "state": record.state.value},
            )
        return record

    def _close(
        self,
        txn: InventoryTransaction,
        record: ReservationRecord,
        state: ReservationState,
        reason: str,
    ) -> tuple[ReservationRecord, tuple[Allocation, ...]]:
        now = self._clock.now()
        approval = {
            ReservationState.EXPIRED: ApprovalStatus.EXPIRED,
            ReservationState.REJECTED: ApprovalStatus.REJECTED,
            ReservationState.REVOKED: ApprovalStatus.REVOKED,
        }.get(state, record.reservation.approval_status)
        closed = record.evolve(
            reservation=record.reservation.evolve(approval_status=approval),
            state=state,
            updated_at=now,
            closed_at=now,
            close_reason=reason,
        )
        released = release_all_in(txn, record.id, self._clock)
        txn.update_reservation(closed)
        return closed, released

    def _check_reason(self, reservation_id: str, *, actor: str, action: str, reason: str) -> None:
        """Reject a secret- or command-shaped close reason before it is ever persisted.

        The record stores ``reason`` verbatim, so it must pass the same domain screen as any
        free-form field. Screening here (before the transaction) keeps a forbidden reason
        out of storage entirely and audits the rejection; the reason itself is never echoed
        into the error or the audit event (finding 3, safety invariant 8).
        """
        findings = find_forbidden_content({"reason": reason})
        if not findings:
            return
        code = findings[0][0]
        self._emit(
            actor=actor,
            action=action,
            subject_id=reservation_id,
            tenant=None,
            correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
            outcome=AuditOutcome.FAILURE,
            details={"reservation_id": reservation_id, "error": code},
        )
        raise DomainValidationError(
            "reason contains secret-like or command-like content",
            code=code,
            details={"reservation_id": reservation_id},
        )

    def _finish(
        self,
        reservation_id: str,
        state: ReservationState,
        *,
        actor: str,
        action: str,
        reason: str,
        require: ApprovalStatus | None = None,
    ) -> ReservationRecord:
        self._check_reason(reservation_id, actor=actor, action=action, reason=reason)
        with self._store.transaction() as txn:
            record = self._held(txn, reservation_id)
            if require is not None and record.reservation.approval_status is not require:
                raise ConflictError(
                    f"reservation {reservation_id} is "
                    f"{record.reservation.approval_status.value}, not {require.value}",
                    code="invalid_approval_state",
                    details={
                        "reservation_id": reservation_id,
                        "approval_status": record.reservation.approval_status.value,
                    },
                )
            closed, released = self._close(txn, record, state, reason)
        self._emit_record(
            closed,
            actor=actor,
            action=action,
            details={
                "reason": reason,
                "released_locks": [
                    {"kind": lk.kind.value, "resource": lk.resource_id}
                    for lk in closed.reservation.locks
                ],
                "released_allocations": allocation_summary(released),
            },
        )
        return closed

    def approve(self, reservation_id: str, *, actor: str) -> ReservationRecord:
        """Approve a pending, held, unexpired reservation."""
        with self._store.transaction() as txn:
            record = self._held(txn, reservation_id)
            status = record.reservation.approval_status
            if status is not ApprovalStatus.PENDING:
                raise ConflictError(
                    f"reservation {reservation_id} is {status.value}, not pending",
                    code="invalid_approval_state",
                    details={"reservation_id": reservation_id, "approval_status": status.value},
                )
            if self._due(record, self._clock.now()):
                raise ConflictError(
                    f"reservation {reservation_id} has expired",
                    code="reservation_expired",
                    details={"reservation_id": reservation_id},
                )
            approved = record.evolve(
                reservation=record.reservation.evolve(approval_status=ApprovalStatus.APPROVED),
                updated_at=self._clock.now(),
                approval_deadline=None,
            )
            txn.update_reservation(approved)
        self._emit_record(approved, actor=actor, action="reservation.approve")
        return approved

    def reject(self, reservation_id: str, *, actor: str, reason: str) -> ReservationRecord:
        """Reject a pending reservation; frees everything it held."""
        return self._finish(
            reservation_id,
            ReservationState.REJECTED,
            actor=actor,
            action="reservation.reject",
            reason=reason,
            require=ApprovalStatus.PENDING,
        )

    def revoke(self, reservation_id: str, *, actor: str, reason: str) -> ReservationRecord:
        """Revoke an approved reservation; frees everything it held."""
        return self._finish(
            reservation_id,
            ReservationState.REVOKED,
            actor=actor,
            action="reservation.revoke",
            reason=reason,
            require=ApprovalStatus.APPROVED,
        )

    def release(
        self, reservation_id: str, *, actor: str, reason: str = "released by owner"
    ) -> ReservationRecord:
        """Release a held reservation; a second release is ``reservation_closed``."""
        return self._finish(
            reservation_id,
            ReservationState.RELEASED,
            actor=actor,
            action="reservation.release",
            reason=reason,
        )

    def extend(self, reservation_id: str, *, new_end: datetime, actor: str) -> ReservationRecord:
        """Move the end of an approved reservation later, if everything still fits (D14).

        Capacity, quota, exclusive locks, licence seats and maintenance are re-checked over
        the *added* time only (from the end of the current occupancy to the end of the new
        one): what the reservation already holds was admitted when it was made and is not
        counted against itself. On any conflict the transaction rolls back, the reservation
        is exactly as it was, and the error names the holder(s) (``details["holder"]`` /
        ``details["holders"]``). The reservation's ``expiry.max_extensions`` policy is
        enforced, and an extension is allowed until the grace period has ended (so one made
        while the range is expiring, before teardown, succeeds). Failures are audited.
        """
        new_end = ensure_utc(new_end)
        try:
            extended = self._extend(reservation_id, new_end)
        except CyberRangeError as exc:
            record = self._peek(reservation_id)
            self._emit(
                actor=actor,
                action="reservation.extend",
                subject_id=reservation_id,
                tenant=record.tenant if record is not None else None,
                correlation_id=(
                    record.reservation.correlation_id
                    if record is not None
                    else self._ids.new_id(IdPrefix.CORRELATION)
                ),
                outcome=(
                    AuditOutcome.DENIED
                    if isinstance(exc, PolicyDeniedError)
                    else AuditOutcome.FAILURE
                ),
                details={
                    "new_end": new_end.isoformat(),
                    "error": exc.code,
                    "error_details": _safe(exc),
                },
            )
            raise
        self._emit_record(
            extended,
            actor=actor,
            action="reservation.extend",
            details={
                "window": _window_details(extended.reservation.window),
                "extensions": extended.extensions,
            },
        )
        return extended

    def _peek(self, reservation_id: str) -> ReservationRecord | None:
        with self._store.transaction() as txn:
            return txn.get_reservation(reservation_id)

    def _extend(self, reservation_id: str, new_end: datetime) -> ReservationRecord:
        with self._store.transaction() as txn:
            record = self._held(txn, reservation_id)
            res = record.reservation
            if res.approval_status is not ApprovalStatus.APPROVED:
                raise ConflictError(
                    f"reservation {reservation_id} is not approved",
                    code="invalid_approval_state",
                    details={"reservation_id": reservation_id},
                )
            if self._due(record, self._clock.now()):
                raise ConflictError(
                    f"reservation {reservation_id} has expired",
                    code="reservation_expired",
                    details={"reservation_id": reservation_id},
                )
            if record.extensions >= res.expiry.max_extensions:
                raise PolicyDeniedError(
                    f"reservation {reservation_id} has no extensions left",
                    code="extension_limit",
                    details={
                        "reservation_id": reservation_id,
                        "max_extensions": res.expiry.max_extensions,
                        "extensions": record.extensions,
                    },
                )
            if new_end <= res.window.end:
                raise DomainValidationError(
                    "an extension must end later than the current window",
                    code="extension_not_later",
                )
            site = self._inventory.site(record.site)
            window = TimeWindow(start=res.window.start, end=new_end)
            request = ReservationRequest(
                tenant=res.tenant,
                owner=res.owner,
                project=res.project,
                site=record.site,
                window=window,
                compute=record.compute,
                resources=tuple(
                    ResourceClaim(kind=lk.kind, resource_id=lk.resource_id) for lk in res.locks
                ),
                access_grants=res.access_grants,
                expiry=res.expiry,
            )
            grace = timedelta(seconds=res.expiry.grace_seconds)
            added = TimeWindow(start=res.window.end + grace, end=new_end + grace)
            self._check_added_time(site, request, added)
            held_all = txn.reservations(state=ReservationState.HELD)
            held_site = tuple(r for r in held_all if r.site == site.name)
            self._check_quota(request, res.quota, added, held_all, exclude=record.id)
            locks = tuple(lk.evolve(window=window) for lk in res.locks)
            self._check_locks(site, locks, added, held_site, exclude=record.id)
            self._check_capacity(site, request, added, held_site, exclude=record.id)
            extended = record.evolve(
                reservation=res.evolve(window=window, locks=locks),
                extensions=record.extensions + 1,
                updated_at=self._clock.now(),
            )
            txn.update_reservation(extended)
        return extended

    def _check_added_time(self, site: Site, request: ReservationRequest, added: TimeWindow) -> None:
        """Resource existence, licence expiry and maintenance over the added time only."""
        for claim in request.resources:
            if not site.has_resource(claim.kind, claim.resource_id):
                raise NotFoundError(
                    f"site {site.name} has no {claim.kind.value} {claim.resource_id!r}",
                    code="resource_not_found",
                    details={
                        "site": site.name,
                        "kind": claim.kind.value,
                        "resource": claim.resource_id,
                    },
                )
            if claim.kind is ResourceKind.LICENSE:
                lic = site.license(claim.resource_id)
                if lic.expires_at is not None and lic.expires_at < added.end:
                    raise PolicyDeniedError(
                        f"licence {lic.id} expires before the extension ends",
                        code="license_expired",
                        details={"resource": lic.id, "expires_at": lic.expires_at.isoformat()},
                    )
        maintenance = site.maintenance_overlapping(added)
        if maintenance:
            raise ConflictError(
                f"site {site.name} has maintenance during the added time",
                code="site_maintenance",
                details={
                    "site": site.name,
                    "maintenance": [_window_details(m.window) for m in maintenance],
                },
            )

    def _due(self, record: ReservationRecord, now: datetime) -> bool:
        if record.reservation.is_expired_at(now):
            return True
        return record.approval_deadline is not None and now >= record.approval_deadline

    def expire_due(
        self, *, actor: str = "system", only: Collection[str] | None = None
    ) -> tuple[ReservationRecord, ...]:
        """Expire every held reservation past its expiry or approval deadline.

        With ``only``, expire at most those reservation IDs (each still has to be due), so a
        caller that revoked access for an exact set of due reservations never expires one it
        did not revoke.
        """
        now = self._clock.now()
        allowed = None if only is None else frozenset(only)
        expired: list[tuple[ReservationRecord, tuple[Allocation, ...]]] = []
        with self._store.transaction() as txn:
            for record in txn.reservations(state=ReservationState.HELD):
                if allowed is not None and record.reservation.id not in allowed:
                    continue
                if self._due(record, now):
                    reason = (
                        "approval deadline passed"
                        if record.reservation.approval_status is ApprovalStatus.PENDING
                        and not record.reservation.is_expired_at(now)
                        else "reservation window and grace period ended"
                    )
                    expired.append(self._close(txn, record, ReservationState.EXPIRED, reason))
        for closed, released in expired:
            self._emit_record(
                closed,
                actor=actor,
                action="reservation.expire",
                details={
                    "reason": closed.close_reason,
                    "released_allocations": allocation_summary(released),
                },
            )
        return tuple(closed for closed, _ in expired)

    # ------------------------------------------------------------------ reads

    def get(self, reservation_id: str, *, tenant: str | None = None) -> ReservationRecord:
        """The reservation; with ``tenant``, another tenant's reservation is not found."""
        with self._store.transaction() as txn:
            record = txn.get_reservation(reservation_id)
        if record is None or (tenant is not None and record.tenant != tenant):
            raise reservation_not_found(reservation_id)
        return record

    def list(
        self,
        *,
        tenant: str | None = None,
        site: str | None = None,
        state: ReservationState | None = None,
    ) -> tuple[ReservationRecord, ...]:
        with self._store.transaction() as txn:
            return txn.reservations(tenant=tenant, site=site, state=state)

    def allocations(
        self, reservation_id: str, *, include_released: bool = False
    ) -> tuple[Allocation, ...]:
        with self._store.transaction() as txn:
            if txn.get_reservation(reservation_id) is None:
                raise reservation_not_found(reservation_id)
            return txn.allocations(reservation_id=reservation_id, live_only=not include_released)

    def availability(self, site: str, window: TimeWindow) -> SiteAvailability:
        """What is still free at ``site`` during ``window``."""
        site_model = self._inventory.site(site)
        with self._store.transaction() as txn:
            held = txn.reservations(site=site, state=ReservationState.HELD)
        return accounting.availability(site_model, window, held)


def _safe(exc: CyberRangeError) -> dict[str, Any]:
    """Error details for audit: only JSON-safe scalars, lists and maps."""

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {str(k): clean(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [clean(v) for v in value]
        if isinstance(value, str | bool | int | float) or value is None:
            return value
        return str(value)

    return clean(exc.details)
