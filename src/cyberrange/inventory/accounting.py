"""Time-window-aware accounting: peak usage, lock conflicts, licence seats, availability.

Usage is counted over each held reservation's *occupancy* window (its window plus the
grace period of its expiry policy), so resources stay accounted until expiry processing
can actually release them. Peak usage over a window is exact: it is evaluated at every
point where some overlapping reservation starts, which is where usage can increase.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from cyberrange.domain import QuotaRequest, ResourceKind, ResourceLock, TimeWindow
from cyberrange.inventory.models import Capacity, Site
from cyberrange.inventory.records import ReservationRecord, SiteAvailability

_QUOTA_FIELDS = tuple(sorted(QuotaRequest.model_fields))


def _sum(quotas: Iterable[QuotaRequest]) -> QuotaRequest:
    total = QuotaRequest()
    for quota in quotas:
        total = total.plus(quota)
    return total


def _max(a: QuotaRequest, b: QuotaRequest) -> QuotaRequest:
    return QuotaRequest(**{f: max(getattr(a, f), getattr(b, f)) for f in _QUOTA_FIELDS})


def peak_usage(
    window: TimeWindow, usages: Sequence[tuple[TimeWindow, QuotaRequest]]
) -> QuotaRequest:
    """Per-dimension maximum of concurrent usage at any instant of ``window``."""
    relevant = [(w, q) for w, q in usages if w.overlaps(window)]
    points = sorted({window.start} | {max(w.start, window.start) for w, _ in relevant})
    peak = QuotaRequest()
    for point in points:
        peak = _max(peak, _sum(q for w, q in relevant if w.start <= point < w.end))
    return peak


def peak_count(window: TimeWindow, windows: Sequence[TimeWindow]) -> int:
    """Maximum number of ``windows`` active at any instant of ``window``."""
    relevant = [w for w in windows if w.overlaps(window)]
    points = sorted({window.start} | {max(w.start, window.start) for w in relevant})
    return max((sum(1 for w in relevant if w.start <= p < w.end) for p in points), default=0)


def _capacity_of(quota: QuotaRequest) -> Capacity:
    return Capacity(vcpu=quota.vcpu, memory_mb=quota.memory_mb, storage_gb=quota.storage_gb)


def site_peak_compute(
    window: TimeWindow, held: Sequence[ReservationRecord], *, exclude: str | None = None
) -> Capacity:
    usages = [(r.occupancy, r.reservation.quota) for r in held if r.id != exclude]
    return _capacity_of(peak_usage(window, usages))


def tenant_peak_quota(
    window: TimeWindow,
    held: Sequence[ReservationRecord],
    *,
    project: str | None = None,
    exclude: str | None = None,
) -> QuotaRequest:
    usages = [
        (r.occupancy, r.reservation.quota)
        for r in held
        if r.id != exclude and (project is None or r.reservation.project == project)
    ]
    return peak_usage(window, usages)


def _with_window(lock: ResourceLock, window: TimeWindow) -> ResourceLock:
    return lock.evolve(window=window)


def _held_locks(
    held: Sequence[ReservationRecord], exclude: str | None
) -> list[tuple[ReservationRecord, ResourceLock]]:
    """Every lock of every held reservation, widened to the holder's occupancy window."""
    return [
        (record, _with_window(lock, record.occupancy))
        for record in held
        if record.id != exclude
        for lock in record.reservation.locks
    ]


def _covers(site: Site, holder: ResourceLock, claim: ResourceLock) -> bool:
    """True if two locks name the same resource, counting a DUT as covering its interfaces."""
    if holder.same_resource(claim):
        return True
    pair = {holder.kind, claim.kind}
    if pair != {ResourceKind.PHYSICAL_DUT, ResourceKind.APPLIANCE_INTERFACE}:
        return False
    dut, iface = (holder, claim) if holder.kind is ResourceKind.PHYSICAL_DUT else (claim, holder)
    return site.appliance_interface(iface.resource_id).dut == dut.resource_id


def lock_conflicts(
    site: Site,
    claim: ResourceLock,
    held: Sequence[ReservationRecord],
    *,
    exclude: str | None = None,
) -> tuple[tuple[ReservationRecord, ResourceLock], ...]:
    """Held locks that conflict with an exclusive ``claim`` (licences excluded)."""
    found = []
    for record, lock in _held_locks(held, exclude):
        if lock.kind is ResourceKind.LICENSE or claim.kind is ResourceKind.LICENSE:
            continue
        if _covers(site, lock, claim) and lock.window.overlaps(claim.window):
            found.append((record, lock))
    return tuple(sorted(found, key=lambda pair: (pair[1].window.start, pair[0].id)))


def license_holders(
    claim: ResourceLock, held: Sequence[ReservationRecord], *, exclude: str | None = None
) -> tuple[tuple[ReservationRecord, ResourceLock], ...]:
    found = [
        (record, lock)
        for record, lock in _held_locks(held, exclude)
        if lock.kind is ResourceKind.LICENSE
        and lock.same_resource(claim)
        and lock.window.overlaps(claim.window)
    ]
    return tuple(sorted(found, key=lambda pair: (pair[1].window.start, pair[0].id)))


def availability(
    site: Site, window: TimeWindow, held: Sequence[ReservationRecord]
) -> SiteAvailability:
    """Free capacity, free lockable resources and free licence seats for ``window``."""
    capacity = site.capacity
    free_capacity = capacity.minus(site_peak_compute(window, held))
    free: dict[ResourceKind, tuple[str, ...]] = {}
    for kind in (
        ResourceKind.PHYSICAL_DUT,
        ResourceKind.APPLIANCE_INTERFACE,
        ResourceKind.GENERATOR_PORT,
    ):
        free[kind] = tuple(
            rid
            for rid in site.resource_ids(kind)
            if not lock_conflicts(
                site, ResourceLock(kind=kind, resource_id=rid, site=site.name, window=window), held
            )
        )
    seats: dict[str, int] = {}
    for lic in site.licenses:
        claim = ResourceLock(
            kind=ResourceKind.LICENSE, resource_id=lic.id, site=site.name, window=window
        )
        used = peak_count(window, [lock.window for _, lock in license_holders(claim, held)])
        expired = lic.expires_at is not None and lic.expires_at < window.end
        seats[lic.id] = 0 if expired else max(0, lic.seats - used)
    free[ResourceKind.LICENSE] = tuple(sorted(lid for lid, n in seats.items() if n > 0))
    return SiteAvailability(
        site=site.name,
        window=window,
        capacity=capacity,
        free_capacity=free_capacity,
        free_resources=free,
        free_license_seats=seats,
        maintenance_conflict=bool(site.maintenance_overlapping(window)),
    )
