"""Pure allocation algorithms: subnets from pools, IDs from ranges, VRF and DNS names.

Each function takes the site description and the values already in use and returns the
value to hand out, or raises a structured error. All choices are deterministic (lowest
free address/ID, pools by name), so the same state always yields the same allocation.
Persistence, idempotency and atomicity are the services' job (``allocations.py``).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    InvariantViolationError,
    PolicyDeniedError,
)
from cyberrange.inventory.models import IdRange, IpPool, Site
from cyberrange.inventory.records import AllocationRequest

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def _interval(network: IpNetwork) -> tuple[int, int]:
    start = int(network.network_address)
    return start, start + network.num_addresses


def _align_up(value: int, size: int) -> int:
    return -(-value // size) * size


def first_free_subnet(
    pool: IpNetwork, prefix_length: int, used: Iterable[IpNetwork]
) -> IpNetwork | None:
    """Lowest ``/prefix_length`` inside ``pool`` that overlaps nothing in ``used``.

    Runs in ``O(n log n)`` in the number of used prefixes, independent of pool size.
    """
    if not pool.prefixlen <= prefix_length <= pool.max_prefixlen:
        return None
    size = 1 << (pool.max_prefixlen - prefix_length)
    low, high = _interval(pool)
    intervals = sorted(
        _interval(net) for net in used if net.version == pool.version and net.overlaps(pool)
    )
    candidate = low
    for start, end in intervals:
        if end <= candidate:
            continue
        if candidate + size <= start:
            break
        candidate = _align_up(end, size)
    if candidate + size > high:
        return None
    return ipaddress.ip_network((candidate, prefix_length))


def _prefix_length(request: AllocationRequest) -> int:
    if request.prefix_length is None:  # unreachable: AllocationRequest requires it
        raise InvariantViolationError(
            "subnet request without prefix length", code="invalid_request"
        )
    return request.prefix_length


def eligible_pools(site: Site, tenant: str, request: AllocationRequest) -> tuple[IpPool, ...]:
    """Pools of the requested plane that serve ``tenant`` and allow the prefix length."""
    pools = [
        pool
        for pool in site.network.ip_pools
        if pool.plane is request.plane
        and pool.serves(tenant)
        and (request.pool is None or pool.name == request.pool)
    ]
    if not pools:
        raise PolicyDeniedError(
            f"no IP pool at site {site.name} serves tenant {tenant} on plane "
            f"{request.plane.value if request.plane else '?'}",
            code="no_eligible_pool",
            details={
                "site": site.name,
                "plane": request.plane.value if request.plane else None,
                "pool": request.pool,
            },
        )
    prefix_length = _prefix_length(request)
    fitting = [p for p in pools if p.prefix_bounds[0] <= prefix_length <= p.prefix_bounds[1]]
    if not fitting:
        raise DomainValidationError(
            f"prefix length /{prefix_length} is outside the bounds of every eligible pool",
            code="prefix_length_not_allowed",
            details={
                "prefix_length": prefix_length,
                "pools": {p.name: list(p.prefix_bounds) for p in pools},
            },
        )
    return tuple(fitting)


def choose_subnet(
    site: Site, tenant: str, request: AllocationRequest, used: Sequence[IpNetwork]
) -> tuple[IpPool, IpNetwork]:
    """Pick (or verify a requested) subnet; never overlaps anything in ``used``."""
    pools = eligible_pools(site, tenant, request)
    if request.subnet is not None:
        wanted = ipaddress.ip_network(request.subnet)
        for pool in pools:
            if wanted.version == pool.network.version and wanted.subnet_of(pool.network):  # type: ignore[arg-type]
                clash = sorted(
                    str(net)
                    for net in used
                    if net.version == wanted.version and net.overlaps(wanted)
                )
                if clash:
                    raise ConflictError(
                        f"subnet {wanted} overlaps an allocated subnet",
                        code="subnet_in_use",
                        details={"subnet": str(wanted), "overlaps": clash},
                    )
                return pool, wanted
        raise PolicyDeniedError(
            f"subnet {wanted} is not inside an eligible pool",
            code="subnet_outside_pools",
            details={"subnet": str(wanted), "pools": [p.name for p in pools]},
        )
    prefix_length = _prefix_length(request)
    for pool in pools:
        found = first_free_subnet(pool.network, prefix_length, used)
        if found is not None:
            return pool, found
    raise ConflictError(
        f"IP pools exhausted: no free /{prefix_length} in {[p.name for p in pools]}",
        code="pool_exhausted",
        details={
            "site": site.name,
            "prefix_length": prefix_length,
            "pools": [p.name for p in pools],
        },
    )


def choose_id(
    ranges: Sequence[IdRange],
    used: Iterable[int],
    requested: int | None,
    *,
    what: str,
    site: str,
) -> int:
    """Lowest free ID in ``ranges`` (or verify ``requested``); ``what`` is ``vlan``/``vni``."""
    taken = set(used)
    if not ranges:
        raise PolicyDeniedError(
            f"site {site} has no {what} range", code=f"{what}_unavailable", details={"site": site}
        )
    if requested is not None:
        if not any(requested in rng for rng in ranges):
            raise PolicyDeniedError(
                f"{what} {requested} is outside the site's range",
                code=f"{what}_outside_range",
                details={"site": site, what: requested},
            )
        if requested in taken:
            raise ConflictError(
                f"{what} {requested} is already allocated",
                code=f"{what}_in_use",
                details={"site": site, what: requested},
            )
        return requested
    for rng in sorted(ranges, key=lambda r: r.first):
        for candidate in range(rng.first, rng.last + 1):
            if candidate not in taken:
                return candidate
    raise ConflictError(
        f"{what} pool exhausted at site {site}",
        code=f"{what}_pool_exhausted",
        details={"site": site},
    )


def _dns_safe(reservation_id: str) -> str:
    return reservation_id.lower().replace("_", "-")


def vrf_name(reservation_id: str, purpose: str) -> str:
    """Deterministic VRF name for a reservation's purpose."""
    return f"cr-{_dns_safe(reservation_id)}-{purpose}"


def choose_vrf(site: Site, reservation_id: str, purpose: str, live_vrfs: Sequence[str]) -> str:
    name = vrf_name(reservation_id, purpose)
    if len(live_vrfs) >= site.network.vrf_limit:
        raise ConflictError(
            f"VRF limit {site.network.vrf_limit} reached at site {site.name}",
            code="vrf_pool_exhausted",
            details={"site": site.name, "limit": site.network.vrf_limit},
        )
    if name in live_vrfs:
        raise ConflictError(f"VRF {name} already exists", code="vrf_in_use", details={"vrf": name})
    return name


def choose_dns_name(site: Site, reservation_id: str, label: str, live_names: Sequence[str]) -> str:
    zone = site.network.dns_zone
    if zone is None:
        raise PolicyDeniedError(
            f"site {site.name} has no DNS zone", code="dns_unavailable", details={"site": site.name}
        )
    fqdn = f"{label}.{_dns_safe(reservation_id)}.{zone}"
    if len(fqdn) > 253:
        raise DomainValidationError("DNS name is too long", code="dns_name_too_long")
    if fqdn in live_names:
        raise ConflictError(
            f"DNS name {fqdn} is already allocated", code="dns_name_in_use", details={"name": fqdn}
        )
    return fqdn
