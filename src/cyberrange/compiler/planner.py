"""Build the execution-plan DAG, the teardown DAG and the connectivity matrix.

This module is pure and deterministic: given the topology, the chosen site, the resolved
allocations and the bound adapters it always produces the same steps, in the same order,
with the same IDs and idempotency keys. Step IDs are derived from the revision content
hash and a per-step logical reference; idempotency keys additionally bind the reservation,
so two ranges never share a key while two compiles of one revision for one reservation
match exactly (safety invariant 4).

Provisioning stages follow plan §4.3 step 4; teardown stages follow §4.3 step 6 / §10.1
step 7. Every creating step carries the compensation that undoes it, and the teardown DAG
is the reverse-dependency order of those compensations plus the stop / collect-evidence /
reconcile passes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from cyberrange.access import RouteMatrix
from cyberrange.adapters import (
    OPERATIONS,
    AdapterRequest,
    ConnectionRef,
    Effect,
    RegisteredAdapter,
)
from cyberrange.compiler.definitions import ResolvedDefinition
from cyberrange.compiler.errors import CompilationError
from cyberrange.compiler.model import (
    AllowedPath,
    ConnectivityMatrix,
    DefinitionBinding,
    PlanStage,
    PlanStep,
    ProhibitedPath,
    SitePlacement,
    TeardownPlan,
    TeardownStage,
    TeardownStep,
    topological_order,
)
from cyberrange.compiler.realize import (
    collector_capacity,
    device_of,
    is_collector,
    is_compute,
    is_enclave,
    is_physical,
    is_segment_node,
)
from cyberrange.domain import (
    AccessGrantSpec,
    AdapterFamily,
    AdapterPin,
    LinkType,
    Node,
    NodeRole,
    Plane,
    Topology,
    VpnProtocol,
    canonical_hash,
    derive_key,
)
from cyberrange.inventory import Allocation, AllocationKind, Site
from cyberrange.topology import TopologyGraph

_TIMEOUT = {Effect.READ: 120, Effect.MUTATE: 300, Effect.CREATE: 600, Effect.DESTROY: 600}

_SEGMENT_LINK_TYPES = (
    LinkType.L2_SEGMENT,
    LinkType.ROUTED,
    LinkType.INLINE_FORWARDING,
    LinkType.OOB_MANAGEMENT,
)


@dataclass(frozen=True)
class SegmentSpec:
    """One segment the compiler creates and allocates a subnet and VLAN for."""

    purpose: str
    plane: Plane
    prefix_length: int
    requested_vlan: int | None


@dataclass(frozen=True)
class UnsupportedOperation:
    """One (element, operation) a bound adapter's manifest does not declare.

    ``element`` names the topology node or link the step realises (or the step's target
    when a step has no single element, e.g. a route); ``operation`` is the normalized
    command that would be asked of the ``family`` adapter ``adapter`` (``name@version``).
    """

    element: str
    operation: str
    family: AdapterFamily
    adapter: str


def _prefix_length(subnet: Any) -> int:
    return subnet.prefixlen if subnet is not None else 24


def segment_specs(topology: Topology) -> list[SegmentSpec]:
    """Every segment the compiler realises: one per ``network``/``switch`` node and one
    per point-to-point forwarding/OOB link (deterministic, used for both allocation and
    step building so the two never drift)."""
    segment_nodes = {n.id for n in topology.nodes if is_segment_node(n)}
    specs: list[SegmentSpec] = []
    for node in topology.nodes:
        if is_segment_node(node):
            specs.append(SegmentSpec(node.id, node.plane, 24, None))
    for link in topology.links:
        if link.type in _SEGMENT_LINK_TYPES and not any(
            ep.node in segment_nodes for ep in link.endpoints
        ):
            specs.append(SegmentSpec(link.id, link.plane, _prefix_length(link.subnet), link.vlan))
    return specs


def allocation_requests(topology: Topology) -> list[dict[str, Any]]:
    """The T05 allocation requests for the topology's segments: one subnet and one VLAN
    each (IP space and VLAN/VXLAN of plan §4.3 step 3)."""
    reqs: list[dict[str, Any]] = []
    for spec in segment_specs(topology):
        reqs.append(
            {
                "kind": "subnet",
                "purpose": spec.purpose,
                "plane": spec.plane.value,
                "prefix_length": spec.prefix_length,
            }
        )
        vlan: dict[str, Any] = {"kind": "vlan", "purpose": spec.purpose}
        if spec.requested_vlan is not None:
            vlan["vlan"] = spec.requested_vlan
        reqs.append(vlan)
    return reqs


_TEARDOWN_STAGE = {
    "compute.workload.delete": TeardownStage.REMOVE_WORKLOADS,
    "physical.device.release": TeardownStage.REMOVE_WORKLOADS,
    "network.segment.delete": TeardownStage.RELEASE_NETWORKS,
    "network.route.remove": TeardownStage.RELEASE_NETWORKS,
    "network.mirror.delete": TeardownStage.DETACH_TOOLS,
    "telemetry.collector.detach": TeardownStage.DETACH_TOOLS,
    "access.route.withdraw": TeardownStage.REVOKE_ACCESS,
    "access.grant.revoke": TeardownStage.REVOKE_ACCESS,
    "access.tunnel.delete": TeardownStage.REVOKE_ACCESS,
}

_REMOVAL_COMPS = frozenset({"compute.workload.delete", "physical.device.release"})


def _hex16(*parts: Any) -> str:
    return canonical_hash(list(parts)).split(":", 1)[1][:16]


@dataclass(frozen=True)
class ResolvedGrant:
    """One requested VPN grantee resolved to concrete range routes and expiry."""

    spec: AccessGrantSpec
    routes: tuple[str, ...]
    expires_at: datetime


@dataclass
class _Raw:
    """An internal, pre-ID description of one planned command."""

    ref: str
    stage: PlanStage
    family: AdapterFamily
    operation: str
    target: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    depends: tuple[str, ...] = ()
    covers_nodes: frozenset[str] = frozenset()
    covers_links: frozenset[str] = frozenset()
    summary: str = ""
    binding: DefinitionBinding | None = None
    connections: dict[str, ConnectionRef] = field(default_factory=dict)


@dataclass
class _TRaw:
    ref: str
    stage: TeardownStage
    family: AdapterFamily
    operation: str
    target: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    depends: tuple[str, ...] = ()
    summary: str = ""
    binding: DefinitionBinding | None = None
    connections: dict[str, ConnectionRef] = field(default_factory=dict)


def _segment_for_link(topology: Topology, link: object, segment_nodes: set[str]) -> str:
    """The segment a link attaches to: a ``network``/``switch`` endpoint, else the link."""
    for ep in link.endpoints:  # type: ignore[attr-defined]
        if ep.node in segment_nodes:
            return ep.node
    return link.id  # type: ignore[attr-defined]


def tunnel_ends(topology: Topology, link: Any) -> tuple[Any, Any]:
    """``(enclave, range-side peer)`` of a site-to-site link; anything else is rejected (the
    T04 validator already guarantees this for an approved revision)."""
    nodes = [topology.node(ep.node) for ep in link.endpoints]
    enclaves = [n for n in nodes if is_enclave(n)]
    if len(enclaves) != 1:
        raise CompilationError(
            f"site-to-site link {link.id!r} must join exactly one external enclave to one "
            "range node",
            code="revision_invalid",
            details={"link": link.id},
        )
    enclave = enclaves[0]
    peer = next(n for n in nodes if n.id != enclave.id)
    return enclave, peer


class _Builder:
    def __init__(
        self,
        topology: Topology,
        site: Site,
        placement: SitePlacement,
        bound: Mapping[AdapterFamily, RegisteredAdapter],
        allocations: Sequence[Allocation],
        matrices: Mapping[str, RouteMatrix] | None = None,
        definitions: Mapping[str, ResolvedDefinition] | None = None,
        connection: str | None = None,
        grants: Sequence[ResolvedGrant] | None = None,
        grant_specs: Sequence[AccessGrantSpec] = (),
        vpn_gateway: ConnectionRef | None = None,
    ) -> None:
        self.definitions = definitions or {}
        self.connection = connection
        self.matrices = matrices
        self.grants = grants
        self.grant_specs = tuple(grant_specs)
        self.vpn_gateway = vpn_gateway
        self.topology = topology
        self.site = site
        self.placement = placement
        self.bound = bound
        self.graph = TopologyGraph(topology)
        self.segment_nodes = {n.id for n in topology.nodes if is_segment_node(n)}
        self.compute_nodes = {n.id for n in topology.nodes if is_compute(n)}
        self.physical_nodes = {n.id for n in topology.nodes if is_physical(n)}
        self.cluster_of = {w.node: w.cluster for w in placement.workloads}
        self.datastore_of = {w.node: w.datastore for w in placement.workloads}
        self.subnet_of = {
            a.purpose: a.value for a in allocations if a.kind is AllocationKind.SUBNET and a.is_live
        }
        self.vlan_of = {
            a.purpose: a.number for a in allocations if a.kind is AllocationKind.VLAN and a.is_live
        }
        self.raws: list[_Raw] = []

    # -- helpers --------------------------------------------------------------------

    def _add(self, raw: _Raw) -> str:
        self.raws.append(raw)
        return raw.ref

    def _family(self, family: AdapterFamily) -> AdapterFamily:
        if family not in self.bound:
            raise CompilationError(
                f"no {family.value} adapter is bound at site {self.site.name}",
                code="adapter_not_registered",
                details={"family": family.value, "site": self.site.name},
            )
        return family

    def _compute_target(self, node: object) -> str:
        return node.id  # type: ignore[attr-defined]

    # -- provisioning ---------------------------------------------------------------

    def emit_raws(self) -> list[_Raw]:
        """Every planned command, in build order, *without* the coverage check. Used both
        by :meth:`build_steps` and by the pre-reservation operation-support check, which
        only needs the operations each step names, not whether every element is covered."""
        self._segments()
        self._compute()
        self._bindings_and_routes()
        self._tunnels()
        self._grants()
        self._telemetry()
        self._bootstrap()
        self._readiness()
        self._attach_definitions()
        return self.raws

    def build_steps(self) -> list[_Raw]:
        self.emit_raws()
        self._check_coverage()
        return self.raws

    # -- node definitions (T44) -----------------------------------------------------

    def _attach_definitions(self) -> None:
        """Mark the step that creates each definition-backed node with its binding. A
        definition node that no creating step realises is refused (fail closed)."""
        unrealised = []
        for node_id, resolved in sorted(self.definitions.items()):
            binding = DefinitionBinding(
                node=node_id,
                definition=resolved.pin,
                engine=resolved.engine,
                entry_point=resolved.entry_point,
                parameters=resolved.parameters,
                context=self._definition_context(node_id),
                expected_outputs=resolved.outputs,
            )
            creators = [
                r
                for r in self.raws
                if r.covers_nodes == frozenset({node_id})
                and OPERATIONS[r.operation].effect is Effect.CREATE
            ]
            if not creators:
                unrealised.append(node_id)
            for raw in creators:
                raw.binding = binding
        if unrealised:
            raise CompilationError(
                "definition-backed nodes that no plan step creates",
                code="definition_not_realisable",
                details={"nodes": unrealised},
            )

    def _definition_context(self, node_id: str) -> dict[str, Any]:
        """Compiler context for the engine: names, attachments, addresses, placement and the
        connection reference. Plain data; no credentials."""
        node = self.topology.node(node_id)
        attachments: list[dict[str, Any]] = []
        addresses: list[dict[str, Any]] = []
        port_segment: dict[str, tuple[str, str]] = {}
        for link in self.topology.links:
            for ep in link.endpoints:
                if ep.node != node_id:
                    continue
                if link.type in _SEGMENT_LINK_TYPES:
                    segment = _segment_for_link(self.topology, link, self.segment_nodes)
                    port_segment[ep.port] = (link.id, segment)
                else:
                    port_segment[ep.port] = (link.id, "")
        for port in node.ports:
            entry: dict[str, Any] = {"port": port.id, "type": port.type.value}
            link_id, segment = port_segment.get(port.id, ("", ""))
            if link_id:
                entry["link"] = link_id
            if segment:
                entry["segment"] = segment
                vlan = self.vlan_of.get(segment)
                if vlan is not None:
                    entry["vlan"] = vlan
            attachments.append(entry)
            if port.address is not None:
                address: dict[str, Any] = {"port": port.id, "address": str(port.address)}
                subnet = self.subnet_of.get(segment) if segment else None
                if subnet is not None:
                    address["subnet"] = str(subnet)
                addresses.append(address)
        context: dict[str, Any] = {
            "names": {
                "node": node.id,
                "label": node.label or node.id,
                "site": self.site.name,
            },
            "attachments": attachments,
            "addresses": addresses,
        }
        hints = self._placement_hints(node_id)
        if hints:
            context["placement"] = hints["hints"]
        if self.connection is not None:
            context["connection"] = self.connection
        return context

    def _segments(self) -> None:
        family = self._family(AdapterFamily.NETWORK)
        # One segment per network/switch node.
        for node in self.topology.nodes:
            if not is_segment_node(node):
                continue
            self._add(
                _Raw(
                    ref=f"segment:{node.id}",
                    stage=PlanStage.SEGMENTS,
                    family=family,
                    operation="network.segment.create",
                    target=node.id,
                    params=self._segment_params(node.id, node.plane),
                    covers_nodes=frozenset({node.id}),
                    summary=f"create segment for {node.id}",
                )
            )
        # One segment per point-to-point forwarding/OOB link (no network node endpoint).
        for link in self.topology.links:
            if link.type not in (
                LinkType.L2_SEGMENT,
                LinkType.ROUTED,
                LinkType.INLINE_FORWARDING,
                LinkType.OOB_MANAGEMENT,
            ):
                continue
            if any(ep.node in self.segment_nodes for ep in link.endpoints):
                continue
            requested = link.vlan
            self._add(
                _Raw(
                    ref=f"segment:{link.id}",
                    stage=PlanStage.SEGMENTS,
                    family=family,
                    operation="network.segment.create",
                    target=link.id,
                    params=self._segment_params(link.id, link.plane, requested_vlan=requested),
                    covers_links=frozenset({link.id}),
                    summary=f"create segment for link {link.id}",
                )
            )

    def _segment_params(
        self, purpose: str, plane: Plane, *, requested_vlan: int | None = None
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"plane": plane.value, "isolated": True}
        cidr = self.subnet_of.get(purpose)
        if cidr is not None:
            params["cidr"] = cidr
        vlan = self.vlan_of.get(purpose)
        if vlan is not None:
            params["vlan"] = vlan
        elif requested_vlan is not None:
            params["vlan"] = requested_vlan
        return params

    def _placement_hints(self, node_id: str) -> dict[str, Any]:
        cluster = self.cluster_of.get(node_id)
        datastore = self.datastore_of.get(node_id)
        hints: dict[str, Any] = {}
        if cluster is not None:
            hints["cluster"] = cluster
        if datastore is not None:
            hints["datastore"] = datastore
        return {"hints": hints} if hints else {}

    def _compute(self) -> None:
        family = self._family(AdapterFamily.COMPUTE)
        for node in self.topology.nodes:
            if not is_compute(node):
                continue
            template = self._image_of(node)
            common = {**self._sizing(node), **self._placement_hints(node.id)}
            if node.type.value == "container":
                if self.site.esxi is not None:
                    host_ref = self._add(
                        _Raw(
                            ref=f"compute:{node.id}:host",
                            stage=PlanStage.COMPUTE,
                            family=family,
                            operation="compute.vm.clone",
                            target=f"{node.id}-host",
                            params={"template": template, **common},
                            summary=f"container-host VM for {node.id}",
                        )
                    )
                    self._add(
                        _Raw(
                            ref=f"compute:{node.id}",
                            stage=PlanStage.COMPUTE,
                            family=family,
                            operation="compute.container.create",
                            target=node.id,
                            params={"image": template, "host": f"{node.id}-host"},
                            depends=(host_ref,),
                            covers_nodes=frozenset({node.id}),
                            summary=f"container {node.id} on {node.id}-host",
                        )
                    )
                else:
                    self._add(
                        _Raw(
                            ref=f"compute:{node.id}",
                            stage=PlanStage.COMPUTE,
                            family=family,
                            operation="compute.container.create",
                            target=node.id,
                            params={"image": template},
                            covers_nodes=frozenset({node.id}),
                            summary=f"container {node.id}",
                        )
                    )
            else:
                self._add(
                    _Raw(
                        ref=f"compute:{node.id}",
                        stage=PlanStage.COMPUTE,
                        family=family,
                        operation="compute.vm.clone",
                        target=node.id,
                        params={"template": template, **common},
                        covers_nodes=frozenset({node.id}),
                        summary=f"clone VM {node.id} from {template}",
                    )
                )
        # On an ESXi site the telemetry adapter attaches a collector to a VM named after the
        # collector node that the reservation owns, so the compiler clones it from the
        # approved collector image first. The clone has a compensation like every other
        # clone, so teardown and reconcile cover it. (The mock collector is a pure record.)
        if self.site.esxi is not None:
            for node in self.topology.nodes:
                if not is_collector(node):
                    continue
                template = self._image_of(node)
                self._add(
                    _Raw(
                        ref=f"collector-vm:{node.id}",
                        stage=PlanStage.COMPUTE,
                        family=family,
                        operation="compute.vm.clone",
                        target=node.id,
                        params={
                            "template": template,
                            **self._sizing(node),
                            **self._collector_sizing(node),
                            **self._placement_hints(node.id),
                        },
                        summary=f"clone collector VM {node.id} from {template}",
                    )
                )
        # Physical devices are reserved first (RESERVE stage).
        lab = self._family(AdapterFamily.PHYSICAL_LAB) if self.physical_nodes else None
        for node in self.topology.nodes:
            if not is_physical(node) or lab is None:
                continue
            self._add(
                _Raw(
                    ref=f"device:{node.id}",
                    stage=PlanStage.RESERVE,
                    family=lab,
                    operation="physical.device.reserve",
                    target=device_of(node),
                    covers_nodes=frozenset({node.id}),
                    summary=f"reserve device {device_of(node)} for {node.id}",
                )
            )

    def _image_of(self, node: object) -> str:
        image = node.image  # type: ignore[attr-defined]
        if image is not None:
            return f"{image.name}:{image.version}"
        component = node.component  # type: ignore[attr-defined]
        if component is not None:
            return component
        pin = node.definition  # type: ignore[attr-defined]
        if pin is not None:
            if self.site.esxi is not None:
                # No IaC engine realises definitions on a vCenter site yet (T52): refuse
                # before any side effect rather than clone a template that does not exist.
                raise CompilationError(
                    f"node {node.id!r} (definition {pin.id!r}) names no image or component "  # type: ignore[attr-defined]
                    "and no engine can realise it on a vCenter site",
                    code="definition_not_realisable",
                    details={"node": node.id, "site": self.site.name},  # type: ignore[attr-defined]
                )
            return f"definition/{pin.id}/{pin.version}"
        raise CompilationError(
            f"compute node {node.id!r} has no image or component to realise",  # type: ignore[attr-defined]
            code="revision_invalid",
            details={"node": node.id},  # type: ignore[attr-defined]
        )

    @staticmethod
    def _collector_sizing(node: Node) -> dict[str, Any]:
        """The collector clone's size: what the reservation's demand counted for it."""
        size = collector_capacity(node)
        return {"cpu": size.vcpu, "memory_mb": size.memory_mb, "disk_gb": size.storage_gb}

    def _sizing(self, node: object) -> dict[str, Any]:
        p = node.placement  # type: ignore[attr-defined]
        out: dict[str, Any] = {}
        if p.vcpu is not None:
            out["cpu"] = p.vcpu
        if p.memory_mb is not None:
            out["memory_mb"] = p.memory_mb
        if p.storage_gb is not None:
            out["disk_gb"] = p.storage_gb
        if node.os is not None:  # type: ignore[attr-defined]
            out["os"] = node.os  # type: ignore[attr-defined]
        return out

    def _bindings_and_routes(self) -> None:
        net = self._family(AdapterFamily.NETWORK)
        lab = AdapterFamily.PHYSICAL_LAB
        for link in self.topology.links:
            if link.type not in (
                LinkType.L2_SEGMENT,
                LinkType.ROUTED,
                LinkType.INLINE_FORWARDING,
                LinkType.OOB_MANAGEMENT,
            ):
                continue
            segment = _segment_for_link(self.topology, link, self.segment_nodes)
            segment_ref = f"segment:{segment}"
            for ep in link.endpoints:
                if ep.node in self.segment_nodes:
                    continue
                if ep.node in self.compute_nodes:
                    self._add(
                        _Raw(
                            ref=f"bind:{ep.node}:{ep.port}:{segment}",
                            stage=PlanStage.COMPUTE,
                            family=net,
                            operation="network.port.bind",
                            target=f"{ep.node}:{ep.port}",
                            params={"workload": ep.node, "port": ep.port, "segment": segment},
                            depends=(segment_ref, f"compute:{ep.node}"),
                            covers_links=frozenset({link.id}),
                            summary=f"bind {ep.node}:{ep.port} to {segment}",
                        )
                    )
                elif ep.node in self.physical_nodes:
                    device = device_of(self.topology.node(ep.node))
                    self._add(
                        _Raw(
                            ref=f"map:{ep.node}:{ep.port}:{segment}",
                            stage=PlanStage.APPLIANCES,
                            family=self._family(lab),
                            operation="physical.interface.map",
                            target=f"{device}-{ep.port}",
                            params={"device": device, "interface": ep.port, "segment": segment},
                            depends=(segment_ref, f"device:{ep.node}"),
                            covers_links=frozenset({link.id}),
                            summary=f"map {device}:{ep.port} to {segment}",
                        )
                    )
            for i, route in enumerate(link.routes):
                params: dict[str, Any] = {
                    "segment": segment,
                    "destination": str(route.destination),
                }
                if route.next_hop is not None:
                    params["next_hop"] = str(route.next_hop)
                self._add(
                    _Raw(
                        ref=f"route:{link.id}:{i}",
                        stage=PlanStage.SEGMENTS,
                        family=net,
                        operation="network.route.add",
                        target=f"{link.id}-route-{i}",
                        params=params,
                        depends=(segment_ref,),
                        summary=f"route {route.destination} on {segment}",
                    )
                )

    def _tunnels(self) -> None:
        """One ``access.tunnel.create`` per ``encrypted_site_to_site`` link, then one
        ``access.route.assign`` per exact destination prefix of its approved route matrix.

        ``self.matrices`` maps link ID to the validated matrix. ``None`` is only for the
        pre-reservation operation-support check, which needs the operations but not their
        parameters; a real build with a missing matrix fails closed."""
        for link in self.topology.links:
            if link.type is not LinkType.ENCRYPTED_SITE_TO_SITE:
                continue
            enclave, peer = tunnel_ends(self.topology, link)
            matrix = None if self.matrices is None else self.matrices.get(link.id)
            if matrix is None and self.matrices is not None:
                raise CompilationError(
                    f"no route matrix was resolved for site-to-site link {link.id!r}",
                    code="route_matrix_unavailable",
                    details={"link": link.id},
                )
            params: dict[str, Any] = {}
            if matrix is not None:
                assert matrix.expires_at is not None  # validated: matrix.expiry_missing
                params = {
                    "route_matrix": matrix.to_data(),
                    "expires_at": matrix.expires_at.isoformat(),
                    "vrf": f"vrf-{matrix.poc_id}",
                    "mtu": matrix.mtu,
                }
            depends = (f"compute:{peer.id}",) if peer.id in self.compute_nodes else ()
            tunnel_ref = self._add(
                _Raw(
                    ref=f"tunnel:{link.id}",
                    stage=PlanStage.ACCESS_AND_TOOLS,
                    family=AdapterFamily.ACCESS,
                    operation="access.tunnel.create",
                    target=link.id,
                    params=params,
                    depends=depends,
                    covers_nodes=frozenset({enclave.id}),
                    covers_links=frozenset({link.id}),
                    summary=f"site-to-site tunnel {link.id} between {peer.id} and {enclave.id}",
                )
            )
            prefixes = matrix.destination_prefixes if matrix is not None else ("0.0.0.0/32",)
            for i, prefix in enumerate(prefixes):
                self._add(
                    _Raw(
                        ref=f"s2s-route:{link.id}:{i}",
                        stage=PlanStage.ACCESS_AND_TOOLS,
                        family=AdapterFamily.ACCESS,
                        operation="access.route.assign",
                        target=f"{link.id}-route-{i}",
                        params={"grant": link.id, "prefix": prefix},
                        depends=(tunnel_ref,),
                        summary=f"assign {prefix} to tunnel {link.id}",
                    )
                )

    def _grants(self) -> None:
        """One ``access.grant.issue`` per requested grantee when a ``vpn_gateway`` connection
        reference is bound for the instance (task T66, carried from T56/T57).

        ``self.grants is None`` is used only by the pre-reservation operation-support check,
        which checks ``access.grant.issue`` and ``access.grant.revoke`` against the bound
        access adapter before any reservation is made."""
        if self.vpn_gateway is None:
            return
        gateway_conn = {"vpn_gateway": self.vpn_gateway}
        if self.grants is None:
            for spec in self.grant_specs:
                self._add(
                    _Raw(
                        ref=f"grant:{spec.principal}",
                        stage=PlanStage.ACCESS_AND_TOOLS,
                        family=AdapterFamily.ACCESS,
                        operation="access.grant.issue",
                        target=spec.principal,
                        connections=dict(gateway_conn),
                        summary=f"issue VPN grant for {spec.principal}",
                    )
                )
            return
        for resolved in self.grants:
            spec = resolved.spec
            deps: list[str] = []
            for target_node in spec.targets:
                if target_node in self.segment_nodes:
                    deps.append(f"segment:{target_node}")
                elif target_node in self.compute_nodes:
                    deps.append(f"compute:{target_node}")
            protocol = (spec.protocol or VpnProtocol.WIREGUARD).value
            self._add(
                _Raw(
                    ref=f"grant:{spec.principal}",
                    stage=PlanStage.ACCESS_AND_TOOLS,
                    family=AdapterFamily.ACCESS,
                    operation="access.grant.issue",
                    target=spec.principal,
                    params={
                        "principal": spec.principal,
                        "routes": list(resolved.routes),
                        "expires_at": resolved.expires_at.isoformat(),
                        "protocol": protocol,
                        "kind": spec.kind.value,
                    },
                    depends=tuple(sorted(set(deps))),
                    connections=dict(gateway_conn),
                    summary=f"issue VPN grant for {spec.principal}",
                )
            )

    def _telemetry(self) -> None:
        if (
            not any(n.role is NodeRole.COLLECTOR for n in self.topology.nodes)
            and not self._tap_links()
        ):
            return
        net = self._family(AdapterFamily.NETWORK)
        collectors = [n for n in self.topology.nodes if n.role is NodeRole.COLLECTOR]
        if collectors:
            tele = self._family(AdapterFamily.TELEMETRY)
            for node in collectors:
                self._add(
                    _Raw(
                        ref=f"telemetry:{node.id}",
                        stage=PlanStage.TELEMETRY,
                        family=tele,
                        operation="telemetry.collector.attach",
                        target=node.id,
                        depends=(
                            (f"collector-vm:{node.id}",) if self.site.esxi is not None else ()
                        ),
                        covers_nodes=frozenset({node.id}),
                        summary=f"attach collector {node.id}",
                    )
                )
            # Telemetry sources for evidence-plane export links to a collector.
            for link in self.topology.links:
                if link.type is LinkType.TAP_MIRROR or link.plane is not Plane.EVIDENCE:
                    continue
                ends = {ep.node for ep in link.endpoints}
                collector = next((c.id for c in collectors if c.id in ends), None)
                if collector is None:
                    continue
                source = next(iter(ends - {collector}), None)
                if source is None:
                    continue
                self._add(
                    _Raw(
                        ref=f"source:{link.id}",
                        stage=PlanStage.TELEMETRY,
                        family=tele,
                        operation="telemetry.source.configure",
                        target=f"{collector}-{source}",
                        params={"collector": collector, "kind": "flow", "node": source},
                        depends=self._source_depends(collector, source),
                        covers_links=frozenset({link.id}),
                        summary=f"telemetry source {source} -> {collector}",
                    )
                )
        # TAP/SPAN mirrors feed passive sensors and collectors.
        for link in self._tap_links():
            source_ep, receiver_ep = link.endpoints
            segment = (
                source_ep.node
                if source_ep.node in self.segment_nodes
                else _segment_for_link(self.topology, link, self.segment_nodes)
            )
            mode = "session" if self.site.mirroring_sessions_allowed else "promiscuous"
            depends = [f"segment:{segment}"] if segment in self.segment_nodes else []
            if receiver_ep.node in self.compute_nodes:
                depends.append(f"compute:{receiver_ep.node}")
            self._add(
                _Raw(
                    ref=f"mirror:{link.id}",
                    stage=PlanStage.TELEMETRY,
                    family=net,
                    operation="network.mirror.create",
                    target=link.id,
                    params={
                        "source_segment": segment,
                        "destination_workload": receiver_ep.node,
                        "destination_port": receiver_ep.port,
                        "mode": mode,
                    },
                    depends=tuple(depends),
                    covers_links=frozenset({link.id}),
                    summary=f"mirror {segment} to {receiver_ep.node}",
                )
            )

    def _tap_links(self) -> list[Any]:
        return [link for link in self.topology.links if link.type is LinkType.TAP_MIRROR]

    def _source_depends(self, collector: str, source: str) -> tuple[str, ...]:
        depends = [f"telemetry:{collector}"]
        if source in self.compute_nodes:
            depends.append(f"compute:{source}")
        return tuple(depends)

    def _bootstrap(self) -> None:
        compute = self.bound.get(AdapterFamily.COMPUTE)
        for node in self.topology.nodes:
            if not is_compute(node) or compute is None:
                continue
            binds = tuple(
                r.ref
                for r in self.raws
                if r.operation == "network.port.bind" and r.params.get("workload") == node.id
            )
            on_ref = self._add(
                _Raw(
                    ref=f"power:{node.id}",
                    stage=PlanStage.BOOTSTRAP,
                    family=AdapterFamily.COMPUTE,
                    operation="compute.workload.power_on",
                    target=node.id,
                    depends=(f"compute:{node.id}", *sorted(binds)),
                    summary=f"power on {node.id}",
                )
            )
            snapshot_dep = on_ref
            resolved_def = self.definitions.get(node.id)
            if resolved_def is not None and resolved_def.os_customization is not None:
                cust = resolved_def.os_customization
                cust_params: dict[str, Any] = {
                    "mode": cust["mode"],
                    "definition_id": resolved_def.pin.id,
                    "definition_version": resolved_def.pin.version,
                    "definition_digest": resolved_def.pin.digest,
                    "os_family": cust.get("os_family", "linux"),
                }
                if cust.get("interpreter"):
                    cust_params["interpreter"] = cust["interpreter"]
                if cust.get("plan_digest"):
                    cust_params["plan_digest"] = cust["plan_digest"]
                snapshot_dep = self._add(
                    _Raw(
                        ref=f"customize:{node.id}",
                        stage=PlanStage.BOOTSTRAP,
                        family=AdapterFamily.COMPUTE,
                        operation="compute.workload.customize_os",
                        target=node.id,
                        params=cust_params,
                        depends=(on_ref,),
                        summary=f"customize OS on {node.id} ({cust['mode']})",
                    )
                )
            self._add(
                _Raw(
                    ref=f"snapshot:{node.id}",
                    stage=PlanStage.BOOTSTRAP,
                    family=AdapterFamily.COMPUTE,
                    operation="compute.workload.snapshot",
                    target=node.id,
                    params={"snapshot": "ready"},
                    depends=(snapshot_dep,),
                    summary=f"reset checkpoint for {node.id}",
                )
            )
        lab = self.bound.get(AdapterFamily.PHYSICAL_LAB)
        for node in self.topology.nodes:
            if not is_physical(node) or lab is None:
                continue
            maps = tuple(
                r.ref
                for r in self.raws
                if r.operation == "physical.interface.map"
                and r.params.get("device") == device_of(node)
            )
            self._add(
                _Raw(
                    ref=f"pdu:{node.id}",
                    stage=PlanStage.BOOTSTRAP,
                    family=AdapterFamily.PHYSICAL_LAB,
                    operation="physical.pdu.power_on",
                    target=device_of(node),
                    depends=(f"device:{node.id}", *sorted(maps)),
                    summary=f"power on {device_of(node)}",
                )
            )
        tele = self.bound.get(AdapterFamily.TELEMETRY)
        for node in self.topology.nodes:
            if node.role is not NodeRole.COLLECTOR or tele is None:
                continue
            sources = tuple(
                r.ref
                for r in self.raws
                if r.operation == "telemetry.source.configure"
                and r.params.get("collector") == node.id
            )
            self._add(
                _Raw(
                    ref=f"collect:{node.id}",
                    stage=PlanStage.BOOTSTRAP,
                    family=AdapterFamily.TELEMETRY,
                    operation="telemetry.collection.start",
                    target=node.id,
                    depends=(f"telemetry:{node.id}", *sorted(sources)),
                    summary=f"start collection on {node.id}",
                )
            )

    def _readiness(self) -> None:
        bootstrap = tuple(sorted(r.ref for r in self.raws if r.stage is PlanStage.BOOTSTRAP))
        access = tuple(sorted(r.ref for r in self.raws if r.family is AdapterFamily.ACCESS))
        for family in sorted(self.bound, key=lambda f: f.value):
            conns = (
                {"vpn_gateway": self.vpn_gateway}
                if family is AdapterFamily.ACCESS and self.vpn_gateway is not None
                else {}
            )
            self._add(
                _Raw(
                    ref=f"readiness:{family.value}",
                    stage=PlanStage.READINESS,
                    family=family,
                    operation="lifecycle.observe",
                    depends=(*bootstrap, *access) if family is AdapterFamily.ACCESS else bootstrap,
                    summary=f"readiness check via {family.value} adapter",
                    connections=conns,
                )
            )

    def _check_coverage(self) -> None:
        covered_nodes = {n for r in self.raws for n in r.covers_nodes}
        covered_links = {link for r in self.raws for link in r.covers_links}
        # Inter-segment trunk links are covered by the segment node they join.
        for link in self.topology.links:
            if link.id in covered_links:
                continue
            if all(ep.node in self.segment_nodes for ep in link.endpoints):
                covered_links.add(link.id)
        missing_nodes = sorted(n.id for n in self.topology.nodes if n.id not in covered_nodes)
        missing_links = sorted(
            link.id for link in self.topology.links if link.id not in covered_links
        )
        if missing_nodes or missing_links:
            raise CompilationError(
                "some topology elements are not covered by any plan step",
                code="uncovered_element",
                details={"nodes": missing_nodes, "links": missing_links},
            )


# -- assembly -----------------------------------------------------------------------


def _step_id(revision_hash: str, ref: str) -> str:
    return "stp_" + _hex16(revision_hash, ref)


def _teardown_id(revision_hash: str, ref: str) -> str:
    return "tdr_" + _hex16(revision_hash, "teardown", ref)


def _key(reservation_id: str, revision_hash: str, ref: str) -> str:
    return derive_key("compile", reservation_id, revision_hash, ref)


def _teardown_key(reservation_id: str, revision_hash: str, ref: str) -> str:
    return derive_key("teardown", reservation_id, revision_hash, ref)


def _pin(bound: Mapping[AdapterFamily, RegisteredAdapter], family: AdapterFamily) -> AdapterPin:
    return bound[family].pin()


def _make_step(
    raw: _Raw,
    bound: Mapping[AdapterFamily, RegisteredAdapter],
    revision_hash: str,
    reservation_id: str,
) -> PlanStep:
    spec = OPERATIONS[raw.operation]
    registered = bound[raw.family]
    retry = registered.manifest.runtime.retry
    request = AdapterRequest(
        operation=raw.operation,
        idempotency_key=_key(reservation_id, revision_hash, raw.ref),
        target=raw.target,
        parameters=raw.params,
        timeout_seconds=_TIMEOUT[spec.effect],
    )
    return PlanStep(
        id=_step_id(revision_hash, raw.ref),
        stage=raw.stage,
        adapter=registered.pin(),
        request=request,
        effect=spec.effect,
        phase=spec.phase,
        depends_on=tuple(sorted(_step_id(revision_hash, d) for d in raw.depends)),
        compensation=spec.compensation,
        retry_max_attempts=retry.max_attempts,
        retry_backoff_seconds=retry.backoff_seconds,
        summary=raw.summary,
        realisation=raw.binding,
        connections=raw.connections,
    )


def _make_teardown(
    raw: _TRaw,
    bound: Mapping[AdapterFamily, RegisteredAdapter],
    revision_hash: str,
    reservation_id: str,
) -> TeardownStep:
    spec = OPERATIONS[raw.operation]
    registered = bound[raw.family]
    retry = registered.manifest.runtime.retry
    request = AdapterRequest(
        operation=raw.operation,
        idempotency_key=_teardown_key(reservation_id, revision_hash, raw.ref),
        target=raw.target,
        parameters=raw.params,
        timeout_seconds=_TIMEOUT[spec.effect],
    )
    return TeardownStep(
        id=_teardown_id(revision_hash, raw.ref),
        stage=raw.stage,
        adapter=registered.pin(),
        request=request,
        effect=spec.effect,
        phase=spec.phase,
        depends_on=tuple(sorted(_teardown_id(revision_hash, d) for d in raw.depends)),
        retry_max_attempts=retry.max_attempts,
        retry_backoff_seconds=retry.backoff_seconds,
        summary=raw.summary,
        realisation=raw.binding,
        connections=raw.connections,
    )


def _removal_binding(binding: DefinitionBinding | None) -> DefinitionBinding | None:
    """The binding for the step that removes a node: same pin and engine, no parameters, so
    the node goes through the engine that created it (T44)."""
    if binding is None:
        return None
    return DefinitionBinding(
        node=binding.node,
        definition=binding.definition,
        engine=binding.engine,
        entry_point=binding.entry_point,
        expected_outputs=(),
    )


def _teardown_raws(
    raws: Sequence[_Raw],
    bound: Mapping[AdapterFamily, RegisteredAdapter],
    vpn_gateway: ConnectionRef | None = None,
) -> list[_TRaw]:
    """Reverse-dependency-order compensations plus stop / collect-evidence / reconcile."""
    out: list[_TRaw] = []
    # Stop running things first (safe stop).
    for raw in raws:
        if raw.operation == "compute.workload.power_on":
            out.append(
                _TRaw(
                    ref=f"stop:{raw.target}",
                    stage=TeardownStage.STOP_STIMULI,
                    family=AdapterFamily.COMPUTE,
                    operation="compute.workload.power_off",
                    target=raw.target,
                    summary=f"power off {raw.target}",
                )
            )
        elif raw.operation == "physical.pdu.power_on":
            out.append(
                _TRaw(
                    ref=f"stop:{raw.target}",
                    stage=TeardownStage.STOP_STIMULI,
                    family=AdapterFamily.PHYSICAL_LAB,
                    operation="physical.pdu.power_off",
                    target=raw.target,
                    summary=f"power off {raw.target}",
                )
            )
        elif raw.operation == "telemetry.collection.start":
            out.append(
                _TRaw(
                    ref=f"stop:{raw.target}",
                    stage=TeardownStage.STOP_STIMULI,
                    family=AdapterFamily.TELEMETRY,
                    operation="telemetry.collection.stop",
                    target=raw.target,
                    summary=f"stop collection on {raw.target}",
                )
            )
    stop_refs = {t.ref for t in out}
    # Collect evidence before anything is detached (invariant 5).
    collectors = [r for r in raws if r.operation == "telemetry.collector.attach"]
    for raw in collectors:
        depends = (f"stop:{raw.target}",) if f"stop:{raw.target}" in stop_refs else ()
        out.append(
            _TRaw(
                ref=f"export:{raw.target}",
                stage=TeardownStage.COLLECT_EVIDENCE,
                family=AdapterFamily.TELEMETRY,
                operation="telemetry.artifacts.export",
                target=raw.target,
                depends=depends,
                summary=f"export evidence from {raw.target}",
            )
        )
    export_refs = {t.ref for t in out if t.stage is TeardownStage.COLLECT_EVIDENCE}
    # Compensations: detach tools, remove workloads, release networks.
    segment_binders: dict[str, set[str]] = {}
    for raw in raws:
        if raw.operation == "network.port.bind":
            segment_binders.setdefault(raw.params["segment"], set()).add(
                f"remove:{raw.params['workload']}"
            )
        elif raw.operation == "physical.interface.map":
            segment_binders.setdefault(raw.params["segment"], set()).add(
                f"remove:{raw.params['device']}"
            )
    for raw in raws:
        comp = OPERATIONS[raw.operation].compensation
        if comp is None or comp not in _TEARDOWN_STAGE:
            continue
        stage = _TEARDOWN_STAGE[comp]
        depends: tuple[str, ...] = ()
        if comp in ("compute.workload.delete", "physical.device.release"):
            depends = (f"stop:{raw.target}",) if f"stop:{raw.target}" in stop_refs else ()
            if raw.ref.startswith("collector-vm:"):
                # The collector VM goes only after its collector is detached.
                depends = (*depends, f"telemetry.collector.detach:{raw.target}")
        elif comp == "telemetry.collector.detach":
            depends = (f"export:{raw.target}",) if f"export:{raw.target}" in export_refs else ()
        elif comp == "network.segment.delete":
            # A segment comes down only after every workload bound to it is removed.
            depends = tuple(sorted(segment_binders.get(raw.target, set())))
        elif comp == "access.tunnel.delete":
            # Routes are withdrawn before the tunnel and its credentials go (invariant 7).
            depends = tuple(
                sorted(
                    f"access.route.withdraw:{r.target}"
                    for r in raws
                    if r.operation == "access.route.assign" and r.params.get("grant") == raw.target
                )
            )
        prefix = "remove" if comp in _REMOVAL_COMPS else comp
        out.append(
            _TRaw(
                ref=f"{prefix}:{raw.target}",
                stage=stage,
                family=raw.family,
                operation=comp,
                target=raw.target,
                depends=depends,
                summary=f"{comp} {raw.target}",
                binding=_removal_binding(raw.binding),
                connections=dict(raw.connections),
            )
        )
    # Access is revoked before any workload or network goes (plan §4.3 step 6; invariant 7):
    # every removal and release step waits for every access-revocation step.
    revoke_refs = tuple(sorted(t.ref for t in out if t.stage is TeardownStage.REVOKE_ACCESS))
    if revoke_refs:
        for t in out:
            if t.stage in (TeardownStage.REMOVE_WORKLOADS, TeardownStage.RELEASE_NETWORKS):
                t.depends = tuple(sorted({*t.depends, *revoke_refs}))
    # Reconcile: an idempotent cleanup sweep per adapter, last of all.
    others = tuple(sorted(r.ref for r in out))
    for family in sorted(bound, key=lambda f: f.value):
        conns = (
            {"vpn_gateway": vpn_gateway}
            if family is AdapterFamily.ACCESS and vpn_gateway is not None
            else {}
        )
        out.append(
            _TRaw(
                ref=f"reconcile:{family.value}",
                stage=TeardownStage.RECONCILE,
                family=family,
                operation="lifecycle.cleanup",
                depends=others,
                summary=f"reconcile {family.value} provider state",
                connections=conns,
            )
        )
    return out


def build_program(
    topology: Topology,
    site: Site,
    placement: SitePlacement,
    bound: Mapping[AdapterFamily, RegisteredAdapter],
    allocations: Sequence[Allocation],
    *,
    revision_hash: str,
    reservation_id: str,
    matrices: Mapping[str, RouteMatrix] | None = None,
    definitions: Mapping[str, ResolvedDefinition] | None = None,
    connection: str | None = None,
    grants: Sequence[ResolvedGrant] = (),
    vpn_gateway: ConnectionRef | None = None,
) -> tuple[tuple[PlanStep, ...], TeardownPlan, ConnectivityMatrix, tuple[AdapterPin, ...]]:
    """Build the sorted plan steps, the teardown plan, the connectivity matrix and the
    pins of every adapter the plan binds. ``matrices`` maps each site-to-site link ID to its
    validated route matrix (a link without one fails closed)."""
    builder = _Builder(
        topology,
        site,
        placement,
        bound,
        allocations,
        matrices or {},
        definitions=definitions,
        connection=connection,
        grants=grants,
        vpn_gateway=vpn_gateway,
    )
    raws = builder.build_steps()
    unbound = sorted({r.family.value for r in raws if r.family not in bound})
    if unbound:
        raise CompilationError(
            f"no adapter is bound for families {unbound} at site {site.name}",
            code="adapter_not_registered",
            details={"families": unbound, "site": site.name},
        )
    steps = topological_order(
        tuple(_make_step(raw, bound, revision_hash, reservation_id) for raw in raws)
    )
    traws = _teardown_raws(raws, bound, vpn_gateway=vpn_gateway)
    teardown_steps = topological_order(
        tuple(_make_teardown(raw, bound, revision_hash, reservation_id) for raw in traws)
    )
    teardown = TeardownPlan(reservation_id=reservation_id, steps=teardown_steps)
    connectivity = build_connectivity(topology)
    used = {raw.family for raw in raws}
    adapters = tuple(sorted((bound[f].pin() for f in used), key=lambda p: (p.family.value, p.name)))
    return steps, teardown, connectivity, adapters


def _element_of(raw: _Raw) -> str:
    """The topology element a raw realises: the node(s)/link(s) it covers, else its
    target, else its logical reference."""
    covered = sorted(raw.covers_nodes | raw.covers_links)
    if covered:
        return ",".join(covered)
    return raw.target or raw.ref


def unsupported_operations(
    topology: Topology,
    site: Site,
    placement: SitePlacement,
    bound: Mapping[AdapterFamily, RegisteredAdapter],
    *,
    grant_specs: Sequence[AccessGrantSpec] = (),
    vpn_gateway: ConnectionRef | None = None,
) -> list[UnsupportedOperation]:
    """Every provisioning step, compensation and teardown step whose operation the bound
    adapter's manifest does not declare (sorted, deterministic).

    This is pure and side-effect-free: it builds the same raws :func:`build_program` would
    (allocations do not affect which operations are emitted, only their parameters, so an
    empty allocation list is passed) and checks each operation against
    ``bound[family].manifest``. An empty result means every operation the plan, its
    compensations and its teardown would ask of each adapter is supported — so the plan
    can be executed without hitting an ``unsupported_operation`` rejection mid-provision,
    after a reservation and earlier steps have already run.
    """
    builder = _Builder(
        topology,
        site,
        placement,
        bound,
        (),
        grants=None,
        grant_specs=grant_specs,
        vpn_gateway=vpn_gateway,
    )
    raws = builder.emit_raws()
    traws = _teardown_raws(raws, bound, vpn_gateway=vpn_gateway)

    offenders: list[UnsupportedOperation] = []
    seen: set[tuple[str, str, AdapterFamily]] = set()

    def check(element: str, operation: str, family: AdapterFamily) -> None:
        registered = bound.get(family)
        if registered is not None and registered.manifest.supports(operation):
            return
        key = (element, operation, family)
        if key in seen:
            return
        seen.add(key)
        offenders.append(
            UnsupportedOperation(
                element=element,
                operation=operation,
                family=family,
                adapter=(
                    f"{registered.name}@{registered.version}"
                    if registered is not None
                    else "<unbound>"
                ),
            )
        )

    for raw in raws:
        element = _element_of(raw)
        check(element, raw.operation, raw.family)
        compensation = OPERATIONS[raw.operation].compensation
        if compensation is not None:
            check(element, compensation, raw.family)
    for traw in traws:
        check(traw.target or traw.ref, traw.operation, traw.family)

    offenders.sort(key=lambda o: (o.element, o.operation, o.family.value, o.adapter))
    return offenders


# -- connectivity matrix ------------------------------------------------------------


def build_connectivity(topology: Topology) -> ConnectivityMatrix:
    """Declared flows as allowed; cross-zone and shared-out-of-band paths as prohibited."""
    graph = TopologyGraph(topology)
    allowed: list[AllowedPath] = []
    for flow in topology.expected_flows:
        sources = topology.nodes_with_role(flow.source_role)
        targets = topology.nodes_with_role(flow.target_role)
        for src in sources:
            for dst in targets:
                if src.id == dst.id:
                    continue
                allowed.append(
                    AllowedPath(
                        flow=flow.id,
                        source=src.id,
                        target=dst.id,
                        inspection=flow.required_inspection,
                        protocol=flow.protocol.value,
                        ports=flow.ports,
                    )
                )

    prohibited: list[ProhibitedPath] = []
    nodes = list(topology.nodes)
    # A declared flow sanctions its own endpoints even across planes (e.g. an access
    # gateway reaching a lab-data target), so those pairs must not also be prohibited -
    # the readiness gate (T13) would get contradictory directives. Exclude them, in both
    # directions, from the cross-zone set.
    sanctioned = {(p.source, p.target) for p in allowed}
    sanctioned |= {(t, s) for s, t in sanctioned}
    # Cross-zone: any two nodes in different security planes must not forward traffic.
    for i, a in enumerate(nodes):
        for b in nodes[i + 1 :]:
            if a.plane is not b.plane and (a.id, b.id) not in sanctioned:
                prohibited.append(ProhibitedPath(source=a.id, target=b.id, reason="cross_zone"))

    # Shared out-of-band paths between hosts on opposite sides of an inspection node
    # (T04 review nit 12): the collector and the OOB management network must not forward.
    inspection = {n.id for n in nodes if n.role is NodeRole.INLINE_DUT}
    inspection |= {
        f.required_inspection for f in topology.expected_flows if f.required_inspection is not None
    }
    collectors = sorted(n.id for n in nodes if n.role is NodeRole.COLLECTOR)
    if inspection:
        lab_hosts = sorted(
            n.id
            for n in nodes
            if n.plane is Plane.LAB_DATA and n.id not in graph.transit and n.id not in inspection
        )
        oob_peers = _oob_membership(topology)
        for i, h1 in enumerate(lab_hosts):
            full = graph.paths_from(h1)
            cut = graph.paths_from(h1, removed=inspection)
            for h2 in lab_hosts[i + 1 :]:
                if h2 in full and h2 not in cut:  # only connected through inspection
                    if collectors and h1 in graph.observed and h2 in graph.observed:
                        prohibited.append(
                            ProhibitedPath(
                                source=h1,
                                target=h2,
                                reason="collector_no_forward",
                                via=collectors[0],
                            )
                        )
                    shared = sorted(oob_peers.get(h1, set()) & oob_peers.get(h2, set()))
                    for oob in shared:
                        prohibited.append(
                            ProhibitedPath(source=h1, target=h2, reason="oob_no_forward", via=oob)
                        )
    prohibited.sort(key=lambda p: (p.source, p.target, p.reason, p.via or ""))
    return ConnectivityMatrix(allowed=tuple(allowed), prohibited=tuple(prohibited))


def _oob_membership(topology: Topology) -> dict[str, set[str]]:
    """host -> the OOB-management nodes it shares an ``oob_management`` link with."""
    members: dict[str, set[str]] = {}
    for link in topology.links:
        if link.type is not LinkType.OOB_MANAGEMENT:
            continue
        a, b = (ep.node for ep in link.endpoints)
        members.setdefault(a, set()).add(b)
        members.setdefault(b, set()).add(a)
    return members
