"""Allocation service: IPAM subnets, VLAN/VXLAN IDs, VRF and DNS names per reservation.

Every allocation belongs to a *held* reservation at that reservation's site. A batch of
requests is all-or-nothing (one store transaction). Repeating a request with the same
reservation, kind and purpose returns the existing live allocation when the request is
identical and raises :class:`~cyberrange.domain.IdempotencyConflictError` otherwise.
Releasing returns the value to its pool; releasing twice is a ``ConflictError``.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping, Sequence
from typing import Any

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    CyberRangeError,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    NotFoundError,
)
from cyberrange.inventory import ipam
from cyberrange.inventory.models import Inventory, Site
from cyberrange.inventory.records import (
    Allocation,
    AllocationKind,
    AllocationRequest,
    ReservationRecord,
)
from cyberrange.inventory.store import InventoryStore, InventoryTransaction


def allocation_not_found(allocation_id: str) -> NotFoundError:
    return NotFoundError(
        f"no allocation {allocation_id!r}",
        code="allocation_not_found",
        details={"allocation_id": allocation_id},
    )


def check_holds(record: ReservationRecord, clock: Clock) -> None:
    """Allocations may only be made for a reservation that holds resources right now."""
    if not record.is_held:
        raise ConflictError(
            f"reservation {record.id} is {record.state.value}",
            code="reservation_not_held",
            details={"reservation_id": record.id, "state": record.state.value},
        )
    if record.reservation.is_expired_at(clock.now()):
        raise ConflictError(
            f"reservation {record.id} has expired",
            code="reservation_expired",
            details={"reservation_id": record.id},
        )


def _value_for(
    txn: InventoryTransaction, site: Site, record: ReservationRecord, request: AllocationRequest
) -> tuple[str, str | None]:
    """The value to allocate and the IP pool it came from (subnets only)."""
    live = txn.allocations(site=site.name, kind=request.kind)
    if request.kind is AllocationKind.SUBNET:
        used = [ipaddress.ip_network(a.value) for a in live]
        pool, subnet = ipam.choose_subnet(site, record.tenant, request, used)
        return str(subnet), pool.name
    if request.kind is AllocationKind.VLAN:
        vlan = ipam.choose_id(
            site.range_vlans, (a.number for a in live), request.vlan, what="vlan", site=site.name
        )
        return str(vlan), None
    if request.kind is AllocationKind.VXLAN:
        vni = ipam.choose_id(
            site.network.vxlan_vnis,
            (a.number for a in live),
            request.vni,
            what="vni",
            site=site.name,
        )
        return str(vni), None
    if request.kind is AllocationKind.VRF:
        return ipam.choose_vrf(site, record.id, request.purpose, [a.value for a in live]), None
    if request.label is None:  # unreachable: AllocationRequest requires it
        raise InvariantViolationError("dns_name request without a label", code="invalid_request")
    return ipam.choose_dns_name(site, record.id, request.label, [a.value for a in live]), None


def allocate_in(
    txn: InventoryTransaction,
    *,
    site: Site,
    record: ReservationRecord,
    requests: Sequence[AllocationRequest],
    clock: Clock,
    ids: IdFactory,
) -> tuple[tuple[Allocation, bool], ...]:
    """Allocate ``requests`` inside ``txn``; each result says whether it is new.

    Raises on the first failure; the caller's transaction then rolls everything back.
    """
    check_holds(record, clock)
    results: list[tuple[Allocation, bool]] = []
    ordered = sorted(requests, key=lambda r: (r.kind, r.purpose))
    keys = [(r.kind, r.purpose) for r in ordered]
    if len(keys) != len(set(keys)):
        raise IdempotencyConflictError(
            "two requests in one batch share a kind and purpose",
            code="duplicate_allocation_purpose",
        )
    existing = {
        (a.kind, a.purpose): a for a in txn.allocations(reservation_id=record.id, live_only=True)
    }
    for request in ordered:
        fingerprint = request.fingerprint
        prior = existing.get((request.kind, request.purpose))
        if prior is not None:
            if prior.request_hash != fingerprint:
                raise IdempotencyConflictError(
                    f"{request.kind.value} allocation {request.purpose!r} already exists "
                    "with a different request",
                    details={"allocation_id": prior.id, "purpose": request.purpose},
                )
            results.append((prior, False))
            continue
        value, pool = _value_for(txn, site, record, request)
        allocation = Allocation.parse(
            dict(
                id=ids.new_id(IdPrefix.ALLOCATION),
                reservation_id=record.id,
                tenant=record.tenant,
                site=site.name,
                kind=request.kind,
                purpose=request.purpose,
                value=value,
                pool=pool,
                plane=request.plane,
                request_hash=fingerprint,
                allocated_at=clock.now(),
            )
        )
        txn.insert_allocation(allocation)
        results.append((allocation, True))
    return tuple(results)


def release_all_in(
    txn: InventoryTransaction, reservation_id: str, clock: Clock
) -> tuple[Allocation, ...]:
    """Release every live allocation of a reservation (and nothing else)."""
    released = []
    now = clock.now()
    for allocation in txn.allocations(reservation_id=reservation_id, live_only=True):
        done = allocation.evolve(released_at=now)
        txn.update_allocation(done)
        released.append(done)
    return tuple(released)


def allocation_summary(allocations: Sequence[Allocation]) -> list[dict[str, Any]]:
    """Audit-friendly listing (IDs, kinds, values; never anything secret)."""
    return [
        {"id": a.id, "kind": a.kind.value, "purpose": a.purpose, "value": a.value}
        for a in allocations
    ]


class AllocationService:
    """Allocate and release network resources for held reservations."""

    def __init__(
        self,
        *,
        inventory: Inventory,
        store: InventoryStore,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._inventory = inventory
        self._store = store
        self._clock = clock
        self._ids = ids
        self._audit = audit

    def _emit(
        self,
        *,
        actor: str,
        action: str,
        record: ReservationRecord | None,
        subject_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: dict[str, Any],
    ) -> None:
        correlation = (
            record.reservation.correlation_id
            if record is not None
            else self._ids.new_id(IdPrefix.CORRELATION)
        )
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type="allocation",
                subject_id=subject_id,
                tenant=record.tenant if record is not None else None,
                correlation_id=correlation,
                outcome=outcome,
                details=details,
            )
        )

    def allocate(
        self,
        reservation_id: str,
        requests: Sequence[AllocationRequest | Mapping[str, Any]],
        *,
        actor: str,
    ) -> tuple[Allocation, ...]:
        """Allocate every request atomically (all or nothing), in (kind, purpose) order.

        Requests may be given as :class:`AllocationRequest` or as plain mappings (parsed
        with ``extra="forbid"``).
        """
        parsed = [
            r if isinstance(r, AllocationRequest) else AllocationRequest.parse(r) for r in requests
        ]
        record: ReservationRecord | None = None
        try:
            with self._store.transaction() as txn:
                record = txn.get_reservation(reservation_id)
                if record is None:
                    raise NotFoundError(
                        f"no reservation {reservation_id!r}",
                        code="reservation_not_found",
                        details={"reservation_id": reservation_id},
                    )
                site = self._inventory.site(record.site)
                results = allocate_in(
                    txn,
                    site=site,
                    record=record,
                    requests=parsed,
                    clock=self._clock,
                    ids=self._ids,
                )
        except CyberRangeError as exc:
            self._emit(
                actor=actor,
                action="allocation.allocate",
                record=record,
                subject_id=reservation_id,
                outcome=AuditOutcome.FAILURE,
                details={"reservation_id": reservation_id, "error": exc.code},
            )
            raise
        created = [a for a, new in results if new]
        if created:
            self._emit(
                actor=actor,
                action="allocation.allocate",
                record=record,
                subject_id=reservation_id,
                details={
                    "reservation_id": reservation_id,
                    "allocations": allocation_summary(created),
                },
            )
        return tuple(a for a, _ in results)

    def release(
        self, allocation_id: str, *, actor: str, expected_reservation_id: str | None = None
    ) -> Allocation:
        """Return one allocation to its pool. A second release is ``allocation_released``.

        ``expected_reservation_id`` guards against releasing something outside the caller's
        run: when given and it does not match the allocation's reservation, the release is
        refused (``allocation_reservation_mismatch``) and nothing is freed. T13 compensation
        passes it so teardown only touches resources recorded for its reservation
        (safety invariant 3).
        """
        with self._store.transaction() as txn:
            allocation = txn.get_allocation(allocation_id)
            if allocation is None:
                raise allocation_not_found(allocation_id)
            if (
                expected_reservation_id is not None
                and allocation.reservation_id != expected_reservation_id
            ):
                raise ConflictError(
                    f"allocation {allocation_id} belongs to reservation "
                    f"{allocation.reservation_id}, not {expected_reservation_id}",
                    code="allocation_reservation_mismatch",
                    details={
                        "allocation_id": allocation_id,
                        "reservation_id": allocation.reservation_id,
                        "expected_reservation_id": expected_reservation_id,
                    },
                )
            if not allocation.is_live:
                raise ConflictError(
                    f"allocation {allocation_id} was already released",
                    code="allocation_released",
                    details={"allocation_id": allocation_id},
                )
            record = txn.get_reservation(allocation.reservation_id)
            done = allocation.evolve(released_at=self._clock.now())
            txn.update_allocation(done)
        self._emit(
            actor=actor,
            action="allocation.release",
            record=record,
            subject_id=allocation_id,
            details={
                "reservation_id": allocation.reservation_id,
                "allocations": allocation_summary([done]),
            },
        )
        return done

    def get(self, allocation_id: str) -> Allocation:
        with self._store.transaction() as txn:
            allocation = txn.get_allocation(allocation_id)
        if allocation is None:
            raise allocation_not_found(allocation_id)
        return allocation

    def list(
        self,
        *,
        reservation_id: str | None = None,
        site: str | None = None,
        kind: AllocationKind | None = None,
        include_released: bool = False,
    ) -> tuple[Allocation, ...]:
        with self._store.transaction() as txn:
            return txn.allocations(
                reservation_id=reservation_id,
                site=site,
                kind=kind,
                live_only=not include_released,
            )
