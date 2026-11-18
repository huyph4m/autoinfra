"""How each topology element is realised, and by which adapter family.

The MVP mock provider ships compute, network, physical-lab and telemetry adapters
(amendment A1; T06). The compiler therefore realises every node and link with those four
families:

* a ``network``/``switch`` node, and every point-to-point forwarding link, becomes a
  network *segment* (a VLAN-tagged distributed port group on an ESXi site);
* a node whose placement is ``physical`` becomes a physical-lab device reservation;
* a ``collector`` node becomes a telemetry collector;
* every other node (vm, container, endpoint, database, target, sensor, security
  appliance, router, jump host, access gateway, traffic source) becomes a compute
  workload - a VM cloned from an approved template, or a container (on an ESXi site a
  container compiles to a container-host VM plus the container itself, amendment A1).

Elements that genuinely need the access-tunnel family - an ``external_enclave`` node and
an ``encrypted_site_to_site`` link - are out of the mock-provider MVP and are rejected
(fail closed) rather than silently left unprovisioned; they belong to the access adapter
(T08) and the live-fire POC path (T12).
"""

from __future__ import annotations

from cyberrange.domain import (
    AdapterFamily,
    LinkType,
    Node,
    NodeType,
    ResourceKind,
)
from cyberrange.inventory import Capacity, Site

SEGMENT_NODE_TYPES = frozenset({NodeType.NETWORK, NodeType.SWITCH})

FORWARDING_LINK_TYPES = frozenset(
    {LinkType.L2_SEGMENT, LinkType.ROUTED, LinkType.INLINE_FORWARDING}
)
"""Link types realised as a segment when they are point-to-point (no ``network`` node)."""

UNSUPPORTED_NODE_TYPES = frozenset({NodeType.EXTERNAL_ENCLAVE})
UNSUPPORTED_LINK_TYPES = frozenset({LinkType.ENCRYPTED_SITE_TO_SITE})


def is_segment_node(node: Node) -> bool:
    return node.type in SEGMENT_NODE_TYPES


def is_physical(node: Node) -> bool:
    return node.placement.physical


def is_collector(node: Node) -> bool:
    return node.type is NodeType.COLLECTOR


def is_compute(node: Node) -> bool:
    """True if the node is realised as a compute workload (VM or container)."""
    if node.type in UNSUPPORTED_NODE_TYPES:
        return False
    return not (is_segment_node(node) or is_physical(node) or is_collector(node))


def node_family(node: Node) -> AdapterFamily | None:
    """The adapter family that realises ``node`` (``None`` for an unsupported node)."""
    if node.type in UNSUPPORTED_NODE_TYPES:
        return None
    if is_segment_node(node):
        return AdapterFamily.NETWORK
    if is_physical(node):
        return AdapterFamily.PHYSICAL_LAB
    if is_collector(node):
        return AdapterFamily.TELEMETRY
    return AdapterFamily.COMPUTE


def node_capacity(node: Node) -> Capacity:
    """Compute demand declared for a compute node (0 for anything not sized)."""
    if not is_compute(node):
        return Capacity()
    p = node.placement
    return Capacity(
        vcpu=p.vcpu or 0,
        memory_mb=p.memory_mb or 0,
        storage_gb=p.storage_gb or 0,
    )


def device_of(node: Node) -> str:
    """The site resource ID a physical node binds (``placement.device`` or the node ID)."""
    return node.placement.device or node.id


def device_kind(site: Site, device_id: str) -> ResourceKind | None:
    """Which lockable kind ``device_id`` is at ``site`` (``None`` if the site lacks it)."""
    for kind in (
        ResourceKind.PHYSICAL_DUT,
        ResourceKind.APPLIANCE_INTERFACE,
        ResourceKind.GENERATOR_PORT,
        ResourceKind.LICENSE,
    ):
        if site.has_resource(kind, device_id):
            return kind
    return None
