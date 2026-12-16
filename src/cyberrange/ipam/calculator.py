"""Pure, deterministic CIDR subnetting, planning, and utilization calculations."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence

from cyberrange.domain import DomainValidationError
from cyberrange.ipam.models import (
    IpAddressStatus,
    IpamAddress,
    IpamSubnet,
    PlannedSplitBlock,
    SubnetCalculation,
    SubnetUtilization,
    normalize_cidr,
)

MAX_PLANNED_SPLIT_BLOCKS = 256


def usable_host_bounds(
    network: ipaddress.IPv4Network | ipaddress.IPv6Network,
) -> tuple[int, str, str]:
    """Return ``(usable_hosts, first_usable, last_usable)`` for IPv4 or IPv6 network."""
    num = int(network.num_addresses)
    if network.version == 4:
        if network.prefixlen == 32:
            addr = str(network.network_address)
            return 1, addr, addr
        if network.prefixlen == 31:
            return 2, str(network.network_address), str(network.broadcast_address)
        usable = max(0, num - 2)
        first = str(network.network_address + 1)
        last = str(network.broadcast_address - 1)
        return usable, first, last
    # IPv6
    if network.prefixlen == 128:
        addr = str(network.network_address)
        return 1, addr, addr
    first = str(network.network_address + 1)
    last = str(network.broadcast_address)
    return max(1, num - 1), first, last


def calculate_subnet(raw_cidr: str) -> SubnetCalculation:
    """Compute canonical CIDR network parameters for IP Subnetting & Planning."""
    try:
        net = ipaddress.ip_network(raw_cidr.strip(), strict=False)
    except ValueError as exc:
        raise DomainValidationError(
            f"invalid CIDR {raw_cidr!r}: {exc}",
            code="invalid_cidr",
            details={"cidr": raw_cidr},
        ) from None
    usable, first, last = usable_host_bounds(net)
    return SubnetCalculation(
        cidr=str(net),
        version=net.version,
        network_address=str(net.network_address),
        broadcast_address=str(net.broadcast_address),
        netmask=str(net.netmask),
        hostmask=str(net.hostmask),
        prefix_length=net.prefixlen,
        total_addresses=int(net.num_addresses),
        usable_hosts=usable,
        first_usable=first,
        last_usable=last,
        is_private=net.is_private,
    )


def plan_subnet_split(
    raw_cidr: str,
    target_prefix: int,
    existing_subnets: Iterable[IpamSubnet] = (),
    *,
    ignore_subnet_id: str | None = None,
) -> tuple[PlannedSplitBlock, ...]:
    """Plan splitting ``raw_cidr`` into ``/target_prefix`` child blocks, flagging overlaps."""
    canonical = normalize_cidr(raw_cidr)
    parent = ipaddress.ip_network(canonical, strict=True)
    if target_prefix <= parent.prefixlen or target_prefix > parent.max_prefixlen:
        raise DomainValidationError(
            f"target prefix /{target_prefix} must be strictly between /{parent.prefixlen} "
            f"and /{parent.max_prefixlen}",
            code="invalid_split_prefix",
            details={"parent_prefix": parent.prefixlen, "target_prefix": target_prefix},
        )
    block_count = 1 << (target_prefix - parent.prefixlen)
    if block_count > MAX_PLANNED_SPLIT_BLOCKS:
        raise DomainValidationError(
            f"splitting {canonical} to /{target_prefix} would produce {block_count} blocks "
            f"(maximum {MAX_PLANNED_SPLIT_BLOCKS})",
            code="split_too_large",
            details={"blocks": block_count, "maximum": MAX_PLANNED_SPLIT_BLOCKS},
        )

    existing_nets: list[tuple[str, ipaddress.IPv4Network | ipaddress.IPv6Network]] = []
    for sub in existing_subnets:
        if sub.id == ignore_subnet_id:
            continue
        if sub.is_supernet:
            continue
        net = ipaddress.ip_network(sub.cidr, strict=True)
        if net.version == parent.version:
            existing_nets.append((sub.id, net))

    blocks: list[PlannedSplitBlock] = []
    for child in parent.subnets(new_prefix=target_prefix):
        usable, first, last = usable_host_bounds(child)
        overlaps = tuple(sorted(sid for sid, enet in existing_nets if enet.overlaps(child)))
        blocks.append(
            PlannedSplitBlock(
                cidr=str(child),
                usable_hosts=usable,
                first_usable=first,
                last_usable=last,
                overlapping_subnet_ids=overlaps,
                available=len(overlaps) == 0,
            )
        )
    return tuple(blocks)


def compute_subnet_utilization(
    subnet: IpamSubnet,
    addresses: Sequence[IpamAddress],
    *,
    live_allocated_cidrs: Sequence[str] = (),
) -> SubnetUtilization:
    """Compute live utilization and threshold status for ``subnet``."""
    net = ipaddress.ip_network(subnet.cidr, strict=True)
    usable_total, _, _ = usable_host_bounds(net)
    # Cap usable_total to int64-safe display for huge IPv6 blocks while keeping accurate IPv4 math
    capped_total = min(usable_total, 2**32)

    used = 0
    reserved = 0
    transient = 0
    conflict = 0
    for rec in addresses:
        try:
            addr = ipaddress.ip_address(rec.ip)
        except ValueError:
            continue
        if addr.version != net.version or addr not in net:
            continue
        if rec.status is IpAddressStatus.USED:
            used += 1
        elif rec.status is IpAddressStatus.RESERVED:
            reserved += 1
        elif rec.status is IpAddressStatus.TRANSIENT:
            transient += 1
        elif rec.status is IpAddressStatus.CONFLICT:
            conflict += 1

    # Account for live allocated child subnets inside a supernet or user range
    allocated_host_equiv = 0
    for cidr_str in live_allocated_cidrs:
        try:
            alloc_net = ipaddress.ip_network(cidr_str, strict=False)
        except ValueError:
            continue
        if alloc_net.version == net.version and alloc_net.overlaps(net):
            if alloc_net.prefixlen >= net.prefixlen:
                u, _, _ = usable_host_bounds(alloc_net)
                allocated_host_equiv += u
            else:
                allocated_host_equiv = capped_total

    effective_reserved = max(reserved, min(capped_total, allocated_host_equiv))
    consumed = min(capped_total, used + effective_reserved + conflict)
    available = max(0, capped_total - consumed)
    pct = round((consumed / capped_total) * 100.0, 1) if capped_total > 0 else 0.0

    if pct >= subnet.critical_threshold_percent or conflict > 0:
        status = "critical"
    elif pct >= subnet.warn_threshold_percent:
        status = "warning"
    else:
        status = "normal"

    return SubnetUtilization(
        usable_total=capped_total,
        used=used,
        reserved=effective_reserved,
        transient=transient,
        conflict=conflict,
        available=available,
        utilization_percent=pct,
        threshold_status=status,
    )
