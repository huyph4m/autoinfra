"""Fixtures for the site-to-site compiler tests: a site with the T08 access adapter
registered, a site-to-site topology, and an injectable route-matrix source."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from cyberrange.access import (
    AccessPolicy,
    DnsMode,
    DnsPolicy,
    RouteEntry,
    RouteMatrix,
    SimulatedAccessAdapter,
    access_manifest,
)
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider, MockSite, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.compiler import (
    AccessAddressSpace,
    RouteMatrixRequest,
    RouteMatrixSource,
    TopologyCompiler,
)
from cyberrange.domain import (
    FixedClock,
    ImageRef,
    Link,
    Node,
    PlacementConstraints,
    Port,
    PortType,
    RecordingAuditSink,
    SequentialIdFactory,
    TimeWindow,
    Topology,
    TransportProtocol,
    VpnProtocol,
)
from cyberrange.inventory import (
    AllocationService,
    Inventory,
    InventoryStore,
    NoApprovalRequired,
    ReservationService,
)

from .conftest import BASE, QUOTAS, Env, inventory_of, mock_site

ALL_FAMILIES = ["compute", "network", "physical_lab", "telemetry", "access"]
TENANT = "tenant-a"


def s2s_topology(
    *,
    tenant: str = TENANT,
    link_routes: tuple[dict[str, str], ...] = ({"destination": "198.51.100.0/24"},),
    egress: bool = True,
) -> Topology:
    """vpn gateway + app on a lab segment; the gateway reaches a vendor enclave over an
    encrypted site-to-site link."""

    def vm(node_id: str, role: str, *, type: str = "vm", ports: tuple[Port, ...]) -> Node:
        return Node(
            id=node_id,
            type=type,
            role=role,
            image=ImageRef(name="base", version="1.0"),
            placement=PlacementConstraints(vcpu=1, memory_mb=1024, storage_gb=10),
            ports=ports,
        )

    nodes = (
        vm(
            "vpn",
            "access_gateway",
            type="access_gateway",
            ports=(Port(id="d0"), Port(id="t0", type=PortType.TUNNEL)),
        ),
        vm("app", "application", ports=(Port(id="p0"),)),
        Node(
            id="lan",
            type="network",
            role="forwarding",
            ports=(Port(id="a"), Port(id="b")),
        ),
        Node(
            id="vendor",
            type="external_enclave",
            role="external_enclave",
            ports=(Port(id="t0", type=PortType.TUNNEL),),
        ),
    )
    links = (
        Link(id="l-vpn", type="l2_segment", endpoints=("lan:a", "vpn:d0")),
        Link(id="l-app", type="l2_segment", endpoints=("lan:b", "app:p0")),
        Link(
            id="l-s2s",
            type="encrypted_site_to_site",
            endpoints=("vpn:t0", "vendor:t0"),
            routes=link_routes,
        ),
    )
    data: dict[str, object] = {}
    if egress:
        data["egress"] = {
            "allow": [
                {
                    "id": "vendor-console",
                    "destination": "198.51.100.0/24",
                    "protocol": "tcp",
                    "ports": [443],
                    "source_node": "vpn",
                    "justification": "vendor console over the POC tunnel",
                }
            ]
        }
    return Topology(name="poc", tenant=tenant, nodes=nodes, links=links, **data)  # type: ignore[arg-type]


def matrix_from_request(request: RouteMatrixRequest, **changes: object) -> RouteMatrix:
    """A valid matrix: a /28 inside the first allocated range subnet, from a remote /28."""
    inside = next(ipaddress.ip_network(request.range_prefixes[0]).subnets(new_prefix=28))
    start = request.window.start
    data: dict[str, object] = {
        "poc_id": "poc_000001",
        "tenant": request.topology.tenant,
        "protocol": VpnProtocol.WIREGUARD,
        "entries": (
            RouteEntry(
                source_prefix="198.51.100.0/28",
                destination_prefix=str(inside),
                protocol=TransportProtocol.TCP,
                ports=(443,),
                bandwidth_mbps=50,
                rate_limit_pps=10_000,
            ),
        ),
        "dns": DnsPolicy(mode=DnsMode.NONE),
        "mtu": 1380,
        "owner": "range-team",
        "remote_owner": "partner-team",
        "window": TimeWindow(start=start + timedelta(minutes=10), end=start + timedelta(hours=3)),
        "expires_at": start + timedelta(hours=3),
        "stop_authority": ("poc-owner",),
    }
    data.update(changes)
    return RouteMatrix(**data)  # type: ignore[arg-type]


@dataclass
class FunctionSource:
    """A :class:`RouteMatrixSource` that calls a function (and records its requests)."""

    make: Callable[[RouteMatrixRequest], RouteMatrix] = matrix_from_request

    def __post_init__(self) -> None:
        self.requests: list[RouteMatrixRequest] = []

    def matrix_for(self, request: RouteMatrixRequest) -> RouteMatrix:
        self.requests.append(request)
        return self.make(request)


@dataclass
class S2SEnv(Env):
    space: AccessAddressSpace
    providers: dict[str, MockProvider]
    sites: dict[str, MockSite]
    access_adapters: dict[str, SimulatedAccessAdapter]
    keys: FakeKeyProvider


def make_s2s_env(
    store: InventoryStore,
    *,
    inventory: Inventory | None = None,
    access_sites: tuple[str, ...] = ("lab-1",),
    source: RouteMatrixSource | None = None,
    policy: AccessPolicy | None = None,
    quotas: Any = None,
) -> S2SEnv:
    """Compiler env whose ``access_sites`` have the T08 simulated access adapter registered
    on the same mock provider as the four mock families."""
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    inventory = (
        inventory_of(mock_site("lab-1", adapter_families=ALL_FAMILIES))
        if inventory is None
        else inventory
    )
    reservations = ReservationService(
        inventory=inventory,
        store=store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=quotas if quotas is not None else QUOTAS,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=store, clock=clock, ids=ids, audit=audit
    )
    space = AccessAddressSpace(
        inventory=inventory, allocations=allocations, reservations=reservations
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    providers: dict[str, MockProvider] = {}
    sites: dict[str, MockSite] = {}
    access_adapters: dict[str, SimulatedAccessAdapter] = {}
    keys = FakeKeyProvider()
    for name in sorted(inventory.site_names):
        provider = MockProvider(site=name, ids=ids)
        site = build_mock_adapters(
            provider,
            clock=clock,
            ids=ids,
            audit=audit,
            approve=lambda m: approve_manifest(m, clock, ids),
        )
        for adapter in site.adapters:
            registry.register(adapter.manifest, adapter, site=name)
        providers[name], sites[name] = provider, site
        if name in access_sites:
            access = SimulatedAccessAdapter(
                provider=provider,
                manifest=approve_manifest(access_manifest(), clock, ids),
                clock=clock,
                ids=ids,
                audit=audit,
                keys=keys,
                matrix_context=space.matrix_context,
                management_prefixes=space.pool_management_prefixes(name),
                tenant_prefixes=space.pool_tenant_prefixes(name),
            )
            registry.register(access.manifest, access, site=name)
            access_adapters[name] = access
    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
        route_matrices=source if source is not None else FunctionSource(),
        access_policy=policy,
    )
    return S2SEnv(
        clock=clock,
        ids=ids,
        audit=audit,
        store=store,
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        compiler=compiler,
        space=space,
        providers=providers,
        sites=sites,
        access_adapters=access_adapters,
        keys=keys,
    )


__all__ = [
    "ALL_FAMILIES",
    "BASE",
    "FunctionSource",
    "S2SEnv",
    "make_s2s_env",
    "matrix_from_request",
    "s2s_topology",
]
