"""Shipped-style topology fixtures for the resolver tests.

Each builder returns a :class:`Topology` that validates clean against T04 and carries the
roles, flows and range-owned targets the matching test-case family needs. :func:`approved`
turns one into an approved :class:`TopologyRevision` through the real
:class:`RevisionService`, so the fixtures genuinely pass validation (acceptance 7).
"""

from __future__ import annotations

from cyberrange.adapters import CapabilityManifest
from cyberrange.domain import (
    DEFAULT_EPOCH,
    ControlClass,
    FixedClock,
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    SequentialIdFactory,
    Topology,
)
from cyberrange.stimulus import trex_manifest
from cyberrange.topology import (
    InMemoryRevisionStore,
    RevisionService,
    StaticApprovalLookup,
    TopologyRevision,
)

TENANT = "tenant-a"

IMAGES: dict[str, tuple[str, str]] = {
    "gen": ("gen", "1.0"),
    "sink": ("sink", "1.0"),
    "sensor": ("ids", "1.0"),
    "endpoint": ("endpoint", "1.0"),
    "controller": ("caldera-agent", "1.0"),
    "client": ("client", "1.0"),
    "db": ("postgres", "15"),
}


def lookup() -> StaticApprovalLookup:
    return StaticApprovalLookup(images=tuple(IMAGES.values()))


def _img(key: str) -> ImageRef:
    name, version = IMAGES[key]
    return ImageRef(name=name, version=version)


def _vm(node_id: str, role: str, image_key: str, *, node_type: str = "vm", **kw) -> Node:
    return Node(
        id=node_id,
        type=node_type,
        role=role,
        image=_img(image_key),
        placement=PlacementConstraints(vcpu=2, memory_mb=2048, storage_gb=20),
        **kw,
    )


def _inline_dut_topology(name: str, control: ControlClass, *, sink_owned: bool) -> Topology:
    """generator -> inline DUT -> traffic sink, with a tap sensor and a collector."""
    nodes = (
        _vm("gen", "generator", "gen", ports=(Port(id="g0", type=PortType.DATA),)),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(
                Port(id="a", type=PortType.DATA),
                Port(id="b", type=PortType.DATA),
                Port(id="c", type=PortType.MIRROR),
            ),
        ),
        Node(
            id="dut",
            type="security_appliance",
            role="inline_dut",
            control_class=control,
            placement=PlacementConstraints(physical=True, device="mock-dut-01"),
            ports=(Port(id="in0", type=PortType.DATA), Port(id="out0", type=PortType.DATA)),
        ),
        Node(
            id="wan",
            type="network",
            role="forwarding",
            ports=(Port(id="w1", type=PortType.DATA), Port(id="w2", type=PortType.DATA)),
        ),
        _vm(
            "sink",
            "traffic_sink",
            "sink",
            node_type="target_workload",
            range_owned=sink_owned,
            ports=(Port(id="t0", type=PortType.DATA),),
        ),
        _vm(
            "sensor",
            "passive_sensor",
            "sensor",
            node_type="sensor",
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
        Link(id="l2", type="inline_forwarding", endpoints=("lan:b", "dut:in0")),
        Link(id="l3", type="inline_forwarding", endpoints=("dut:out0", "wan:w1")),
        Link(id="l4", type="l2_segment", endpoints=("wan:w2", "sink:t0")),
        Link(id="l5", type="tap_mirror", endpoints=("lan:c", "sensor:m0")),
        Link(id="l6", type="l2_segment", plane="evidence", endpoints=("sensor:s1", "col:e0")),
    )
    flows = (
        {
            "id": "f1",
            "source_role": "generator",
            "target_role": "traffic_sink",
            "required_inspection": "dut",
        },
    )
    return Topology(name=name, tenant=TENANT, nodes=nodes, links=links, expected_flows=flows)


def ips_topology() -> Topology:
    return _inline_dut_topology("Inline IPS", ControlClass.IPS, sink_owned=True)


def ngfw_topology() -> Topology:
    return _inline_dut_topology("Inline NGFW", ControlClass.FIREWALL_NGFW, sink_owned=True)


