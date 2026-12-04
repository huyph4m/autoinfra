"""Semantic topology validation (plan §4.1, §4.2, §7, §10.1 step 2).

:func:`validate_topology` never stops at the first problem: it returns a
:class:`ValidationReport` with every diagnostic, in a stable sorted order. Structural
problems (dangling endpoints, duplicate IDs, ...) are rejected earlier by the domain
model; :func:`validate_data` turns those into diagnostics too.

Diagnostic codes are listed in :data:`DIAGNOSTIC_CODES`.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from cyberrange.domain import (
    ControlClass,
    DefinitionLookup,
    DomainValidationError,
    Link,
    LinkType,
    Node,
    NodeRole,
    NodeType,
    Plane,
    PortType,
    Topology,
    load_yaml,
)
from cyberrange.topology.approvals import (
    ApprovalLookup,
    ApprovalSource,
    ApprovalState,
    approvals_for,
)
from cyberrange.topology.budget import VALIDATION_BUDGET, check_validation_budget
from cyberrange.topology.compat import (
    EVIDENCE_PORT_TYPES,
    FORWARDING_LINK_TYPES,
    LINK_PORT_TYPES,
    MIRROR_RECEIVER_ROLES,
    PORT_PLANES,
)
from cyberrange.topology.definitions import (
    DEFINITION_CODES,
    DefinitionSource,
    check_node,
    lookup_for,
)
from cyberrange.topology.diagnostics import Diagnostic, Severity, ValidationReport
from cyberrange.topology.graph import (
    TopologyGraph,
    is_external,
    is_forwarding_link,
    is_mirror_source,
)

DIAGNOSTIC_CODES: dict[str, tuple[Severity, str]] = {
    # typed ports and links
    "port_link_incompatible": (Severity.ERROR, "port type not allowed on this link type"),
    "port_type_mismatch": (Severity.ERROR, "a link joins ports of two different types"),
    "mirror_endpoint_invalid": (
        Severity.ERROR,
        "tap/mirror link does not run from a forwarding node to a sensor or collector",
    ),
    "inline_link_without_dut": (
        Severity.ERROR,
        "inline_forwarding link with no inline DUT at either end",
    ),
    "bandwidth_exceeds_port_speed": (Severity.WARNING, "link bandwidth above a port's speed"),
    # addressing
    "subnet_overlap": (Severity.ERROR, "two broadcast domains use overlapping subnets"),
    "address_outside_subnet": (Severity.ERROR, "port address is not inside its link's subnet"),
    "duplicate_address": (Severity.ERROR, "the same IP address is assigned to two ports"),
    # flows
    "flow_role_missing": (Severity.ERROR, "no node has a declared flow's source/target role"),
    "flow_unreachable": (Severity.ERROR, "declared flow has no lab-data path"),
    "inspection_bypass": (
        Severity.ERROR,
        "a lab-data path of a flow avoids its required inspection node",
    ),
    "missing_observation_point": (Severity.ERROR, "no sensor/collector observes a flow"),
    "link_inspection_unmet": (
        Severity.ERROR,
        "link requires inspection but neither end is an inline DUT or mirrored to a sensor",
    ),
    # placement patterns
    "sensor_non_mirror_attachment": (
        Severity.ERROR,
        "passive sensor attached by something other than a tap/mirror link",
    ),
    "sensor_on_forwarding_path": (Severity.ERROR, "passive sensor placed in a forwarding path"),
    "ids_not_passive": (Severity.ERROR, "IDS control class on a node that is not passive"),
    "sensor_without_mirror": (Severity.WARNING, "passive sensor receives no mirrored traffic"),
    "inline_dut_attachments": (
        Severity.ERROR,
        "inline DUT lacks exactly one ingress and one egress forwarding attachment",
    ),
    # plane separation and egress
    "plane_separation": (Severity.ERROR, "management/control/lab-data/access zones are mixed"),
    "evidence_path_in_band": (Severity.ERROR, "evidence path is not out of band"),
    "external_enclave_unlinked": (
        Severity.ERROR,
        "external enclave without an encrypted site-to-site link",
    ),
    "external_link_not_encrypted": (
        Severity.ERROR,
        "external enclave attached by a link that is not encrypted site-to-site",
    ),
    "site_to_site_endpoints": (
        Severity.ERROR,
        "site-to-site link does not join exactly one external enclave to a range node",
    ),
    "egress_allowance_missing": (
        Severity.ERROR,
        "external enclave without an explicit egress allowance",
    ),
    "egress_too_broad": (
        Severity.ERROR,
        "egress allowances (alone or together) cover a prefix broader than the minimum",
    ),
    "default_route_forbidden": (
        Severity.ERROR,
        "access/site-to-site routes (alone or together) cover the default route",
    ),
    "route_too_broad": (
        Severity.ERROR,
        "access/site-to-site routes (alone or together) cover a prefix broader than the minimum",
    ),
    # approvals
    "component_unapproved": (Severity.ERROR, "catalog component is not approved"),
    "component_unknown": (Severity.ERROR, "component is not in the catalog"),
    "image_unapproved": (Severity.ERROR, "image/firmware version is not approved"),
    "image_unknown": (Severity.ERROR, "image/firmware version is not in the catalog"),
    "licence_unapproved": (Severity.ERROR, "required licence is not approved"),
    "licence_unknown": (Severity.ERROR, "licence status cannot be determined"),
    "image_unspecified": (
        Severity.ERROR,
        "vm/container node names neither component nor image, so it cannot be approved",
    ),
    # node definitions (T44)
    **{code: (Severity.ERROR, summary) for code, summary in DEFINITION_CODES.items()},
    # documents that do not parse (validate_data only)
    "schema_error": (Severity.ERROR, "document does not match the topology schema"),
}
"""Every code the validator can emit: ``code -> (severity, summary)``.

