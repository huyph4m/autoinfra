"""Build a :class:`ReservationAccessScope` from an approved reservation and its topology.

A grant may reach only nodes that are jump hosts or lab segments (``network`` nodes) on a
lab-data or access plane; their prefixes come from port addresses (/32 or /128 per host
port) and from the subnets of links attached to a segment. Management, control, evidence
and external-POC nodes are never assignable.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping, Sequence

from cyberrange.access.models import ReservationAccessScope, TargetRoute
from cyberrange.domain import ApprovalStatus, NodeType, Plane, Reservation, Topology

_ASSIGNABLE_TYPES = frozenset({NodeType.JUMP_HOST, NodeType.NETWORK})
_ASSIGNABLE_PLANES = frozenset({Plane.LAB_DATA, Plane.ACCESS})


def grantable_nodes(topology: Topology) -> frozenset[str]:
    """IDs of the nodes an access grant may name: jump hosts and lab segments on a lab-data or
    access plane. Collectors, sensors, gateways, targets and management or evidence nodes are
    not grantable. (A node also needs an allocated prefix to become a route target.)"""
    return frozenset(
        n.id
        for n in topology.nodes
        if n.type in _ASSIGNABLE_TYPES and n.plane in _ASSIGNABLE_PLANES
    )


def build_scope(
    reservation: Reservation,
    topology: Topology,
    *,
    client_pool: str,
    dns: Sequence[str] = (),
    management_prefixes: Sequence[str] = (),
    tenant_prefixes: Mapping[str, Sequence[str]] | None = None,
    range_prefixes: Sequence[str] = (),
) -> ReservationAccessScope:
    """Targets are every assignable node of ``topology`` with the prefixes allocated to it."""
    targets: dict[str, tuple[TargetRoute, ...]] = {}
    grantable = grantable_nodes(topology)
    for node in topology.nodes:
        if node.id not in grantable:
            continue
        prefixes: set[str] = set()
        for port in node.ports:
            if port.address is not None:
                ip = port.address.ip
                prefixes.add(f"{ip}/{ip.max_prefixlen}")
        if node.type is NodeType.NETWORK:
            for link in topology.links:
                if link.touches(node.id) and link.subnet is not None:
                    prefixes.add(str(ipaddress.ip_network(link.subnet, strict=True)))
        if prefixes:
            targets[node.id] = tuple(TargetRoute(node=node.id, prefix=p) for p in sorted(prefixes))
    return ReservationAccessScope(
        reservation_id=reservation.id,
        tenant=reservation.tenant,
        correlation_id=reservation.correlation_id,
        window=reservation.window,
        approved=reservation.approval_status is ApprovalStatus.APPROVED,
        requested_grants=reservation.access_grants,
        targets=targets,
        client_pool=client_pool,
        dns=tuple(dns),
        management_prefixes=tuple(management_prefixes),
        tenant_prefixes={k: tuple(v) for k, v in (tenant_prefixes or {}).items()},
        range_prefixes=tuple(range_prefixes),
    )
