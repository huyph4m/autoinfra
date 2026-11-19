"""Approved topology revisions for the workflow tests.

Mirrors the known-good shapes the compiler tests use (so the compiler accepts them) but
built here to keep the workflow tests self-contained. ``inline_topology`` exercises all
four realised families (compute, network, physical-lab, telemetry); ``pair_topology`` is a
two-VM compute+network range for focused tests.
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
    collector. Compute, network, physical-lab and telemetry."""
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


def pair_topology() -> Topology:
    """Two VMs on one segment; compute + network only."""
    nodes = (
        _vm("a", "endpoint", type="endpoint", ports=(Port(id="p0", type=PortType.DATA),)),
        _vm("b", "endpoint", type="endpoint", ports=(Port(id="p0", type=PortType.DATA),)),
    )
    links = (Link(id="link-ab", type="l2_segment", endpoints=("a:p0", "b:p0")),)
    return Topology(name="Pair", tenant=TENANT, nodes=nodes, links=links)


def _clean_report(topology: Topology) -> ValidationReport:
    return ValidationReport(topology_hash=topology.compute_hash(), diagnostics=())


def approved(
    topology: Topology,
    *,
    revision_id: str = "rev_t13main",
    topology_id: str = "top_t13main",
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


def draft_with_errors(topology: Topology, *, revision_id: str = "rev_t13bad") -> TopologyRevision:
    report = ValidationReport(
        topology_hash=topology.compute_hash(),
        diagnostics=(
            Diagnostic(code="inspection_bypass", severity=Severity.ERROR, message="bypass found"),
        ),
    )
    return TopologyRevision(
        id=revision_id,
        topology_id="top_t13main",
        tenant=topology.tenant,
        status=RevisionStatus.DRAFT,
        content_hash=topology.compute_hash(),
        topology=topology,
        submitted_by="author",
        submitted_at=AT,
        updated_at=AT,
        validation=report,
    )