:func:`validate_data` can additionally emit the domain's structural codes
(``duplicate_node_id``, ``dangling_link_endpoint``, ``port_already_linked``, ...) and
loader codes (``yaml_syntax``, ``yaml_duplicate_key``) as errors.
"""

_RESTRICTED_NODE_PLANES = frozenset({Plane.MANAGEMENT, Plane.CONTROL, Plane.EVIDENCE})
_RESTRICTED_ROUTE_PLANES = frozenset({Plane.ACCESS, Plane.EXTERNAL_POC})
_COMPUTE_TYPES = frozenset({NodeType.VM, NodeType.CONTAINER})
_ACCESS_BRIDGE_TYPES = frozenset({NodeType.ACCESS_GATEWAY, NodeType.JUMP_HOST})
_ACCESS_BRIDGE_ROLES = frozenset({NodeRole.ACCESS_GATEWAY, NodeRole.JUMP_HOST})


class _Run:
    """One validation pass over one topology."""

    def __init__(
        self,
        topology: Topology,
        approvals: ApprovalLookup,
        min_prefixlen: Mapping[int, int],
        definitions: DefinitionSource | None = None,
    ) -> None:
        # An approvals object that is itself a DefinitionLookup (the registry's scoped
        # lookup is both) resolves pins when no separate lookup is given.
        if definitions is None and isinstance(approvals, DefinitionLookup):
            definitions = approvals
        self.definitions = definitions
        self.topology = topology
        self.approvals = approvals
        self.min_prefixlen = min_prefixlen
        self.graph = TopologyGraph(topology)
        self.found: list[Diagnostic] = []

    def add(
        self,
        code: str,
        message: str,
        *,
        nodes: tuple[str, ...] = (),
        links: tuple[str, ...] = (),
        ports: tuple[str, ...] = (),
        flow: str | None = None,
        field: str | None = None,
    ) -> None:
        self.found.append(
            Diagnostic(
                code=code,
                severity=DIAGNOSTIC_CODES[code][0],
                message=message,
                nodes=nodes,
                links=links,
                ports=ports,
                flow=flow,
                field=field,
            )
        )

    def run(self) -> tuple[Diagnostic, ...]:
        self.check_links()
        self.check_node_planes()
        self.check_addressing()
        self.check_sensors()
        self.check_inline_duts()
        self.check_flows()
        self.check_external()
        self.check_approvals()
        self.check_definitions()
        return tuple(self.found)

    # -------------------------------------------------- typed ports and links

    def check_links(self) -> None:
        graph = self.graph
        for link in self.topology.links:
            ends = [
                (ep, graph.nodes[ep.node], graph.port_type(ep.node, ep.port))
                for ep in link.endpoints
            ]
            allowed = LINK_PORT_TYPES[link.type]
            for ep, _, port_type in ends:
                if port_type not in allowed:
                    self.add(
                        "port_link_incompatible",
                        f"{link.type.value} link {link.id!r} cannot attach to {port_type.value} "
                        f"port {ep} (allowed port types: {', '.join(sorted(allowed))})",
                        nodes=(ep.node,),
                        links=(link.id,),
                        ports=(str(ep),),
                    )
            (ep_a, node_a, type_a), (ep_b, node_b, type_b) = ends
            if type_a != type_b:
                self.add(
                    "port_type_mismatch",
                    f"link {link.id!r} joins {type_a.value} port {ep_a} to {type_b.value} "
                    f"port {ep_b}; both ends must have the same port type",
                    nodes=(ep_a.node, ep_b.node),
                    links=(link.id,),
                    ports=(str(ep_a), str(ep_b)),
                )
            for evidence in (True, False):
                wrong = [
                    (ep, port_type)
                    for ep, _, port_type in ends
                    if link.plane not in PORT_PLANES[port_type]
                    and (port_type in EVIDENCE_PORT_TYPES) is evidence
                ]
                if wrong:
                    described = ", ".join(f"{pt.value} port {ep}" for ep, pt in wrong)
                    self.add(
                        "evidence_path_in_band" if evidence else "plane_separation",
                        f"link {link.id!r} is in the {link.plane.value} plane but attaches to "
                        f"{described}",
                        nodes=tuple(ep.node for ep, _ in wrong),
                        links=(link.id,),
                        ports=tuple(str(ep) for ep, _ in wrong),
                    )
            if link.type == LinkType.TAP_MIRROR and not (
                is_mirror_source(node_a) and node_b.role in MIRROR_RECEIVER_ROLES
            ):
                self.add(
                    "mirror_endpoint_invalid",
                    f"tap/mirror link {link.id!r} must run from a segment, switch, router or "
                    f"forwarding device (first endpoint) to a passive sensor or collector "
                    f"(second endpoint), not from {node_a.role.value} {node_a.id!r} to "
                    f"{node_b.role.value} {node_b.id!r}",
                    nodes=(node_a.id, node_b.id),
                    links=(link.id,),
                )
            if link.type == LinkType.INLINE_FORWARDING and NodeRole.INLINE_DUT not in (
                node_a.role,
                node_b.role,
            ):
                self.add(
                    "inline_link_without_dut",
                    f"inline_forwarding link {link.id!r} has no inline DUT at either end",
                    nodes=(node_a.id, node_b.id),
                    links=(link.id,),
                )
            if link.bandwidth_mbps is not None:
                for ep in link.endpoints:
                    speed = graph.nodes[ep.node].port(ep.port).speed_mbps
                    if speed is not None and link.bandwidth_mbps > speed:
                        self.add(
                            "bandwidth_exceeds_port_speed",
                            f"link {link.id!r} declares {link.bandwidth_mbps} Mbps but port "
                            f"{ep} is {speed} Mbps",
                            nodes=(ep.node,),
                            links=(link.id,),
                            ports=(str(ep),),
                        )
            if link.inspection_required and not any(
                node.role == NodeRole.INLINE_DUT or self._mirrored_to_sensor(node.id)
                for _, node, _ in ends
            ):
                self.add(
                    "link_inspection_unmet",
                    f"link {link.id!r} requires inspection but neither end is an inline DUT "
                    f"or mirrored to a passive sensor",
                    nodes=(node_a.id, node_b.id),
                    links=(link.id,),
                )

    def _mirrored_to_sensor(self, node_id: str) -> bool:
        return any(
            node_id in sources and self.graph.nodes[receiver].role == NodeRole.PASSIVE_SENSOR
            for receiver, sources in self.graph.mirrored_by.items()
        )

    # ------------------------------------------------------- plane separation

    def check_node_planes(self) -> None:
        graph = self.graph
        for node in self.topology.nodes:
            links = graph.links_of[node.id]
            out_of_band = node.plane in _RESTRICTED_NODE_PLANES or node.role == NodeRole.COLLECTOR
            if out_of_band:
                in_band = [
                    link
                    for link in links
                    if link.plane == Plane.LAB_DATA
                    or any(
                        ep.node == node.id and graph.port_type(ep.node, ep.port) == PortType.DATA
                        for ep in link.endpoints
                    )
                ]
                if in_band:
                    evidence = node.plane == Plane.EVIDENCE or node.role == NodeRole.COLLECTOR
                    self.add(
                        "evidence_path_in_band" if evidence else "plane_separation",
                        f"{node.plane.value}-plane node {node.id!r} ({node.role.value}) is "
                        f"attached to the lab-data plane",
                        nodes=(node.id,),
                        links=tuple(link.id for link in in_band),
                    )
            if node.type == NodeType.NETWORK:
                joined = [
                    (link, graph.port_type(ep.node, ep.port))
                    for link in links
                    for ep in link.endpoints
                    if ep.node == node.id and link.type != LinkType.TAP_MIRROR
                ]
                planes = sorted({link.plane.value for link, _ in joined})
                types = sorted({port_type.value for _, port_type in joined})
                if len(planes) > 1 or len(types) > 1:
                    self.add(
                        "plane_separation",
                        f"segment {node.id!r} joins planes {', '.join(planes)} through "
                        f"{', '.join(types)} ports; a segment belongs to exactly one plane",
                        nodes=(node.id,),
                        links=tuple(sorted({link.id for link, _ in joined})),
                    )

            elif node.type != NodeType.NETWORK:
                self._check_bridging(node)

    def _check_bridging(self, node: Node) -> None:
        """A node on the lab-data plane must not also forward into another plane.

        Allowed: its own management port on an ``oob_management`` link (never a
        forwarding link), telemetry export from its own telemetry port straight to a
        collector over an evidence-plane link, and access-plane links on access gateways
        and jump hosts (their job is to bring users into the lab).
        """
        graph = self.graph
        links = graph.links_of[node.id]
        if not any(is_forwarding_link(link) for link in links):
            return
        bridges = node.type in _ACCESS_BRIDGE_TYPES or node.role in _ACCESS_BRIDGE_ROLES
        offending: dict[bool, list[str]] = {True: [], False: []}
        for link in links:
            if link.type not in FORWARDING_LINK_TYPES or link.plane == Plane.LAB_DATA:
                continue
            if link.plane == Plane.ACCESS and bridges:
                continue
            if link.plane == Plane.EVIDENCE:
                own = next(ep for ep in link.endpoints if ep.node == node.id)
                peer = graph.nodes[link.other_end(node.id).node]
                if (
                    graph.port_type(own.node, own.port) == PortType.TELEMETRY
                    and peer.role == NodeRole.COLLECTOR
                ):
                    continue
            offending[link.plane == Plane.EVIDENCE].append(link.id)
        for evidence, link_ids in sorted(offending.items()):
            if not link_ids:
                continue
            what = (
                "evidence-plane links other than its own telemetry export to a collector"
                if evidence
                else "forwarding links in another plane (management belongs on an "
                "oob_management link)"
            )
            self.add(
                "evidence_path_in_band" if evidence else "plane_separation",
                f"node {node.id!r} carries lab-data traffic and also {what}: "
                f"{', '.join(repr(i) for i in link_ids)}",
                nodes=(node.id,),
                links=tuple(link_ids),
            )

    # -------------------------------------------------------------- addressing

    def check_addressing(self) -> None:
        graph = self.graph
        domains = graph.broadcast_domains()
        port_link: dict[tuple[str, str], Link] = {
            (ep.node, ep.port): link for link in self.topology.links for ep in link.endpoints
        }
        # (domain, network) -> (links, ports) that declare it
        declared: dict[tuple[str, Any], tuple[set[str], set[str]]] = {}
        addresses: dict[Any, list[str]] = {}
        for link in self.topology.links:
            if link.subnet is not None:
                declared.setdefault((domains[link.id], link.subnet), (set(), set()))[0].add(link.id)
        for node in self.topology.nodes:
            for port in node.ports:
                if port.address is None:
                    continue
                ref = f"{node.id}:{port.id}"
                addresses.setdefault(port.address.ip, []).append(ref)
                attached = port_link.get((node.id, port.id))
                domain = domains[attached.id] if attached is not None else f"port {ref}"
                declared.setdefault((domain, port.address.network), (set(), set()))[1].add(ref)
                if (
                    attached is not None
                    and attached.subnet is not None
                    and port.address.ip not in attached.subnet
                ):
                    self.add(
                        "address_outside_subnet",
                        f"port {ref} has address {port.address} outside subnet "
                        f"{attached.subnet} of link {attached.id!r}",
                        nodes=(node.id,),
                        links=(attached.id,),
                        ports=(ref,),
                    )
        for address in sorted(addresses, key=lambda a: (a.version, int(a))):
            refs = sorted(addresses[address])
            if len(refs) > 1:
                self.add(
                    "duplicate_address",
                    f"address {address} is assigned to {', '.join(refs)}",
                    nodes=tuple(sorted({r.split(":", 1)[0] for r in refs})),
                    ports=tuple(refs),
                )
        entries = sorted(
            declared.items(),
            key=lambda item: (
                item[0][1].version,
                int(item[0][1].network_address),
                item[0][1].prefixlen,
                item[0][0],
            ),
        )
        for index, ((domain_a, net_a), (links_a, ports_a)) in enumerate(entries):
            for (domain_b, net_b), (links_b, ports_b) in entries[index + 1 :]:
                if net_a.version != net_b.version or not net_a.overlaps(net_b):
                    continue
                if domain_a == domain_b and net_a == net_b:
                    continue
                where = "within one segment" if domain_a == domain_b else "in separate segments"
                self.add(
                    "subnet_overlap",
                    f"subnets {net_a} and {net_b} overlap {where}",
                    links=tuple(sorted(links_a | links_b)),
                    ports=tuple(sorted(ports_a | ports_b)),
                )

    # ------------------------------------------------------ placement patterns

    def check_sensors(self) -> None:
        graph = self.graph
        for node in self.topology.nodes:
            if node.control_class == ControlClass.IDS and node.role != NodeRole.PASSIVE_SENSOR:
                self.add(
                    "ids_not_passive",
                    f"IDS {node.id!r} has role {node.role.value}; an IDS must be a passive "
                    f"sensor and never sit in the forwarding path",
                    nodes=(node.id,),
                )
            if node.role != NodeRole.PASSIVE_SENSOR:
                continue
            for link in graph.links_of[node.id]:
                if link.type in (LinkType.TAP_MIRROR, LinkType.OOB_MANAGEMENT):
                    continue
                if link.plane == Plane.EVIDENCE:
                    continue  # telemetry export to a collector
                self.add(
                    "sensor_non_mirror_attachment",
                    f"passive sensor {node.id!r} is attached by {link.type.value} link "
                    f"{link.id!r}; a sensor receives traffic only through tap/mirror links",
                    nodes=(node.id,),
                    links=(link.id,),
                )
            forwarding = graph.forwarding_links(node.id)
            if len(forwarding) >= 2:
                self.add(
                    "sensor_on_forwarding_path",
                    f"passive sensor {node.id!r} sits between forwarding links "
                    f"{', '.join(repr(link.id) for link in forwarding)}; packet forwarding "
                    f"must never depend on a sensor",
                    nodes=(node.id,),
                    links=tuple(link.id for link in forwarding),
                )
            if not graph.mirrored_by.get(node.id):
                self.add(
                    "sensor_without_mirror",
                    f"passive sensor {node.id!r} receives no mirrored traffic",
                    nodes=(node.id,),
                )

    def check_inline_duts(self) -> None:
        graph = self.graph
        for node in self.topology.nodes_with_role(NodeRole.INLINE_DUT):
            forwarding = graph.forwarding_links(node.id)
            peers = {link.other_end(node.id).node for link in forwarding}
            if len(forwarding) != 2 or len(peers) != 2:
                self.add(
                    "inline_dut_attachments",
                    f"inline DUT {node.id!r} has {len(forwarding)} lab-data forwarding "
                    f"attachment(s) to {len(peers)} neighbour(s); it needs exactly one ingress "
                    f"and one egress to different neighbours",
                    nodes=(node.id,),
                    links=tuple(link.id for link in forwarding),
                )

    # -------------------------------------------------------------------- flows

    def check_flows(self) -> None:
        graph = self.graph
        for flow in self.topology.expected_flows:
            sources = [n.id for n in self.topology.nodes_with_role(flow.source_role)]
            targets = [n.id for n in self.topology.nodes_with_role(flow.target_role)]
            for side, role, found in (
                ("source", flow.source_role, sources),
                ("target", flow.target_role, targets),
            ):
                if not found:
                    self.add(
                        "flow_role_missing",
                        f"flow {flow.id!r} has {side} role {role.value} but no node has it",
                        flow=flow.id,
                    )
            if not sources or not targets:
                continue
            trees = {s: graph.paths_from(s) for s in sources}
            pairs = [(s, t) for s in sources for t in targets if s != t and t in trees[s]]
            for source in sources:
                if not any(s == source for s, _ in pairs):
                    self.add(
                        "flow_unreachable",
                        f"flow {flow.id!r}: source {source!r} has no lab-data path to any "
                        f"{flow.target_role.value} node",
                        nodes=(source,),
                        flow=flow.id,
                    )
            for target in targets:
                if not any(t == target for _, t in pairs):
                    self.add(
                        "flow_unreachable",
                        f"flow {flow.id!r}: target {target!r} has no lab-data path from any "
                        f"{flow.source_role.value} node",
                        nodes=(target,),
                        flow=flow.id,
                    )
            inspection = flow.required_inspection
            coverage = graph.coverage(inspection) if inspection is not None else frozenset()
            for source, target in pairs:
                if inspection is not None and source not in coverage and target not in coverage:
                    detour = graph.detour_paths_from(source, removed=coverage)
                    if target in detour:
                        path_nodes, path_links = graph.trace(detour, target)
                        self.add(
                            "inspection_bypass",
                            f"flow {flow.id!r}: path {' -> '.join(path_nodes)} reaches "
                            f"{target!r} from {source!r} without crossing required "
                            f"inspection node {inspection!r}",
                            nodes=(source, target, inspection),
                            links=path_links,
                            flow=flow.id,
                        )
                if not any(
                    graph.on_simple_path(node_id, source, target)
                    for node_id in sorted(graph.observed)
                ):
                    self.add(
                        "missing_observation_point",
                        f"flow {flow.id!r}: no node on a path from {source!r} to {target!r} is "
                        f"mirrored to a sensor/collector or exports telemetry to a collector",
                        nodes=(source, target),
                        flow=flow.id,
                    )

    # ---------------------------------------------------------------- external

    def check_external(self) -> None:
        graph = self.graph
        for link in self.topology.links:
            if link.type != LinkType.ENCRYPTED_SITE_TO_SITE:
                continue
            outside = [ep.node for ep in link.endpoints if is_external(graph.nodes[ep.node])]
            if len(outside) != 1:
                self.add(
                    "site_to_site_endpoints",
                    f"site-to-site link {link.id!r} joins {len(outside)} external enclave(s); "
                    f"it must join exactly one external enclave to one range node",
                    nodes=tuple(ep.node for ep in link.endpoints),
                    links=(link.id,),
                )
        rules = {rule.id: rule for rule in self.topology.egress.allow}
        for aggregate, refs in _broad_aggregates(
            [(rule.destination, rule.id) for rule in rules.values()], self.min_prefixlen
        ):
            sources = sorted({rules[r].source_node for r in refs if rules[r].source_node})
            self.add(
                "egress_too_broad",
                f"egress rule(s) {', '.join(repr(r) for r in refs)} together allow "
                f"{aggregate}, broader than /{self.min_prefixlen[aggregate.version]}; "
                f"egress allowances must name specific prefixes",
                nodes=tuple(sources),
            )
        routed = [
            (route.destination, link.id)
            for link in self.topology.links
            if link.plane in _RESTRICTED_ROUTE_PLANES
            or link.type == LinkType.ENCRYPTED_SITE_TO_SITE
            for route in link.routes
        ]
        for aggregate, refs in _broad_aggregates(routed, self.min_prefixlen):
            default = aggregate.prefixlen == 0
            self.add(
                "default_route_forbidden" if default else "route_too_broad",
                f"routes on access/site-to-site link(s) {', '.join(repr(r) for r in refs)} "
                f"together cover {aggregate}"
                + ("" if default else f", broader than /{self.min_prefixlen[aggregate.version]}")
                + "; access and site-to-site links need specific prefixes",
                links=tuple(refs),
            )
        for node in self.topology.nodes:
            if not is_external(node):
                continue
            tunnels = [
                link
                for link in graph.links_of[node.id]
                if link.type == LinkType.ENCRYPTED_SITE_TO_SITE
            ]
            for link in graph.links_of[node.id]:
                if link.type != LinkType.ENCRYPTED_SITE_TO_SITE:
                    self.add(
                        "external_link_not_encrypted",
                        f"external enclave {node.id!r} is attached by {link.type.value} link "
                        f"{link.id!r}; only encrypted site-to-site links may leave the range",
                        nodes=(node.id,),
                        links=(link.id,),
                    )
            if not tunnels:
                self.add(
                    "external_enclave_unlinked",
                    f"external enclave {node.id!r} has no encrypted site-to-site link",
                    nodes=(node.id,),
                )
            sources = {node.id} | {link.other_end(node.id).node for link in tunnels}
            if not any(rule.source_node in sources for rule in self.topology.egress.allow):
                self.add(
                    "egress_allowance_missing",
                    f"external enclave {node.id!r} has no explicit egress allowance (an "
                    f"egress rule whose source_node is the enclave or its site-to-site peer); "
                    f"egress is default-deny",
                    nodes=(node.id,),
                    links=tuple(link.id for link in tunnels),
                )

    # --------------------------------------------------------------- approvals

    def check_approvals(self) -> None:
        for node in self.topology.nodes:
            if node.component is not None:
                state = _state(self.approvals.component_state(node.component))
                if state is not ApprovalState.APPROVED:
                    self.add(
                        f"component_{state.value}",
                        f"node {node.id!r} uses component {node.component!r}, which is "
                        f"{_STATE_TEXT[state]}",
                        nodes=(node.id,),
                    )
            if node.image is not None:
                state = _state(self.approvals.image_state(node.image))
                if state is not ApprovalState.APPROVED:
                    self.add(
                        f"image_{state.value}",
                        f"node {node.id!r} uses {node.image.kind} {node.image.name!r} version "
                        f"{node.image.version!r}, which is {_STATE_TEXT[state]}",
                        nodes=(node.id,),
                    )
            if node.component is not None or node.image is not None:
                state = _state(self.approvals.licence_state(node))
                if state is not ApprovalState.APPROVED:
                    self.add(
                        f"licence_{state.value}",
                        f"node {node.id!r}: the licence for what it runs is {_STATE_TEXT[state]}",
                        nodes=(node.id,),
                    )
            elif node.type in _COMPUTE_TYPES and node.definition is None:
                self.add(
                    "image_unspecified",
                    f"{node.type.value} node {node.id!r} names neither a catalog component "
                    f"nor an image",
                    nodes=(node.id,),
                )

    def check_definitions(self) -> None:
        """Nodes that pin a node definition (T44): resolved through the lookup, never
        substituted; each finding names the node and the field or port."""
        for node in self.topology.nodes:
            result = check_node(node, self.topology.tenant, self.definitions)
            if result is None:
                continue
            for issue in result.issues:
                self.add(
                    issue.code,
                    issue.message,
                    nodes=(node.id,),
                    ports=(issue.port,) if issue.port else (),
                    field=issue.field,
                )


_STATE_TEXT = {
    ApprovalState.UNAPPROVED: "not approved",
    ApprovalState.UNKNOWN: "not known to the catalog",
}


def _state(answer: object) -> ApprovalState:
    """Normalise a lookup answer; anything unrecognised is ``unknown`` (fail closed)."""
    try:
        return ApprovalState(answer)
    except ValueError:
        return ApprovalState.UNKNOWN


DEFAULT_MIN_PREFIXLEN: Mapping[int, int] = MappingProxyType({4: 8, 6: 32})
"""Shortest prefix an egress allowance or access/site-to-site route may cover, per IP
version: anything broader (e.g. ``/7`` for IPv4, ``/31`` for IPv6) is rejected, and so is
a set of prefixes that together aggregate to something broader (``0/1 + 128/1``)."""

_MIN_CONFIGURABLE = 2
"""A configured minimum can never be below /2, so ``/0``, ``/1`` and split defaults are
always rejected."""


def check_min_prefixlen(min_prefixlen: Mapping[int, int] | None) -> Mapping[int, int]:
    """Validate a minimum-prefix setting (``{4: n, 6: m}``); ``None`` gives the default."""
    if min_prefixlen is None:
        return DEFAULT_MIN_PREFIXLEN
    limits = {4: 32, 6: 128}
    if set(min_prefixlen) != {4, 6} or not all(
        isinstance(v, int) and not isinstance(v, bool) and _MIN_CONFIGURABLE <= v <= limits[k]
        for k, v in min_prefixlen.items()
    ):
        raise DomainValidationError(
            "min_prefixlen must map 4 and 6 to prefix lengths between /2 and the address size",
            code="invalid_min_prefixlen",
        )
    return MappingProxyType(dict(min_prefixlen))


def _broad_aggregates(
    members: list[tuple[Any, str]], min_prefixlen: Mapping[int, int]
) -> list[tuple[Any, tuple[str, ...]]]:
    """Aggregates of ``(network, ref)`` members broader than allowed, with their refs."""
    found = []
    for version in (4, 6):
        nets = [(net, ref) for net, ref in members if net.version == version]
        for aggregate in ipaddress.collapse_addresses(sorted({net for net, _ in nets})):
            if aggregate.prefixlen < min_prefixlen[version]:
                refs = tuple(sorted({ref for net, ref in nets if net.subnet_of(aggregate)}))
                found.append((aggregate, refs))
    return found


def validate_topology(
    topology: Topology,
    approvals: ApprovalSource,
    *,
    min_prefixlen: Mapping[int, int] | None = None,
    definitions: DefinitionSource | None = None,
    validation_budget: int = VALIDATION_BUDGET,
) -> ValidationReport:
    """Run every semantic rule and return all diagnostics in a stable order.

    A topology whose parameter patterns would cost more than ``validation_budget`` to
    evaluate is refused (``validation_budget_exceeded``) before any pattern runs.

    ``min_prefixlen`` overrides :data:`DEFAULT_MIN_PREFIXLEN` (never below /2).
    ``definitions`` resolves node definition pins (a lookup, or a per-tenant factory); a
    node that pins a definition with none configured is ``definition_unknown`` (fail closed).
    """
    definitions = lookup_for(definitions, topology.tenant)  # resolve a factory once
    check_validation_budget(topology, definitions, budget=validation_budget)
    return ValidationReport(
        topology_hash=topology.compute_hash(),
        diagnostics=_Run(
            topology,
            approvals_for(approvals, topology.tenant),
            check_min_prefixlen(min_prefixlen),
            definitions,
        ).run(),
    )


class TopologyValidator:
    """A validator bound to an :class:`ApprovalLookup` and prefix settings."""

    def __init__(
        self,
        approvals: ApprovalSource,
        *,
        min_prefixlen: Mapping[int, int] | None = None,
        definitions: DefinitionSource | None = None,
    ) -> None:
        self._definitions = definitions
        self._approvals = approvals
        self._min_prefixlen = check_min_prefixlen(min_prefixlen)

    def validate(self, topology: Topology) -> ValidationReport:
        return validate_topology(
            topology,
            self._approvals,
            min_prefixlen=self._min_prefixlen,
            definitions=self._definitions,
        )

    def validate_data(self, data: Mapping[str, Any] | str) -> ValidationReport:
        return validate_data(
            data, self._approvals, min_prefixlen=self._min_prefixlen, definitions=self._definitions
        )


def validate_data(
    data: Mapping[str, Any] | str,
    approvals: ApprovalSource,
    *,
    min_prefixlen: Mapping[int, int] | None = None,
    definitions: DefinitionSource | None = None,
    validation_budget: int = VALIDATION_BUDGET,
) -> ValidationReport:
    """Validate an unparsed topology document (mapping, or YAML/JSON text).

    Schema and structural failures become error diagnostics instead of an exception, so a
    caller can always show a list of problems. A document that parses is validated
    semantically as usual.
    """
    try:
        topology = Topology.parse(load_yaml(data) if isinstance(data, str) else data)
    except DomainValidationError as exc:
        return ValidationReport(diagnostics=_schema_diagnostics(exc))
    return validate_topology(
        topology,
        approvals,
        min_prefixlen=min_prefixlen,
        definitions=definitions,
        validation_budget=validation_budget,
    )


def _schema_diagnostics(exc: DomainValidationError) -> tuple[Diagnostic, ...]:
    errors = exc.details.get("errors")
    if not errors:
        return (Diagnostic(code=exc.code, severity=Severity.ERROR, message=exc.message[:4000]),)
    found = []
    for error in errors:
        kind = str(error.get("type", ""))
        structural = kind.isidentifier() and kind.islower() and kind in _STRUCTURAL_CODES
        location = error.get("loc") or "<root>"
        found.append(
            Diagnostic(
                code=kind if structural else "schema_error",
                severity=Severity.ERROR,
                message=f"{location}: {error.get('msg', '')}"[:4000],
            )
        )
    return tuple(found)


_STRUCTURAL_CODES = frozenset(
    {
        "duplicate_node_id",
        "duplicate_link_id",
        "duplicate_port_id",
        "duplicate_flow_id",
        "duplicate_egress_rule_id",
        "duplicate_note_id",
        "self_loop_link",
        "dangling_link_endpoint",
        "port_already_linked",
        "unknown_inspection_node",
        "unknown_egress_source",
        "unknown_layout_node",
        "invalid_endpoint",
        "empty_provider_binding",
        "secret_requires_ref",
        "secret_value_forbidden",
        "provider_command_forbidden",
    }
)
