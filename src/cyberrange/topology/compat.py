"""Typed port / typed link compatibility rules (plan §4.1).

Pure data and functions with no topology needed, so the API and designer can refuse an
incompatible connection at drag time with the same rules the validator applies.
"""

from __future__ import annotations

from cyberrange.domain import LinkType, NodeRole, NodeType, Plane, PortType

LINK_PORT_TYPES: dict[LinkType, frozenset[PortType]] = {
    LinkType.L2_SEGMENT: frozenset(
        {PortType.DATA, PortType.ACCESS, PortType.TELEMETRY, PortType.MANAGEMENT}
    ),
    LinkType.ROUTED: frozenset(
        {PortType.DATA, PortType.ACCESS, PortType.TELEMETRY, PortType.MANAGEMENT}
    ),
    LinkType.INLINE_FORWARDING: frozenset({PortType.DATA}),
    LinkType.TAP_MIRROR: frozenset({PortType.MIRROR}),
    LinkType.OOB_MANAGEMENT: frozenset({PortType.MANAGEMENT}),
    LinkType.ENCRYPTED_SITE_TO_SITE: frozenset({PortType.TUNNEL}),
}
"""Port types each link type may attach to. Both ends must have the *same* port type."""

PORT_PLANES: dict[PortType, frozenset[Plane]] = {
    PortType.DATA: frozenset({Plane.LAB_DATA}),
    PortType.MANAGEMENT: frozenset({Plane.MANAGEMENT, Plane.CONTROL}),
    PortType.MIRROR: frozenset({Plane.EVIDENCE}),
    PortType.TUNNEL: frozenset({Plane.EXTERNAL_POC}),
    PortType.ACCESS: frozenset({Plane.ACCESS}),
    PortType.TELEMETRY: frozenset({Plane.EVIDENCE}),
}
"""Planes (security zones) a link attached to a port of each type may be in."""

EVIDENCE_PORT_TYPES = frozenset({PortType.MIRROR, PortType.TELEMETRY})

FORWARDING_LINK_TYPES = frozenset(
    {LinkType.L2_SEGMENT, LinkType.ROUTED, LinkType.INLINE_FORWARDING}
)
"""Link types that can carry lab-data traffic (when their plane is ``lab_data``)."""

TRANSIT_NODE_TYPES = frozenset(
    {NodeType.NETWORK, NodeType.SWITCH, NodeType.ROUTER, NodeType.ACCESS_GATEWAY}
)
TRANSIT_NODE_ROLES = frozenset({NodeRole.FORWARDING, NodeRole.INLINE_DUT, NodeRole.ACCESS_GATEWAY})
"""Nodes of these types or roles pass traffic between their ports; all others are hosts."""

MIRROR_SOURCE_NODE_TYPES = frozenset({NodeType.NETWORK, NodeType.SWITCH, NodeType.ROUTER})
MIRROR_RECEIVER_ROLES = frozenset({NodeRole.PASSIVE_SENSOR, NodeRole.COLLECTOR})


def connection_problems(
    link_type: LinkType,
    port_a: PortType,
    port_b: PortType,
    plane: Plane | None = None,
) -> tuple[tuple[str, str], ...]:
    """``(code, message)`` for each reason the two port types cannot be joined this way.

    Empty means compatible. ``plane`` is the link's security zone when known. Codes are
    the validator's: ``port_link_incompatible``, ``port_type_mismatch``,
    ``plane_separation`` and ``evidence_path_in_band``.
    """
    problems: list[tuple[str, str]] = []
    allowed = LINK_PORT_TYPES[link_type]
    for port in sorted({port_a, port_b}):
        if port not in allowed:
            names = ", ".join(sorted(allowed))
            problems.append(
                (
                    "port_link_incompatible",
                    f"a {link_type.value} link cannot attach to a {port.value} port "
                    f"(allowed: {names})",
                )
            )
    if port_a != port_b:
        problems.append(
            (
                "port_type_mismatch",
                f"a link must join ports of one type, not {port_a.value} and {port_b.value}",
            )
        )
    if plane is not None:
        for port in sorted({port_a, port_b}):
            if plane not in PORT_PLANES[port]:
                code = (
                    "evidence_path_in_band" if port in EVIDENCE_PORT_TYPES else "plane_separation"
                )
                zones = ", ".join(sorted(PORT_PLANES[port]))
                problems.append(
                    (
                        code,
                        f"a {port.value} port cannot be on a {plane.value} link "
                        f"(allowed planes: {zones})",
                    )
                )
    return tuple(problems)


def is_compatible(
    link_type: LinkType, port_a: PortType, port_b: PortType, plane: Plane | None = None
) -> bool:
    return not connection_problems(link_type, port_a, port_b, plane)


def compatible_link_types(port_a: PortType, port_b: PortType) -> tuple[LinkType, ...]:
    """Link types that may join two ports of these types (in enum order)."""
    return tuple(lt for lt in LinkType if is_compatible(lt, port_a, port_b))
