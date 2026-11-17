"""Typed port/link compatibility rules shared with the designer."""

from __future__ import annotations

from cyberrange.domain import LinkType, Plane, PortType
from cyberrange.topology import compatible_link_types, connection_problems, is_compatible


def test_compatible_pairs() -> None:
    assert is_compatible(LinkType.TAP_MIRROR, PortType.MIRROR, PortType.MIRROR, Plane.EVIDENCE)
    assert is_compatible(LinkType.INLINE_FORWARDING, PortType.DATA, PortType.DATA)
    assert compatible_link_types(PortType.MANAGEMENT, PortType.MANAGEMENT) == (
        LinkType.L2_SEGMENT,
        LinkType.ROUTED,
        LinkType.OOB_MANAGEMENT,
    )
    assert compatible_link_types(PortType.TUNNEL, PortType.TUNNEL) == (
        LinkType.ENCRYPTED_SITE_TO_SITE,
    )


def test_incompatible_pairs_explain_why() -> None:
    codes = [c for c, _ in connection_problems(LinkType.TAP_MIRROR, PortType.DATA, PortType.MIRROR)]
    assert codes == ["port_link_incompatible", "port_type_mismatch"]
    codes = [
        c
        for c, _ in connection_problems(
            LinkType.OOB_MANAGEMENT, PortType.MANAGEMENT, PortType.MANAGEMENT, Plane.LAB_DATA
        )
    ]
    assert codes == ["plane_separation"]
    codes = [
        c
        for c, _ in connection_problems(
            LinkType.ROUTED, PortType.TELEMETRY, PortType.TELEMETRY, Plane.LAB_DATA
        )
    ]
    assert codes == ["evidence_path_in_band"]
    assert compatible_link_types(PortType.DATA, PortType.MIRROR) == ()
