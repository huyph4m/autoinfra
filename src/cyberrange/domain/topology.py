"""Canonical topology model (plan §4.1, §4.2).

Structural validation only: unique IDs, links that reference existing node ports, one link
per port, references from flows/egress/layout that resolve. Semantic validation (port/link
compatibility, bypass detection, plane separation, ...) belongs to ``cyberrange.topology``.

The model cannot express provider commands or credentials: there are no command fields,
unknown fields are rejected, and free-form ``config``/``variables`` maps refuse
credential-named keys unless the value is a :class:`SecretRef`, command/script-named keys,
and values that look like key material.

Collections are normalised to ID order, so two topologies that differ only in the order
nodes/ports/links/flows were listed are equal and hash the same. ``layout`` (canvas
hints, sticky notes and view state) is excluded from :meth:`Topology.compute_hash`.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AfterValidator,
    Field,
    FiniteFloat,
    IPvAnyAddress,
    IPvAnyInterface,
    IPvAnyNetwork,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from cyberrange.domain.common import (
    ConfigValue,
    ContentHash,
    DomainModel,
    FrozenMap,
    JsonData,
    Name,
    NotFoundError,
    PortName,
    Text,
    check_no_secrets,
    looks_like_secret_value,
)
from cyberrange.domain.definition_ref import NodeDefinitionPin
from cyberrange.domain.enums import (
    AdapterFamily,
    ControlClass,
    LinkType,
    NodeRole,
    NodeType,
    Plane,
    PortType,
    TransportProtocol,
)
from cyberrange.domain.settings import NodeSettings

TOPOLOGY_SCHEMA_VERSION = 1

DEFAULT_NODE_PLANE: dict[NodeType, Plane] = {
    NodeType.ACCESS_GATEWAY: Plane.ACCESS,
    NodeType.JUMP_HOST: Plane.ACCESS,
    NodeType.COLLECTOR: Plane.EVIDENCE,
    NodeType.EXTERNAL_ENCLAVE: Plane.EXTERNAL_POC,
}
"""Plane assigned to a node whose ``plane`` is omitted (otherwise ``lab_data``)."""

DEFAULT_LINK_PLANE: dict[LinkType, Plane] = {
    LinkType.OOB_MANAGEMENT: Plane.MANAGEMENT,
    LinkType.TAP_MIRROR: Plane.EVIDENCE,
    LinkType.ENCRYPTED_SITE_TO_SITE: Plane.EXTERNAL_POC,
}
"""Plane assigned to a link whose ``plane`` is omitted (otherwise ``lab_data``)."""

ConfigMap = Annotated[FrozenMap[Name, ConfigValue], AfterValidator(check_no_secrets)]
DisplayName = Annotated[str, StringConstraints(min_length=1, max_length=200)]
PortNumber = Annotated[int, Field(ge=1, le=65535)]
VlanId = Annotated[int, Field(ge=1, le=4094)]
LabelValue = Annotated[str, StringConstraints(max_length=200)]


def _sorted_by_id[T: Any](items: Iterable[T]) -> tuple[T, ...]:
    return tuple(sorted(items, key=lambda item: item.id))


def _default_plane(data: Any, table: dict[Any, Plane], enum: type) -> Any:
    if isinstance(data, dict) and data.get("plane") is None and "type" in data:
        try:
            kind = enum(data["type"])
        except ValueError:
            return data  # let field validation report the bad type
        return {**data, "plane": table.get(kind, Plane.LAB_DATA)}
    return data


OpaqueHints = Annotated[FrozenMap[str, JsonData], AfterValidator(check_no_secrets)]
"""Opaque JSON-like hints (designer state). Still refuses secrets and commands."""


class ProviderBinding(DomainModel):
    """Provider-neutral hint for how a node or link should be realised. Never a command.

    ``provider`` is a free name (``mock``, ``vcenter``, ...) matched against site
    inventory and the adapter registry; the domain does not enumerate providers, so
    adding one needs no change here. ``hints`` carries provider-specific placement
    details (e.g. a datastore, folder or port-group name) - scalars or secret
    references only, never credentials or commands.
    """

    provider: Name | None = None
    adapter: Name | None = None
    version: Annotated[str, StringConstraints(min_length=1, max_length=100)] | None = None
    hints: ConfigMap = Field(default_factory=dict)

    @model_validator(mode="after")
    def _named(self) -> ProviderBinding:
        if self.provider is None and self.adapter is None:
            raise PydanticCustomError(
                "empty_provider_binding", "a provider binding must name a provider or an adapter"
            )
        return self


class Port(DomainModel):
    id: PortName
    type: PortType = PortType.DATA
    speed_mbps: PositiveInt | None = None
    address: IPvAnyInterface | None = None
    vlan: VlanId | None = None
    description: Text = ""


class ImageRef(DomainModel):
    """Image or firmware a node runs (checked against the catalog by T04/T09)."""

    name: Name
    version: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    kind: Literal["image", "container_image", "firmware"] = "image"
    checksum: ContentHash | None = None


class PlacementConstraints(DomainModel):
    site: Name | None = None
    physical: bool = False
    """True for a physical device (DUT, generator) rather than a virtual workload."""
    device: Name | None = None
    """A specific physical device to bind, when one is required."""
    adapter_family: AdapterFamily | None = None
    vcpu: PositiveInt | None = None
    memory_mb: PositiveInt | None = None
    storage_gb: PositiveInt | None = None
    min_isolation_tier: Annotated[int, Field(ge=0, le=9)] | None = None
    labels: FrozenMap[Name, Annotated[str, StringConstraints(max_length=200)]] = Field(
        default_factory=dict
    )


class HealthCheck(DomainModel):
    """A declarative health probe; never a command."""

    name: Name
    kind: Literal["icmp", "tcp", "http", "agent", "adapter"]
    port: PortNumber | None = None
    path: Annotated[str, StringConstraints(max_length=200, pattern=r"^/[^\s]*$")] | None = None
    interval_seconds: PositiveInt = 30
    timeout_seconds: PositiveInt = 5


class Node(DomainModel):
    """A topology node with the attributes of plan §4.2."""

    id: Name
    type: NodeType
    role: NodeRole
    plane: Plane
    """Defaults from ``type`` when omitted (see ``DEFAULT_NODE_PLANE``)."""
    label: Annotated[str, StringConstraints(max_length=200)] = ""
    definition: NodeDefinitionPin | None = None
    """Pinned node definition (ID, version, digest); verified through ``DefinitionLookup``."""
    component: Name | None = None
    """Catalog component this node instantiates (approval checked via T04/T09)."""
    image: ImageRef | None = None
    ports: tuple[Port, ...] = ()
    placement: PlacementConstraints = PlacementConstraints()
    config_schema: Name | None = None
    config: NodeSettings = Field(default_factory=dict)
    """Structured settings: nested maps/lists within the limits of ``settings.py``."""
    health_checks: tuple[HealthCheck, ...] = ()
    control_class: ControlClass | None = None
    """Security-control class, for DUT and sensor nodes."""
    os: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,40}$")] | None = None
    """Operating-system family of endpoints/targets (e.g. ``linux``, ``windows``)."""
    range_owned: bool = False
    """Explicitly marks a node owned by the range; only such nodes may be stimulus targets."""
    provider_binding: ProviderBinding | None = None
    tags: tuple[Name, ...] = ()

    @model_validator(mode="before")
    @classmethod
    def _plane_default(cls, data: Any) -> Any:
        return _default_plane(data, DEFAULT_NODE_PLANE, NodeType)

    @field_validator("ports")
    @classmethod
    def _ports(cls, ports: tuple[Port, ...]) -> tuple[Port, ...]:
        seen: set[str] = set()
        for port in ports:
            if port.id in seen:
                raise PydanticCustomError(
                    "duplicate_port_id", "duplicate port id {port}", {"port": port.id}
                )
            seen.add(port.id)
        return _sorted_by_id(ports)

    @field_validator("tags")
    @classmethod
    def _tags(cls, tags: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(tags)))

    def port(self, port_id: str) -> Port:
        for port in self.ports:
            if port.id == port_id:
                return port
        raise NotFoundError(
            f"node {self.id!r} has no port {port_id!r}",
            code="port_not_found",
            details={"node": self.id, "port": port_id},
        )


class LinkEndpoint(DomainModel):
    """One end of a link. Accepts the shorthand string ``"node:port"`` on input."""

    node: Name
    port: PortName

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, data: Any) -> Any:
        if isinstance(data, str):
            node, sep, port = data.partition(":")
            if not sep:
                raise PydanticCustomError(
                    "invalid_endpoint",
                    "endpoint must be 'node:port' or a mapping with node and port",
                )
            return {"node": node, "port": port}
        return data

    def __str__(self) -> str:
        return f"{self.node}:{self.port}"


class StaticRoute(DomainModel):
    destination: IPvAnyNetwork
    next_hop: IPvAnyAddress | None = None


class Link(DomainModel):
    """A typed link between exactly two ports (plan §4.2).

    For directional types the order matters: ``tap_mirror`` is (mirror source → receiver,
    e.g. sensor); ``inline_forwarding`` lists the DUT side second only by convention.
    Multi-member L2 segments are modelled with a ``network`` node.
    """

    id: Name
    type: LinkType
    plane: Plane
    """Security zone; defaults from ``type`` when omitted (see ``DEFAULT_LINK_PLANE``)."""
    endpoints: tuple[LinkEndpoint, LinkEndpoint]
    bandwidth_mbps: PositiveInt | None = None
    subnet: IPvAnyNetwork | None = None
    vlan: VlanId | None = None
    routes: tuple[StaticRoute, ...] = ()
    inspection_required: bool = False
    provider_binding: ProviderBinding | None = None
    description: Text = ""

    @model_validator(mode="before")
    @classmethod
    def _plane_default(cls, data: Any) -> Any:
        return _default_plane(data, DEFAULT_LINK_PLANE, LinkType)

    def touches(self, node_id: str) -> bool:
        return any(ep.node == node_id for ep in self.endpoints)

    def other_end(self, node_id: str) -> LinkEndpoint:
        a, b = self.endpoints
        if a.node == node_id:
            return b
        if b.node == node_id:
            return a
        raise NotFoundError(
            f"link {self.id!r} does not touch node {node_id!r}",
            code="node_not_on_link",
            details={"link": self.id, "node": node_id},
        )


class ExpectedFlow(DomainModel):
    """A declared source-role → target-role flow and the node that must inspect it."""

    id: Name
    source_role: NodeRole
    target_role: NodeRole
    required_inspection: Name | None = None
    """Node that must be on every lab-data path of the flow (bypass check, T04)."""
    protocol: TransportProtocol = TransportProtocol.ANY
    ports: tuple[PortNumber, ...] = ()
    description: Text = ""

    @field_validator("ports")
    @classmethod
    def _ports(cls, ports: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(sorted(set(ports)))


class EgressRule(DomainModel):
    """An explicit egress allowance. Breadth/approval is judged by policy (T03)."""

    id: Name
    destination: IPvAnyNetwork
    protocol: TransportProtocol
    ports: tuple[PortNumber, ...] = ()
    source_node: Name | None = None
    justification: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class EgressPolicy(DomainModel):
    """Egress is default-deny; a default-allow policy cannot be expressed."""

    default_action: Literal["deny"] = "deny"
    allow: tuple[EgressRule, ...] = ()

    @field_validator("allow")
    @classmethod
    def _rules(cls, rules: tuple[EgressRule, ...]) -> tuple[EgressRule, ...]:
        return _sorted_by_id(rules)


class LayoutHint(DomainModel):
    """Designer hints for one node: canvas position plus opaque designer data."""

    x: FiniteFloat = 0.0
    y: FiniteFloat = 0.0
    extra: OpaqueHints = Field(default_factory=dict)
    """Anything else the designer wants to keep per node (size, colour, collapsed, ...)."""


class CanvasNote(DomainModel):
    """A sticky note on the designer canvas."""

    id: Name
    text: Annotated[str, StringConstraints(max_length=4000)]
    x: FiniteFloat
    y: FiniteFloat
    width: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    height: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    color: Annotated[str, StringConstraints(pattern=r"^[a-z]{1,20}$|^#[0-9a-fA-F]{6}$")] | None = (
        None
    )

    @field_validator("text")
    @classmethod
    def _no_key_material(cls, text: str) -> str:
        if looks_like_secret_value(text):
            raise PydanticCustomError("secret_value_forbidden", "note text looks like key material")
        return text


class CanvasLayout(DomainModel):
    """Designer view state: per-node hints, sticky notes and opaque view data.

    Hints only - never read by validation, compilation or provisioning, and excluded from
    :meth:`Topology.compute_hash` (plan §2: the canvas is not the source of truth).
    """

    nodes: FrozenMap[Name, LayoutHint] = Field(default_factory=dict)
    notes: tuple[CanvasNote, ...] = ()
    view: OpaqueHints = Field(default_factory=dict)
    """Opaque whole-canvas state (zoom, viewport, groups, ...)."""

    @field_validator("notes")
    @classmethod
    def _sort_notes(cls, notes: tuple[CanvasNote, ...]) -> tuple[CanvasNote, ...]:
        ids = [n.id for n in notes]
        if len(set(ids)) != len(ids):
            raise PydanticCustomError("duplicate_note_id", "canvas note ids must be unique")
        return _sorted_by_id(notes)


def _issue(issues: list[tuple[str, str]], code: str, message: str) -> None:
    issues.append((code, message))


class Topology(DomainModel):
    """A range topology: nodes, typed links, expected flows and egress policy."""

    hash_exclude: ClassVar[frozenset[str]] = frozenset({"layout"})

    schema_version: Literal[1] = TOPOLOGY_SCHEMA_VERSION
    name: DisplayName
    tenant: Name
    description: Text = ""
    nodes: tuple[Node, ...]
    links: tuple[Link, ...] = ()
    variables: ConfigMap = Field(default_factory=dict)
    expected_flows: tuple[ExpectedFlow, ...] = ()
    egress: EgressPolicy = EgressPolicy()
    layout: CanvasLayout = CanvasLayout()

    @field_validator("nodes", "links", "expected_flows")
    @classmethod
    def _sort(cls, items: tuple[Any, ...]) -> tuple[Any, ...]:
        return _sorted_by_id(items)

    @model_validator(mode="after")
    def _structure(self) -> Topology:
        issues = self.structural_issues()
        if issues:
            code = issues[0][0]
            raise PydanticCustomError(
                code,
                "topology is structurally invalid: {summary}",
                {"summary": "; ".join(f"[{c}] {m}" for c, m in issues)},
            )
        return self

    def structural_issues(self) -> list[tuple[str, str]]:
        """``(code, message)`` for every structural problem, in a stable order."""
        issues: list[tuple[str, str]] = []
        ports: dict[str, set[str]] = {}
        for node in self.nodes:
            if node.id in ports:
                _issue(issues, "duplicate_node_id", f"duplicate node id {node.id!r}")
            ports.setdefault(node.id, set()).update(p.id for p in node.ports)

        seen_links: set[str] = set()
        used: dict[tuple[str, str], str] = {}
        for link in self.links:
            if link.id in seen_links:
                _issue(issues, "duplicate_link_id", f"duplicate link id {link.id!r}")
            seen_links.add(link.id)
            a, b = link.endpoints
            if (a.node, a.port) == (b.node, b.port):
                _issue(issues, "self_loop_link", f"link {link.id!r} connects {a} to itself")
            for ep in link.endpoints:
                if ep.node not in ports:
                    _issue(
                        issues,
                        "dangling_link_endpoint",
                        f"link {link.id!r} references unknown node {ep.node!r}",
                    )
                elif ep.port not in ports[ep.node]:
                    _issue(
                        issues,
                        "dangling_link_endpoint",
                        f"link {link.id!r} references unknown port {ep}",
                    )
                key = (ep.node, ep.port)
                if key in used and used[key] != link.id:
                    _issue(
                        issues,
                        "port_already_linked",
                        f"port {ep} is used by links {used[key]!r} and {link.id!r}",
                    )
                used.setdefault(key, link.id)

        seen_flows: set[str] = set()
        for flow in self.expected_flows:
            if flow.id in seen_flows:
                _issue(issues, "duplicate_flow_id", f"duplicate expected flow id {flow.id!r}")
            seen_flows.add(flow.id)
            if flow.required_inspection is not None and flow.required_inspection not in ports:
                _issue(
                    issues,
                    "unknown_inspection_node",
                    f"flow {flow.id!r} requires inspection by unknown node "
                    f"{flow.required_inspection!r}",
                )

        seen_rules: set[str] = set()
        for rule in self.egress.allow:
            if rule.id in seen_rules:
                _issue(issues, "duplicate_egress_rule_id", f"duplicate egress rule {rule.id!r}")
            seen_rules.add(rule.id)
            if rule.source_node is not None and rule.source_node not in ports:
                _issue(
                    issues,
                    "unknown_egress_source",
                    f"egress rule {rule.id!r} references unknown node {rule.source_node!r}",
                )

        for node_id in sorted(self.layout.nodes):
            if node_id not in ports:
                _issue(issues, "unknown_layout_node", f"layout hint for unknown node {node_id!r}")
        return issues

    def to_data(self, *, exclude_defaults: bool = False) -> dict[str, Any]:
        data = super().to_data(exclude_defaults=exclude_defaults)
        # Always state the schema version, even in compact output.
        return {"schema_version": self.schema_version, **data}

    def to_yaml(self, *, exclude_defaults: bool = True) -> str:
        """YAML for Git review; compact (defaults omitted) unless asked otherwise."""
        return super().to_yaml(exclude_defaults=exclude_defaults)

    # ------------------------------------------------------------------ queries

    def node(self, node_id: str) -> Node:
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise NotFoundError(
            f"topology has no node {node_id!r}", code="node_not_found", details={"node": node_id}
        )

    def link(self, link_id: str) -> Link:
        for link in self.links:
            if link.id == link_id:
                return link
        raise NotFoundError(
            f"topology has no link {link_id!r}", code="link_not_found", details={"link": link_id}
        )

    def nodes_with_role(self, role: NodeRole) -> tuple[Node, ...]:
        return tuple(n for n in self.nodes if n.role == role)

    def nodes_of_type(self, node_type: NodeType) -> tuple[Node, ...]:
        return tuple(n for n in self.nodes if n.type == node_type)

    def links_for(self, node_id: str) -> tuple[Link, ...]:
        """Links touching ``node_id`` (in link-ID order)."""
        return tuple(link for link in self.links if link.touches(node_id))

    def without_layout(self) -> Topology:
        return self.evolve(layout=CanvasLayout())
