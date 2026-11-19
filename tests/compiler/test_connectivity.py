"""AC6: the connectivity matrix lists declared flows as allowed and management/cross-zone
paths as prohibited, including the shared out-of-band paths T04 does not flag (nit 12)."""

from __future__ import annotations

from cyberrange.compiler import build_connectivity

from .conftest import Env, window
from .topologies import approved, inline_topology, oob_collector_topology


def test_declared_flow_is_allowed_through_its_inspection_node(env: Env) -> None:
    plan = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice").plan
    matrix = plan.connectivity
    allowed = {(p.source, p.target): p for p in matrix.allowed}
    assert ("gen", "target") in allowed
    path = allowed[("gen", "target")]
    assert path.flow == "f1"
    assert path.inspection == "ips"
    assert path.protocol == "tcp" and path.ports == (443,)


def test_cross_zone_paths_are_prohibited(env: Env) -> None:
    plan = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice").plan
    prohibited = {(p.source, p.target, p.reason) for p in plan.connectivity.prohibited}
    # The evidence-plane collector must not reach any lab-data node.
    assert ("col", "gen", "cross_zone") in prohibited or ("gen", "col", "cross_zone") in prohibited
    assert any(p.reason == "cross_zone" for p in plan.connectivity.prohibited)


def test_shared_collector_and_oob_paths_are_prohibited() -> None:
    # Two lab hosts (gen, target) sit on opposite sides of the inline IPS and share both a
    # collector and an OOB management switch. The matrix must forbid forwarding via either.
    matrix = build_connectivity(oob_collector_topology())
    reasons = {(p.source, p.target, p.reason, p.via) for p in matrix.prohibited}
    assert ("gen", "target", "collector_no_forward", "col") in reasons
    assert ("gen", "target", "oob_no_forward", "oob") in reasons


def test_connectivity_matrix_is_deterministic() -> None:
    a = build_connectivity(oob_collector_topology())
    b = build_connectivity(oob_collector_topology())
    assert a.compute_hash() == b.compute_hash()


def test_declared_cross_plane_flow_is_not_also_prohibited() -> None:
    # An access gateway (access plane) with a declared flow to a lab-data endpoint: the
    # sanctioned pair must appear as allowed and NOT as cross_zone-prohibited (nit 3).
    from cyberrange.domain import (
        ImageRef,
        Link,
        Node,
        PlacementConstraints,
        Port,
        PortType,
        Topology,
    )

    nodes = (
        Node(
            id="gw",
            type="access_gateway",
            role="access_gateway",
            plane="access",
            image=ImageRef(name="gw", version="1"),
            placement=PlacementConstraints(vcpu=1, memory_mb=512, storage_gb=5),
            ports=(Port(id="a", type=PortType.ACCESS), Port(id="d", type=PortType.DATA)),
        ),
        Node(
            id="tgt",
            type="endpoint",
            role="endpoint",
            plane="lab_data",
            image=ImageRef(name="t", version="1"),
            placement=PlacementConstraints(vcpu=1, memory_mb=512, storage_gb=5),
            ports=(Port(id="p0", type=PortType.DATA),),
        ),
    )
    links = (Link(id="l", type="l2_segment", endpoints=("gw:d", "tgt:p0")),)
    flows = ({"id": "f1", "source_role": "access_gateway", "target_role": "endpoint"},)
    topology = Topology(
        name="xp", tenant="tenant-a", nodes=nodes, links=links, expected_flows=flows
    )
    matrix = build_connectivity(topology)
    allowed = {(p.source, p.target) for p in matrix.allowed}
    prohibited = {(p.source, p.target, p.reason) for p in matrix.prohibited}
    assert ("gw", "tgt") in allowed
    assert ("gw", "tgt", "cross_zone") not in prohibited
    assert ("tgt", "gw", "cross_zone") not in prohibited


def test_no_inspection_node_means_no_opposite_side_entries() -> None:
    from .topologies import two_segment_topology

    matrix = build_connectivity(two_segment_topology())
    # No inline DUT / required inspection, so no collector/oob no-forward entries.
    forbidden = {"collector_no_forward", "oob_no_forward"}
    assert not any(p.reason in forbidden for p in matrix.prohibited)
