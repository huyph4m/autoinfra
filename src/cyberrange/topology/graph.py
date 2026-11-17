"""Graph view of a topology used by semantic validation (plan §4.1, §4.2, §7).

The *flow graph* has an edge for every lab-data forwarding link (``l2_segment``,
``routed``, ``inline_forwarding`` in the ``lab_data`` plane) and every encrypted
site-to-site link. Only *transit* nodes (segments, switches, routers, inline DUTs, access
gateways, anything with the ``forwarding`` role) pass traffic between their ports; every
other node is a host that can start or end a path but never sits in the middle of one.
This strict graph answers declared reachability.

Bypass detection uses a separate fail-closed graph (:meth:`TopologyGraph.detour_paths_from`):
``l2_segment``/``routed``/``inline_forwarding`` links of *every* plane plus site-to-site
tunnels, and every multi-homed node except passive sensors and collectors is assumed to
forward, because the validator cannot know that a guest does not route.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping

from cyberrange.domain import Link, LinkType, Node, NodeRole, Plane, PortType, Topology
from cyberrange.topology.compat import (
    FORWARDING_LINK_TYPES,
    MIRROR_RECEIVER_ROLES,
    MIRROR_SOURCE_NODE_TYPES,
    TRANSIT_NODE_ROLES,
    TRANSIT_NODE_TYPES,
)


def is_forwarding_link(link: Link) -> bool:
    """True for a link that carries lab-data traffic."""
    return link.type in FORWARDING_LINK_TYPES and link.plane == Plane.LAB_DATA


def is_flow_link(link: Link) -> bool:
    """True for a link a declared flow may traverse (lab-data or site-to-site tunnel)."""
    return is_forwarding_link(link) or link.type == LinkType.ENCRYPTED_SITE_TO_SITE


def is_bypass_link(link: Link) -> bool:
    """True for a link that could carry traffic around a control, whatever its plane.

    Every ``l2_segment``/``routed``/``inline_forwarding`` link (in any plane) and every
    site-to-site tunnel. Only dedicated ``oob_management`` links and ``tap_mirror`` links
    are left out; plane separation polices those.
    """
    return link.type in FORWARDING_LINK_TYPES or link.type == LinkType.ENCRYPTED_SITE_TO_SITE


def is_transit(node: Node) -> bool:
    """True if the node passes traffic between its ports."""
    return node.type in TRANSIT_NODE_TYPES or node.role in TRANSIT_NODE_ROLES


def is_mirror_source(node: Node) -> bool:
    """True if the node can originate a mirror/SPAN copy of the traffic crossing it."""
    return node.type in MIRROR_SOURCE_NODE_TYPES or node.role == NodeRole.FORWARDING


def is_external(node: Node) -> bool:
    """True for a node outside the range (customer/vendor enclave)."""
    return (
        node.type.value == "external_enclave"
        or node.role == NodeRole.EXTERNAL_ENCLAVE
        or node.plane == Plane.EXTERNAL_POC
    )


class TopologyGraph:
    """Precomputed adjacency and observation data for one topology."""

    def __init__(self, topology: Topology) -> None:
        self.topology = topology
        self.nodes: dict[str, Node] = {n.id: n for n in topology.nodes}
        self.links_of: dict[str, list[Link]] = {n.id: [] for n in topology.nodes}
        for link in topology.links:
            for node_id in sorted({ep.node for ep in link.endpoints}):
                self.links_of[node_id].append(link)
        self.transit: frozenset[str] = frozenset(n.id for n in topology.nodes if is_transit(n))
        # node -> sorted [(peer, link_id)] over flow links
        self.adjacency: dict[str, list[tuple[str, str]]] = {n.id: [] for n in topology.nodes}
        for link in topology.links:
            if is_flow_link(link):
                a, b = link.endpoints
                if a.node != b.node:
                    self.adjacency[a.node].append((b.node, link.id))
                    self.adjacency[b.node].append((a.node, link.id))
        for peers in self.adjacency.values():
            peers.sort()
        # Fail-closed graph for bypass search: links of any plane, and every node that
        # could forward (anything multi-homed except evidence receivers) is transit.
        self.bypass_adjacency: dict[str, list[tuple[str, str]]] = {n.id: [] for n in topology.nodes}
        for link in topology.links:
            if is_bypass_link(link):
                a, b = link.endpoints
                if a.node != b.node:
                    self.bypass_adjacency[a.node].append((b.node, link.id))
                    self.bypass_adjacency[b.node].append((a.node, link.id))
        for peers in self.bypass_adjacency.values():
            peers.sort()
        self.bypass_transit: frozenset[str] = self.transit | frozenset(
            n.id
            for n in topology.nodes
            if n.role not in MIRROR_RECEIVER_ROLES
            and len({link for _, link in self.bypass_adjacency[n.id]}) >= 2
        )
        self.mirrored_by: dict[str, frozenset[str]] = self._mirrors()
        self.observed: frozenset[str] = self._observed()

    # ------------------------------------------------------------------ ports

    def port_type(self, node_id: str, port_id: str) -> PortType:
        return self.nodes[node_id].port(port_id).type

    def forwarding_links(self, node_id: str) -> list[Link]:
        """Lab-data forwarding links attached to the node (link-ID order)."""
        return [link for link in self.links_of[node_id] if is_forwarding_link(link)]

    # ------------------------------------------------------------ observation

    def _mirrors(self) -> dict[str, frozenset[str]]:
        """Receiver node -> nodes whose traffic is mirrored to it by a valid tap link."""
        result: dict[str, set[str]] = {}
        for link in self.topology.links:
            if link.type != LinkType.TAP_MIRROR:
                continue
            source, receiver = (self.nodes[ep.node] for ep in link.endpoints)
            if is_mirror_source(source) and receiver.role in MIRROR_RECEIVER_ROLES:
                result.setdefault(receiver.id, set()).add(source.id)
        return {receiver: frozenset(sources) for receiver, sources in result.items()}

    def _observed(self) -> frozenset[str]:
        """Nodes with an observation point.

        A node is observed when its traffic is mirrored to a sensor/collector, or when it
        exports telemetry over evidence-plane links that reach a collector.
        """
        observed: set[str] = set()
        for sources in self.mirrored_by.values():
            observed |= sources
        evidence: dict[str, set[str]] = {n: set() for n in self.nodes}
        for link in self.topology.links:
            if link.plane == Plane.EVIDENCE and link.type != LinkType.TAP_MIRROR:
                a, b = link.endpoints
                evidence[a.node].add(b.node)
                evidence[b.node].add(a.node)
        seen: set[str] = set()
        for start in sorted(self.nodes):
            if start in seen or not evidence[start]:
                continue
            component = {start}
            queue = deque([start])
            while queue:
                for peer in sorted(evidence[queue.popleft()]):
                    if peer not in component:
                        component.add(peer)
                        queue.append(peer)
            seen |= component
            if any(self.nodes[n].role == NodeRole.COLLECTOR for n in component):
                observed |= {n for n in component if self.nodes[n].role != NodeRole.COLLECTOR}
        return frozenset(observed)

    def coverage(self, inspection_node: str) -> frozenset[str]:
        """Nodes at which ``inspection_node`` sees traffic.

        An inline device sees what crosses itself. A passive sensor (or collector) sees
        what crosses the nodes mirrored to it - possibly nothing.
        """
        node = self.nodes[inspection_node]
        if node.role in MIRROR_RECEIVER_ROLES:
            return self.mirrored_by.get(inspection_node, frozenset())
        return frozenset({inspection_node})

    # ------------------------------------------------------------------ paths

    def paths_from(
        self, source: str, removed: Iterable[str] = ()
    ) -> dict[str, tuple[str, str] | None]:
        """Breadth-first tree from ``source``: node -> (previous node, link) or ``None``.

        Uses the strict lab-data graph (declared reachability). Paths only continue
        through transit nodes and never enter a ``removed`` node.
        """
        return self._tree(source, removed, self.adjacency, self.transit)

    def detour_paths_from(
        self, source: str, removed: Iterable[str] = ()
    ) -> dict[str, tuple[str, str] | None]:
        """Like :meth:`paths_from` on the fail-closed bypass graph.

        Links of every plane count, and any multi-homed node other than a passive sensor
        or collector is assumed able to forward: the validator cannot know a guest does
        not route, so a path through it is a possible bypass.
        """
        return self._tree(source, removed, self.bypass_adjacency, self.bypass_transit)

    @staticmethod
    def _tree(
        source: str,
        removed: Iterable[str],
        adjacency: Mapping[str, list[tuple[str, str]]],
        transit: frozenset[str],
    ) -> dict[str, tuple[str, str] | None]:
        blocked = set(removed)
        parents: dict[str, tuple[str, str] | None] = {}
        if source in blocked:
            return parents
        parents[source] = None
        queue = deque([source])
        while queue:
            current = queue.popleft()
            if current != source and current not in transit:
                continue
            for peer, link_id in adjacency[current]:
                if peer not in parents and peer not in blocked:
                    parents[peer] = (current, link_id)
                    queue.append(peer)
        return parents

    @staticmethod
    def trace(
        parents: Mapping[str, tuple[str, str] | None], target: str
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """``(nodes, links)`` of the tree path ending at ``target``."""
        nodes = [target]
        links: list[str] = []
        step = parents[target]
        while step is not None:
            nodes.append(step[0])
            links.append(step[1])
            step = parents[step[0]]
        return tuple(reversed(nodes)), tuple(reversed(links))

    def on_simple_path(self, node: str, source: str, target: str) -> bool:
        """True if some loop-free ``source`` → ``target`` path passes through ``node``.

        Equivalent to two internally vertex-disjoint paths ``node`` → ``source`` and
        ``node`` → ``target`` whose intermediate nodes are all transit nodes; found with
        two rounds of augmenting paths on the node-split graph.
        """
        if node in (source, target):
            return target in self.paths_from(source)
        if node not in self.transit or source == target:
            return False
        usable = self.transit | {source, target}
        sink = ("sink", "")
        capacity: dict[tuple[str, str], dict[tuple[str, str], int]] = {sink: {}}

        def arc(a: tuple[str, str], b: tuple[str, str], cap: int) -> None:
            capacity.setdefault(a, {})[b] = capacity.setdefault(a, {}).get(b, 0) + cap
            capacity.setdefault(b, {}).setdefault(a, 0)

        for name in sorted(usable):
            arc(("in", name), ("out", name), 2 if name == node else 1)
            if name in (source, target):
                arc(("out", name), sink, 1)
                continue  # an end of the path is never an intermediate node
            for peer, _ in self.adjacency[name]:
                if peer in usable and peer != node:
                    arc(("out", name), ("in", peer), 1)
        start = ("in", node)
        for _ in range(2):
            previous: dict[tuple[str, str], tuple[str, str]] = {}
            queue = deque([start])
            while queue and sink not in previous:
                current = queue.popleft()
                for nxt in sorted(capacity[current]):
                    if capacity[current][nxt] > 0 and nxt not in previous and nxt != start:
                        previous[nxt] = current
                        queue.append(nxt)
            if sink not in previous:
                return False
            step = sink
            while step != start:
                prior = previous[step]
                capacity[prior][step] -= 1
                capacity[step][prior] += 1
                step = prior
        return True

    # ------------------------------------------------------------ L2 domains

    def broadcast_domains(self) -> dict[str, str]:
        """Link ID -> representative link ID of its broadcast domain.

        Links attached to same-typed ports of one segment or switch share a domain, as do
        the two ``inline_forwarding`` sides of an inline DUT (which may be transparent).
        Every other link is a domain of its own.
        """
        parent = {link.id: link.id for link in self.topology.links}

        def find(item: str) -> str:
            while parent[item] != item:
                parent[item] = parent[parent[item]]
                item = parent[item]
            return item

        def union(a: str, b: str) -> None:
            ra, rb = sorted((find(a), find(b)))
            parent[rb] = ra

        for node in self.topology.nodes:
            groups: dict[str, list[str]] = {}
            for link in self.links_of[node.id]:
                for ep in link.endpoints:
                    if ep.node != node.id:
                        continue
                    if node.type.value in ("network", "switch"):
                        if link.type != LinkType.TAP_MIRROR:
                            groups.setdefault(self.port_type(node.id, ep.port), []).append(link.id)
                    elif (
                        node.role == NodeRole.INLINE_DUT and link.type == LinkType.INLINE_FORWARDING
                    ):
                        groups.setdefault("inline", []).append(link.id)
            for members in groups.values():
                for other in members[1:]:
                    union(members[0], other)
        return {link_id: find(link_id) for link_id in sorted(parent)}
