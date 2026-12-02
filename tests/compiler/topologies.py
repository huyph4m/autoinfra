"""Deterministic topologies and approved revisions for the compiler tests.

Revisions are built already-approved with a clean, matching validation report so the
compiler tests exercise compilation, not T04's semantic rules. ``draft`` and
``with_errors`` build the rejected cases for acceptance criterion 2.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from cyberrange.domain import (
    DEFAULT_EPOCH,
    ControlClass,
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    Topology,
)
from cyberrange.topology import RevisionStatus, TopologyRevision
from cyberrange.topology.diagnostics import Diagnostic, Severity, ValidationReport

TENANT = "tenant-a"
AT = DEFAULT_EPOCH


def _vm(node_id: str, role: str, *, image: str = "base:1.0", **kw: Any) -> Node:
    return Node(
        id=node_id,
        type=kw.pop("type", "vm"),
        role=role,
        image=ImageRef(name=image.split(":")[0], version=image.split(":")[1]),
        placement=PlacementConstraints(vcpu=2, memory_mb=2048, storage_gb=20),
        ports=kw.pop("ports", (Port(id="p0", type=PortType.DATA),)),
        **kw,
    )


def inline_topology() -> Topology:
    """Generator -> inline physical IPS -> target, with a tap-fed sensor exporting to a
    collector. Exercises compute, network, physical-lab and telemetry realisation."""
    nodes = (
        _vm("gen", "generator", image="gen:1.0", ports=(Port(id="g0", type=PortType.DATA),)),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(
                Port(id="a", type=PortType.DATA),
                Port(id="b", type=PortType.DATA),
                Port(id="c", type=PortType.DATA),
            ),
        ),
        Node(
            id="ips",
            type="security_appliance",
            role="inline_dut",
            control_class=ControlClass.IPS,
            placement=PlacementConstraints(physical=True, device="mock-ips-01"),
            ports=(Port(id="in0", type=PortType.DATA), Port(id="out0", type=PortType.DATA)),
        ),
        Node(
            id="wan",
            type="network",
            role="forwarding",
            ports=(Port(id="w1", type=PortType.DATA), Port(id="w2", type=PortType.DATA)),
        ),
        _vm(
            "target",
            "endpoint",
            type="endpoint",
            image="tgt:1.0",
            ports=(Port(id="t0", type=PortType.DATA),),
        ),
        _vm(
            "sensor",
            "passive_sensor",
            type="sensor",
            image="ids:1.0",
            ports=(Port(id="m0", type=PortType.MIRROR), Port(id="s1", type=PortType.TELEMETRY)),
        ),
        Node(
            id="col",
            type="collector",
            role="collector",
            ports=(Port(id="e0", type=PortType.TELEMETRY),),
        ),
    )
    links = (
        Link(id="l1", type="l2_segment", endpoints=("lan:a", "gen:g0")),
        Link(id="l2", type="inline_forwarding", endpoints=("lan:b", "ips:in0")),
        Link(id="l3", type="inline_forwarding", endpoints=("ips:out0", "wan:w1")),
        Link(id="l4", type="l2_segment", endpoints=("wan:w2", "target:t0")),
        Link(id="l5", type="tap_mirror", endpoints=("lan:c", "sensor:m0")),
        Link(id="l6", type="l2_segment", plane="evidence", endpoints=("sensor:s1", "col:e0")),
    )
    flows = (
        {
            "id": "f1",
            "source_role": "generator",
            "target_role": "endpoint",
            "required_inspection": "ips",
            "protocol": "tcp",
            "ports": [443],
        },
    )
    return Topology(
        name="Inline IPS", tenant=TENANT, nodes=nodes, links=links, expected_flows=flows
    )


def simple_topology() -> Topology:
    """Two VMs on one segment; no physical or telemetry. For placement/edge tests."""
    nodes = (
        _vm("a", "endpoint", ports=(Port(id="p0", type=PortType.DATA),)),
        _vm("b", "endpoint", ports=(Port(id="p0", type=PortType.DATA),)),
    )
    links = (Link(id="link-ab", type="l2_segment", endpoints=("a:p0", "b:p0")),)
    return Topology(name="Pair", tenant=TENANT, nodes=nodes, links=links)


def two_segment_topology() -> Topology:
    """Three VMs across two point-to-point segments; compute + network only."""
    nodes = (
        _vm("a", "endpoint", type="endpoint", ports=(Port(id="p0", type=PortType.DATA),)),
        _vm(
            "b",
            "endpoint",
            type="endpoint",
            ports=(Port(id="p0", type=PortType.DATA), Port(id="p1", type=PortType.DATA)),
        ),
        _vm("c", "endpoint", type="endpoint", ports=(Port(id="p0", type=PortType.DATA),)),
    )
    links = (
        Link(id="link1", type="l2_segment", endpoints=("a:p0", "b:p0")),
        Link(id="link2", type="l2_segment", endpoints=("b:p1", "c:p0")),
    )
    return Topology(name="Two segments", tenant=TENANT, nodes=nodes, links=links)


def oob_collector_topology() -> Topology:
    """Two lab hosts on opposite sides of an inline IPS, both on a shared OOB management
    switch and both exporting telemetry to one collector (T04 review nit 12)."""
    nodes = (
        _vm(
            "gen",
            "generator",
            image="gen:1.0",
            ports=(
                Port(id="g0", type=PortType.DATA),
                Port(id="gm", type=PortType.MANAGEMENT),
                Port(id="gt", type=PortType.TELEMETRY),
            ),
        ),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(Port(id="a", type=PortType.DATA), Port(id="b", type=PortType.DATA)),
        ),
        Node(
            id="ips",
            type="security_appliance",
            role="inline_dut",
            control_class=ControlClass.IPS,
            placement=PlacementConstraints(physical=True, device="mock-ips-01"),
            ports=(Port(id="in0", type=PortType.DATA), Port(id="out0", type=PortType.DATA)),
        ),
        Node(
            id="wan",
            type="network",
            role="forwarding",
            ports=(Port(id="w1", type=PortType.DATA), Port(id="w2", type=PortType.DATA)),
        ),
        _vm(
            "target",
            "endpoint",
            type="endpoint",
            image="tgt:1.0",
            ports=(
                Port(id="t0", type=PortType.DATA),
                Port(id="tm", type=PortType.MANAGEMENT),
                Port(id="tt", type=PortType.TELEMETRY),
            ),
        ),
        Node(
            id="oob",
            type="switch",
            role="forwarding",
            plane="management",
            ports=(
                Port(id="o1", type=PortType.MANAGEMENT),
                Port(id="o2", type=PortType.MANAGEMENT),
            ),
        ),
        Node(
            id="col",
            type="collector",
            role="collector",
            ports=(Port(id="e1", type=PortType.TELEMETRY), Port(id="e2", type=PortType.TELEMETRY)),
        ),
    )
    links = (
        Link(id="l1", type="l2_segment", endpoints=("lan:a", "gen:g0")),
        Link(id="l2", type="inline_forwarding", endpoints=("lan:b", "ips:in0")),
        Link(id="l3", type="inline_forwarding", endpoints=("ips:out0", "wan:w1")),
        Link(id="l4", type="l2_segment", endpoints=("wan:w2", "target:t0")),
        Link(id="m1", type="oob_management", endpoints=("oob:o1", "gen:gm")),
        Link(id="m2", type="oob_management", endpoints=("oob:o2", "target:tm")),
        Link(id="e1", type="l2_segment", plane="evidence", endpoints=("gen:gt", "col:e1")),
        Link(id="e2", type="l2_segment", plane="evidence", endpoints=("target:tt", "col:e2")),
    )
    flows = (
        {
            "id": "f1",
            "source_role": "generator",
            "target_role": "endpoint",
            "required_inspection": "ips",
        },
    )
    return Topology(
        name="OOB+collector", tenant=TENANT, nodes=nodes, links=links, expected_flows=flows
    )


def _clean_report(topology: Topology) -> ValidationReport:
    return ValidationReport(topology_hash=topology.compute_hash(), diagnostics=())


def approved(
    topology: Topology,
    *,
    revision_id: str = "rev_t10main",
    topology_id: str = "top_t10main",
    number: int = 1,
    at: datetime = AT,
) -> TopologyRevision:
    return TopologyRevision(
        id=revision_id,
        topology_id=topology_id,
        tenant=topology.tenant,
        status=RevisionStatus.APPROVED,
        number=number,
        content_hash=topology.compute_hash(),
        topology=topology,
        submitted_by="author",
        submitted_at=at,
        updated_at=at,
        decided_by="approver",
        decided_at=at,
        validation=_clean_report(topology),
    )


def draft(topology: Topology, *, revision_id: str = "rev_t10draft") -> TopologyRevision:
    return TopologyRevision(
        id=revision_id,
        topology_id="top_t10main",
        tenant=topology.tenant,
        status=RevisionStatus.DRAFT,
        content_hash=topology.compute_hash(),
        topology=topology,
        submitted_by="author",
        submitted_at=AT,
        updated_at=AT,
    )


def draft_with_errors(topology: Topology, *, revision_id: str = "rev_t10bad") -> TopologyRevision:
    report = ValidationReport(
        topology_hash=topology.compute_hash(),
        diagnostics=(
            Diagnostic(code="inspection_bypass", severity=Severity.ERROR, message="bypass found"),
        ),
    )
    return TopologyRevision(
        id=revision_id,
        topology_id="top_t10main",
        tenant=topology.tenant,
        status=RevisionStatus.DRAFT,
        content_hash=topology.compute_hash(),
        topology=topology,
        submitted_by="author",
        submitted_at=AT,
        updated_at=AT,
        validation=report,
    )