def ids_topology() -> Topology:
    """generator -> segment -> traffic sink, with a passive IDS on a tap as the required
    inspection and a collector."""
    nodes = (
        _vm("gen", "generator", "gen", ports=(Port(id="g0", type=PortType.DATA),)),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(
                Port(id="a", type=PortType.DATA),
                Port(id="b", type=PortType.DATA),
                Port(id="c", type=PortType.MIRROR),
            ),
        ),
        _vm(
            "sink",
            "traffic_sink",
            "sink",
            node_type="target_workload",
            range_owned=True,
            ports=(Port(id="t0", type=PortType.DATA),),
        ),
        _vm(
            "ids",
            "passive_sensor",
            "sensor",
            node_type="sensor",
            control_class=ControlClass.IDS,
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
        Link(id="l2", type="l2_segment", endpoints=("lan:b", "sink:t0")),
        Link(id="l5", type="tap_mirror", endpoints=("lan:c", "ids:m0")),
        Link(id="l6", type="l2_segment", plane="evidence", endpoints=("ids:s1", "col:e0")),
    )
    flows = (
        {
            "id": "f1",
            "source_role": "generator",
            "target_role": "traffic_sink",
            "required_inspection": "ids",
        },
    )
    return Topology(
        name="Passive IDS", tenant=TENANT, nodes=nodes, links=links, expected_flows=flows
    )


def edr_topology() -> Topology:
    """Two range-owned endpoints and a controller on a lab segment, each exporting agent
    telemetry straight to one collector."""
    nodes = (
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(
                Port(id="a", type=PortType.DATA),
                Port(id="b", type=PortType.DATA),
                Port(id="d", type=PortType.DATA),
            ),
        ),
        _vm(
            "ep1",
            "endpoint",
            "endpoint",
            node_type="endpoint",
            control_class="edr",
            os="windows",
            range_owned=True,
            ports=(Port(id="p0", type=PortType.DATA), Port(id="t", type=PortType.TELEMETRY)),
        ),
        _vm(
            "ep2",
            "endpoint",
            "endpoint",
            node_type="endpoint",
            control_class="edr",
            os="linux",
            range_owned=True,
            ports=(Port(id="p0", type=PortType.DATA), Port(id="t", type=PortType.TELEMETRY)),
        ),
        _vm(
            "ctl",
            "controller",
            "controller",
            range_owned=True,
            ports=(Port(id="p0", type=PortType.DATA), Port(id="t", type=PortType.TELEMETRY)),
        ),
        Node(
            id="col",
            type="collector",
            role="collector",
            ports=(
                Port(id="e1", type=PortType.TELEMETRY),
                Port(id="e2", type=PortType.TELEMETRY),
                Port(id="e3", type=PortType.TELEMETRY),
            ),
        ),
    )
    links = (
        Link(id="l1", type="l2_segment", endpoints=("lan:a", "ep1:p0")),
        Link(id="l2", type="l2_segment", endpoints=("lan:b", "ep2:p0")),
        Link(id="l3", type="l2_segment", endpoints=("lan:d", "ctl:p0")),
        Link(id="e1", type="l2_segment", plane="evidence", endpoints=("ep1:t", "col:e1")),
        Link(id="e2", type="l2_segment", plane="evidence", endpoints=("ep2:t", "col:e2")),
        Link(id="e3", type="l2_segment", plane="evidence", endpoints=("ctl:t", "col:e3")),
    )
    return Topology(name="EDR range", tenant=TENANT, nodes=nodes, links=links)


def dbfw_topology() -> Topology:
    """generator (SQL client) -> inline database firewall -> range-owned database, with a
    tap sensor and a collector."""
    nodes = (
        _vm("gen", "generator", "client", ports=(Port(id="g0", type=PortType.DATA),)),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(
                Port(id="a", type=PortType.DATA),
                Port(id="b", type=PortType.DATA),
                Port(id="c", type=PortType.MIRROR),
            ),
        ),
        Node(
            id="dbfw",
            type="security_appliance",
            role="inline_dut",
            control_class=ControlClass.DATABASE_FIREWALL,
            placement=PlacementConstraints(physical=True, device="mock-dbfw-01"),
            ports=(Port(id="in0", type=PortType.DATA), Port(id="out0", type=PortType.DATA)),
        ),
        Node(
            id="wan",
            type="network",
            role="forwarding",
            ports=(Port(id="w1", type=PortType.DATA), Port(id="w2", type=PortType.DATA)),
        ),
        _vm(
            "db",
            "database",  # the traffic adapters declare the database destination role
            "db",
            node_type="database",
            os="linux",
            range_owned=True,
            ports=(Port(id="d0", type=PortType.DATA),),
        ),
        _vm(
            "sensor",
            "passive_sensor",
            "sensor",
            node_type="sensor",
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
        Link(id="l2", type="inline_forwarding", endpoints=("lan:b", "dbfw:in0")),
        Link(id="l3", type="inline_forwarding", endpoints=("dbfw:out0", "wan:w1")),
        Link(id="l4", type="l2_segment", endpoints=("wan:w2", "db:d0")),
        Link(id="l5", type="tap_mirror", endpoints=("lan:c", "sensor:m0")),
        Link(id="l6", type="l2_segment", plane="evidence", endpoints=("sensor:s1", "col:e0")),
    )
    flows = (
        {
            "id": "f1",
            "source_role": "generator",
            "target_role": "database",
            "required_inspection": "dbfw",
        },
    )
    return Topology(
        name="Database firewall", tenant=TENANT, nodes=nodes, links=links, expected_flows=flows
    )


