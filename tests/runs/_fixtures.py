"""Topology and resolver fixtures for the run-controller tests (T14).

One approved range per control class (T25: the resolver refuses a case whose control class,
inspection node or target OS the topology does not provide). Every variant has the same
node ids so one set of provisioned workloads serves all of them: a generator, an inline
DUT on the generator-to-sink and generator-to-database paths, a range-owned traffic sink and
database, a range-owned Windows endpoint, a passive sensor and a collector. The variant
sets the control node:

* IPS / NGFW / database firewall: the inline DUT carries that class and inspects both flows;
* IDS: the passive sensor is an IDS on the tap and is the required inspection of both flows;
* EDR: the Windows endpoint runs the EDR agent (``control_class=edr``).

``topology_for_control`` selects the variant for a case's control class.
"""

from __future__ import annotations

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
    RecordingAuditSink,
    SequentialIdFactory,
    Topology,
)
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
    "db": ("db", "1.0"),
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


INLINE_CLASSES = (ControlClass.IPS, ControlClass.FIREWALL_NGFW, ControlClass.DATABASE_FIREWALL)


def range_topology(control: ControlClass = ControlClass.IPS) -> Topology:
    """The range whose control node is of class ``control`` (default: inline IPS)."""
    inline = control in INLINE_CLASSES
    dut_class = control if inline else ControlClass.IPS
    inspector = "dut" if inline else "sensor" if control is ControlClass.IDS else "dut"
    endpoint_class = ControlClass.EDR if control is ControlClass.EDR else None
    sensor_class = ControlClass.IDS if control is ControlClass.IDS else None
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
                Port(id="d", type=PortType.DATA),
            ),
        ),
        Node(
            id="dut",
            type="security_appliance",
            role="inline_dut",
            control_class=dut_class,
            placement=PlacementConstraints(physical=True, device="mock-dut-01"),
            ports=(Port(id="in0", type=PortType.DATA), Port(id="out0", type=PortType.DATA)),
        ),
        Node(
            id="wan",
            type="network",
            role="forwarding",
            ports=(
                Port(id="w1", type=PortType.DATA),
                Port(id="w2", type=PortType.DATA),
                Port(id="w3", type=PortType.DATA),
            ),
        ),
        _vm(
            "db",
            "database",
            "db",
            node_type="database",
            os="linux",
            range_owned=True,
            ports=(Port(id="d0", type=PortType.DATA),),
        ),
        _vm(
            "sink",
            "traffic_sink",
            "sink",
            node_type="target_workload",
            os="linux",
            range_owned=True,
            ports=(Port(id="t0", type=PortType.DATA),),
        ),
        _vm(
            "ep",
            "endpoint",
            "endpoint",
            node_type="endpoint",
            os="windows",
            control_class=endpoint_class,
            range_owned=True,
            ports=(Port(id="p0", type=PortType.DATA), Port(id="t", type=PortType.TELEMETRY)),
        ),
        _vm(
            "sensor",
            "passive_sensor",
            "sensor",
            node_type="sensor",
            control_class=sensor_class,
            ports=(Port(id="m0", type=PortType.MIRROR), Port(id="s1", type=PortType.TELEMETRY)),
        ),
        Node(
            id="col",
            type="collector",
            role="collector",
            ports=(
                Port(id="e0", type=PortType.TELEMETRY),
                Port(id="e1", type=PortType.TELEMETRY),
            ),
        ),
    )
    links = (
        Link(id="l1", type="l2_segment", endpoints=("lan:a", "gen:g0")),
        Link(id="l2", type="inline_forwarding", endpoints=("lan:b", "dut:in0")),
        Link(id="l3", type="inline_forwarding", endpoints=("dut:out0", "wan:w1")),
        Link(id="l4", type="l2_segment", endpoints=("wan:w2", "sink:t0")),
        Link(id="l9", type="l2_segment", endpoints=("wan:w3", "db:d0")),
        Link(id="l5", type="tap_mirror", endpoints=("lan:c", "sensor:m0")),
        Link(id="l6", type="l2_segment", plane="evidence", endpoints=("sensor:s1", "col:e0")),
        Link(id="l7", type="l2_segment", endpoints=("lan:d", "ep:p0")),
        Link(id="l8", type="l2_segment", plane="evidence", endpoints=("ep:t", "col:e1")),
    )
    flows = (
        {
            "id": "f1",
            "source_role": "generator",
            "target_role": "traffic_sink",
            "required_inspection": inspector,
        },
        {
            "id": "f2",
            "source_role": "generator",
            "target_role": "database",
            "required_inspection": inspector,
        },
    )
    name = "Run range" if control is ControlClass.IPS else f"Run range ({control.value})"
    return Topology(name=name, tenant=TENANT, nodes=nodes, links=links, expected_flows=flows)


def topology_for_control(control: ControlClass) -> Topology:
    return range_topology(control)


def approved(topology: Topology, *, clock: FixedClock | None = None) -> TopologyRevision:
    """Submit and approve ``topology`` through the real RevisionService (clean validation)."""
    service = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=lookup(),
        clock=clock or FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
        audit=RecordingAuditSink(),
    )
    draft = service.submit(topology, actor="author")
    return service.approve(draft.id, actor="approver")