def range_topology() -> Topology:
    """generator -> inline IPS -> traffic sink, plus a range-owned endpoint on the lab
    segment: serves the multi-tool bundle (traffic, crafted stream and endpoint action)."""
    base = ips_topology()
    lan = next(n for n in base.nodes if n.id == "lan")
    lan = lan.evolve(ports=(*lan.ports, Port(id="d", type=PortType.DATA)))
    col = next(n for n in base.nodes if n.id == "col")
    col = col.evolve(
        ports=(*col.ports, Port(id="e1", type=PortType.TELEMETRY)),
    )
    endpoint = _vm(
        "ep",
        "endpoint",
        "endpoint",
        node_type="endpoint",
        os="windows",
        range_owned=True,
        ports=(Port(id="p0", type=PortType.DATA), Port(id="t", type=PortType.TELEMETRY)),
    )
    nodes = tuple(lan if n.id == "lan" else col if n.id == "col" else n for n in base.nodes)
    links = (
        *base.links,
        Link(id="l7", type="l2_segment", endpoints=("lan:d", "ep:p0")),
        Link(id="l8", type="l2_segment", plane="evidence", endpoints=("ep:t", "col:e1")),
    )
    return base.evolve(name="IPS and endpoint range", nodes=(*nodes, endpoint), links=links)


def approved(topology: Topology, *, clock: FixedClock | None = None) -> TopologyRevision:
    """Submit and approve ``topology`` through the real RevisionService (clean validation)."""
    from cyberrange.domain import RecordingAuditSink as _Sink

    clk = clock or FixedClock(DEFAULT_EPOCH)
    service = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=lookup(),
        clock=clk,
        ids=SequentialIdFactory(),
        audit=_Sink(),
    )
    draft = service.submit(topology, actor="author")
    return service.approve(draft.id, actor="approver")


def draft(topology: Topology, *, clock: FixedClock | None = None) -> TopologyRevision:
    """Submit ``topology`` but leave it a draft (unapproved) revision."""
    from cyberrange.domain import RecordingAuditSink as _Sink

    clk = clock or FixedClock(DEFAULT_EPOCH)
    service = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=lookup(),
        clock=clk,
        ids=SequentialIdFactory(),
        audit=_Sink(),
    )
    return service.submit(topology, actor="author")


# Which shipped-style topology each test-case family resolves against (acceptance 7).
_FAMILY_TOPOLOGY = {
    "ips_ngfw": ips_topology,
    "ids": ids_topology,
    "edr": edr_topology,
    "database_firewall": dbfw_topology,
}


def topology_for(
    scenario_family: str, control_class: str | None = None, *, roles: tuple[str, ...] = ()
) -> Topology:
    """The matching shipped-style topology for a family (NGFW uses its own inline DUT; a case
    needing both a generator and an endpoint, i.e. a bundle, uses the combined range)."""
    if "endpoint" in roles and "generator" in roles:
        return range_topology()
    if control_class == "firewall_ngfw":
        return ngfw_topology()
    return _FAMILY_TOPOLOGY[scenario_family]()


def topology_for_case(test_case) -> Topology:
    """The matching shipped-style topology for one test case (by family, control class and
    the logical roles its requirements need)."""
    roles = tuple(r.value for r in test_case.required_roles)
    return topology_for(test_case.scenario_family, test_case.control_class.value, roles=roles)


def secondary_trex(
    *,
    name: str = "trex-secondary",
    rate_pps: tuple[int, int] = (0, 1_000_000),
    max_volume_bytes: int | None = None,
):
    """A second adapter accepting the same input kinds as the real TRex, derived from the
    real T11 TRex manifest with only its name (and optionally rate range) changed.

    The four shipped tools accept disjoint input kinds, so a fallback ordering can only be
    exercised with a second engine for the same kind; this is the real manifest, renamed,
    never a hand-written stand-in. The shipped binding rules name no fallbacks.
    """
    base: CapabilityManifest = trex_manifest()
    inputs = base.inputs.evolve(rate_pps=rate_pps)
    fields = {"name": name, "provider": name, "inputs": inputs}
    if max_volume_bytes is not None:
        limits = base.policy.safety_limits.evolve(max_volume_bytes=max_volume_bytes)
        fields["policy"] = base.policy.evolve(safety_limits=limits)
    return base.evolve(**fields).sealed()
