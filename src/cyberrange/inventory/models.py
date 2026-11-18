"""Site inventory models (plan §4.3 step 2, amendment A1), loaded from YAML.

A :class:`Site` names its compute/network provider (``esxi`` or ``mock``). An ESXi site
models what the vCenter adapter (T19) and the compiler (T10) need: the vCenter endpoint
(an endpoint name plus a :class:`~cyberrange.domain.SecretRef`, nothing else), the
datacenter, clusters with capacity, datastores with free space, approved template
locations, the parent folder/resource pool for range objects, the one distributed switch
and the VLAN range usable for range port groups. A mock site carries its capacity and
VLAN range directly.

Every site also lists its physical DUTs (with appliance interfaces), generator ports with
speeds, licences, supported adapter families and adapters, its isolation tier,
maintenance windows and the network pools used by IPAM (IP pools per plane and tenant,
VXLAN VNI ranges, the VRF limit and the DNS zone).
"""

from __future__ import annotations

import ipaddress
import itertools
from datetime import datetime
from enum import StrEnum
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    Field,
    NonNegativeInt,
    PositiveInt,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    AdapterFamily,
    ControlClass,
    DomainModel,
    DomainValidationError,
    InvariantViolationError,
    Name,
    NotFoundError,
    Plane,
    PortName,
    ResourceKind,
    SecretRef,
    Text,
    TimeWindow,
    UtcDatetime,
    find_forbidden_content,
)

HOSTNAME_PATTERN = (
    r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
Hostname = Annotated[str, Field(pattern=HOSTNAME_PATTERN, max_length=253)]
"""A DNS host name (no scheme, port, path or user info)."""

INVENTORY_PATH_PATTERN = r"^/(?:[A-Za-z0-9 _.-]+/)*[A-Za-z0-9 _.-]+$"


def _no_relative_segments(path: str) -> str:
    if any(part in {".", ".."} or part != part.strip() for part in path.split("/")[1:]):
        raise ValueError("inventory path segments must not be '.', '..' or padded")
    return path


InventoryPath = Annotated[
    str,
    Field(pattern=INVENTORY_PATH_PATTERN, max_length=400),
    AfterValidator(_no_relative_segments),
]
"""A vCenter inventory path such as ``/dc1/vm/templates/approved``."""

DNS_ZONE_PATTERN = r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$"
DnsZone = Annotated[str, Field(pattern=DNS_ZONE_PATTERN, max_length=200)]

MAX_VLAN = 4094
MAX_VNI = 16_777_215


def _screen_text(value: str, field: str) -> str:
    """Reject secret- or command-shaped content in a free-text inventory field (nit 10)."""
    if value and find_forbidden_content({field: value}):
        raise PydanticCustomError(
            "forbidden_content",
            "{field} must not contain secret- or command-like content",
            {"field": field},
        )
    return value


class ProviderKind(StrEnum):
    """The compute/network provider of a site (amendment A1)."""

    ESXI = "esxi"
    MOCK = "mock"


class Capacity(DomainModel):
    """Compute capacity (or demand): vCPU, memory and storage."""

    vcpu: NonNegativeInt = 0
    memory_mb: NonNegativeInt = 0
    storage_gb: NonNegativeInt = 0

    def plus(self, other: Capacity) -> Capacity:
        return Capacity(
            vcpu=self.vcpu + other.vcpu,
            memory_mb=self.memory_mb + other.memory_mb,
            storage_gb=self.storage_gb + other.storage_gb,
        )

    def minus(self, other: Capacity) -> Capacity:
        """Elementwise difference, floored at zero."""
        return Capacity(
            vcpu=max(0, self.vcpu - other.vcpu),
            memory_mb=max(0, self.memory_mb - other.memory_mb),
            storage_gb=max(0, self.storage_gb - other.storage_gb),
        )

    def exceeding(self, limit: Capacity) -> tuple[str, ...]:
        """Sorted names of the dimensions where this is above ``limit``."""
        return tuple(
            name
            for name in sorted(type(self).model_fields)
            if getattr(self, name) > getattr(limit, name)
        )


class IdRange(DomainModel):
    """An inclusive integer range ``[first, last]`` (VLAN IDs, VXLAN VNIs)."""

    first: PositiveInt
    last: PositiveInt

    @model_validator(mode="after")
    def _ordered(self) -> IdRange:
        if self.last < self.first:
            raise PydanticCustomError("empty_id_range", "range last must be >= first")
        return self

    def __contains__(self, value: object) -> bool:
        return isinstance(value, int) and self.first <= value <= self.last


def _check_ranges(ranges: tuple[IdRange, ...], maximum: int, what: str) -> tuple[IdRange, ...]:
    ordered = tuple(sorted(ranges, key=lambda r: r.first))
    for rng in ordered:
        if rng.last > maximum:
            raise PydanticCustomError(
                "id_range_out_of_bounds",
                "{what} range exceeds {maximum}",
                {"what": what, "maximum": maximum},
            )
    for left, right in itertools.pairwise(ordered):
        if right.first <= left.last:
            raise PydanticCustomError(
                "overlapping_id_ranges", "{what} ranges overlap", {"what": what}
            )
    return ordered


class VCenterEndpoint(DomainModel):
    """How the site agent reaches vCenter: an endpoint name and a credential reference only."""

    endpoint: Hostname
    credentials: SecretRef
    verify_tls: bool = True


class EsxiCluster(DomainModel):
    """A vCenter cluster that range VMs may be placed on, with its usable capacity."""

    name: Name
    vcpu: PositiveInt
    memory_mb: PositiveInt


class Datastore(DomainModel):
    """A datastore with the free space available to ranges and the clusters that mount it."""

    name: Name
    free_gb: PositiveInt
    clusters: tuple[Name, ...] = Field(min_length=1)

    @field_validator("clusters")
    @classmethod
    def _sorted(cls, clusters: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(clusters)))


class TemplateLocation(DomainModel):
    """An approved vCenter folder that VM templates may be cloned from."""

    name: Name
    folder: InventoryPath
    description: Text = ""

    @field_validator("description")
    @classmethod
    def _screen_description(cls, value: str) -> str:
        return _screen_text(value, "description")


class DistributedSwitch(DomainModel):
    """The existing VDS range port groups are created on (never created or removed)."""

    name: Name
    range_vlans: tuple[IdRange, ...] = Field(min_length=1)
    """VLAN IDs usable for range port groups (trunked on the VDS uplinks)."""
    mirroring_sessions_allowed: bool = True
    """False: TAP links use a promiscuous port group instead of a mirroring session."""

    @field_validator("range_vlans")
    @classmethod
    def _vlans(cls, ranges: tuple[IdRange, ...]) -> tuple[IdRange, ...]:
        return _check_ranges(ranges, MAX_VLAN, "VLAN")


class EsxiSiteConfig(DomainModel):
    """vCenter-side description of an ESXi site (amendment A1)."""

    vcenter: VCenterEndpoint
    datacenter: Name
    clusters: tuple[EsxiCluster, ...] = Field(min_length=1)
    datastores: tuple[Datastore, ...] = Field(min_length=1)
    template_locations: tuple[TemplateLocation, ...] = Field(min_length=1)
    range_folder: InventoryPath
    """Parent VM folder under which each reservation's folder is created."""
    range_resource_pool: InventoryPath
    """Parent resource pool under which each reservation's resource pool is created."""
    distributed_switch: DistributedSwitch

    @field_validator("clusters", "datastores", "template_locations")
    @classmethod
    def _sort_by_name(cls, items: tuple[DomainModel, ...]) -> tuple[DomainModel, ...]:
        return tuple(sorted(items, key=lambda item: item.name))  # type: ignore[attr-defined]

    @model_validator(mode="after")
    def _consistent(self) -> EsxiSiteConfig:
        for label, items in (
            ("cluster", self.clusters),
            ("datastore", self.datastores),
            ("template location", self.template_locations),
        ):
            names = [item.name for item in items]
            if len(names) != len(set(names)):
                raise PydanticCustomError(
                    "duplicate_name", "duplicate {label} name", {"label": label}
                )
        known = {c.name for c in self.clusters}
        for store in self.datastores:
            for cluster in store.clusters:
                if cluster not in known:
                    raise PydanticCustomError(
                        "unknown_cluster",
                        "datastore {datastore} names unknown cluster {cluster}",
                        {"datastore": store.name, "cluster": cluster},
                    )
        return self

    @property
    def capacity(self) -> Capacity:
        return Capacity(
            vcpu=sum(c.vcpu for c in self.clusters),
            memory_mb=sum(c.memory_mb for c in self.clusters),
            storage_gb=sum(d.free_gb for d in self.datastores),
        )

    def cluster(self, name: str) -> EsxiCluster:
        for cluster in self.clusters:
            if cluster.name == name:
                return cluster
        raise NotFoundError(f"no cluster {name!r}", code="cluster_not_found")

    def datastores_for(self, cluster: str) -> tuple[Datastore, ...]:
        """Datastores mounted by ``cluster``, by name."""
        return tuple(d for d in self.datastores if cluster in d.clusters)


class MockSiteConfig(DomainModel):
    """A site served by the in-memory mock provider (tests and development)."""

    capacity: Capacity
    range_vlans: tuple[IdRange, ...] = Field(min_length=1)
    mirroring_sessions_allowed: bool = True

    @field_validator("range_vlans")
    @classmethod
    def _vlans(cls, ranges: tuple[IdRange, ...]) -> tuple[IdRange, ...]:
        return _check_ranges(ranges, MAX_VLAN, "VLAN")


class PhysicalDut(DomainModel):
    """A physical device under test with its lockable appliance interfaces."""

    id: Name
    vendor: Name
    model: Annotated[str, Field(max_length=200)]
    control_classes: tuple[ControlClass, ...] = ()
    interfaces: tuple[PortName, ...] = ()
    max_throughput_mbps: PositiveInt | None = None

    @field_validator("model")
    @classmethod
    def _screen_model(cls, value: str) -> str:
        return _screen_text(value, "model")

    @field_validator("control_classes")
    @classmethod
    def _classes(cls, classes: tuple[ControlClass, ...]) -> tuple[ControlClass, ...]:
        return tuple(sorted(set(classes)))

    @field_validator("interfaces")
    @classmethod
    def _interfaces(cls, interfaces: tuple[str, ...]) -> tuple[str, ...]:
        if len(interfaces) != len(set(interfaces)):
            raise PydanticCustomError("duplicate_interface", "duplicate DUT interface")
        return tuple(sorted(interfaces))


class ApplianceInterface(DomainModel):
    """A lockable interface of a DUT (resource kind ``appliance_interface``)."""

    id: Name
    dut: Name
    interface: PortName


class GeneratorPort(DomainModel):
    """A physical traffic-generator port (resource kind ``generator_port``)."""

    id: Name
    generator: Name
    engine: Name
    """Generator engine family, e.g. ``trex`` or ``ostinato``."""
    interface: PortName
    speed_mbps: PositiveInt


class License(DomainModel):
    """A licence with a number of concurrent seats (resource kind ``license``)."""

    id: Name
    product: Name
    seats: PositiveInt = 1
    expires_at: UtcDatetime | None = None


class MaintenanceWindow(DomainModel):
    """A period during which nothing may be reserved at the site."""

    window: TimeWindow
    reason: Text = ""

    @field_validator("reason")
    @classmethod
    def _screen_reason(cls, value: str) -> str:
        return _screen_text(value, "reason")


class IpPool(DomainModel):
    """An address pool for one plane, dedicated to tenants or explicitly shared."""

    name: Name
    prefix: str
    plane: Plane
    tenants: tuple[Name, ...] = ()
    shared: bool = False
    min_prefix_length: int | None = None
    """Shortest prefix (largest subnet) that may be allocated; defaults to the pool's."""
    max_prefix_length: int | None = None
    """Longest prefix (smallest subnet); defaults to /30 (IPv4) or /127 (IPv6)."""

    @field_validator("prefix")
    @classmethod
    def _prefix(cls, value: str) -> str:
        try:
            network = ipaddress.ip_network(value, strict=True)
        except ValueError:
            raise PydanticCustomError(
                "invalid_prefix", "pool prefix must be a network address with a prefix length"
            ) from None
        return str(network)

    @field_validator("tenants")
    @classmethod
    def _tenants(cls, tenants: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(tenants)))

    @model_validator(mode="after")
    def _consistent(self) -> IpPool:
        if self.shared == bool(self.tenants):
            raise PydanticCustomError(
                "pool_tenancy_required",
                "pool {pool} must either list tenants or be marked shared (not both)",
                {"pool": self.name},
            )
        network = self.network
        low = self.min_prefix_length if self.min_prefix_length is not None else network.prefixlen
        high = self.max_prefix_length
        if high is None:
            high = 30 if network.version == 4 else 127
        if not network.prefixlen <= low <= high <= network.max_prefixlen:
            raise PydanticCustomError(
                "invalid_prefix_bounds",
                "pool {pool} prefix-length bounds must lie within the pool",
                {"pool": self.name},
            )
        return self

    @property
    def network(self) -> ipaddress.IPv4Network | ipaddress.IPv6Network:
        return ipaddress.ip_network(self.prefix)

    @property
    def prefix_bounds(self) -> tuple[int, int]:
        network = self.network
        low = self.min_prefix_length if self.min_prefix_length is not None else network.prefixlen
        high = self.max_prefix_length
        if high is None:
            high = 30 if network.version == 4 else 127
        return low, high

    def serves(self, tenant: str) -> bool:
        return self.shared or tenant in self.tenants


class SiteNetwork(DomainModel):
    """Pools the IPAM allocators draw from at a site."""

    ip_pools: tuple[IpPool, ...] = ()
    vxlan_vnis: tuple[IdRange, ...] = ()
    vrf_limit: NonNegativeInt = 0
    dns_zone: DnsZone | None = None

    @field_validator("ip_pools")
    @classmethod
    def _pools(cls, pools: tuple[IpPool, ...]) -> tuple[IpPool, ...]:
        ordered = tuple(sorted(pools, key=lambda p: p.name))
        names = [p.name for p in ordered]
        if len(names) != len(set(names)):
            raise PydanticCustomError("duplicate_name", "duplicate IP pool name")
        for i, pool in enumerate(ordered):
            for other in ordered[i + 1 :]:
                if pool.network.version == other.network.version and pool.network.overlaps(
                    other.network
                ):
                    raise PydanticCustomError(
                        "overlapping_pools",
                        "IP pools {a} and {b} overlap",
                        {"a": pool.name, "b": other.name},
                    )
        return ordered

    @field_validator("vxlan_vnis")
    @classmethod
    def _vnis(cls, ranges: tuple[IdRange, ...]) -> tuple[IdRange, ...]:
        return _check_ranges(ranges, MAX_VNI, "VXLAN VNI")


def _unique_ids(items: tuple[DomainModel, ...], label: str) -> tuple[DomainModel, ...]:
    ordered = tuple(sorted(items, key=lambda item: item.id))  # type: ignore[attr-defined]
    ids = [item.id for item in ordered]  # type: ignore[attr-defined]
    if len(ids) != len(set(ids)):
        raise PydanticCustomError("duplicate_resource_id", "duplicate {label} id", {"label": label})
    return ordered


class Site(DomainModel):
    """One lab site and everything reservations and the compiler need to know about it."""

    name: Name
    description: Text = ""
    provider: ProviderKind
    esxi: EsxiSiteConfig | None = None
    mock: MockSiteConfig | None = None
    isolation_tier: Annotated[int, Field(ge=0, le=9)]
    adapter_families: tuple[AdapterFamily, ...] = Field(min_length=1)
    adapters: tuple[Name, ...] = ()
    """Named adapters available at the site (e.g. ``trex``, ``caldera``)."""
    duts: tuple[PhysicalDut, ...] = ()
    appliance_interfaces: tuple[ApplianceInterface, ...] = ()
    generator_ports: tuple[GeneratorPort, ...] = ()
    licenses: tuple[License, ...] = ()
    maintenance: tuple[MaintenanceWindow, ...] = ()
    network: SiteNetwork = SiteNetwork()

    @field_validator("description")
    @classmethod
    def _screen_description(cls, value: str) -> str:
        return _screen_text(value, "description")

    @field_validator("adapter_families")
    @classmethod
    def _families(cls, families: tuple[AdapterFamily, ...]) -> tuple[AdapterFamily, ...]:
        return tuple(sorted(set(families)))

    @field_validator("adapters")
    @classmethod
    def _adapters(cls, adapters: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(adapters)))

    @field_validator("duts")
    @classmethod
    def _duts(cls, items: tuple[PhysicalDut, ...]) -> tuple[PhysicalDut, ...]:
        return _unique_ids(items, "DUT")  # type: ignore[return-value]

    @field_validator("appliance_interfaces")
    @classmethod
    def _ifaces(cls, items: tuple[ApplianceInterface, ...]) -> tuple[ApplianceInterface, ...]:
        return _unique_ids(items, "appliance interface")  # type: ignore[return-value]

    @field_validator("generator_ports")
    @classmethod
    def _ports(cls, items: tuple[GeneratorPort, ...]) -> tuple[GeneratorPort, ...]:
        return _unique_ids(items, "generator port")  # type: ignore[return-value]

    @field_validator("licenses")
    @classmethod
    def _licenses(cls, items: tuple[License, ...]) -> tuple[License, ...]:
        return _unique_ids(items, "licence")  # type: ignore[return-value]

    @field_validator("maintenance")
    @classmethod
    def _maintenance(cls, items: tuple[MaintenanceWindow, ...]) -> tuple[MaintenanceWindow, ...]:
        return tuple(sorted(items, key=lambda m: (m.window.start, m.window.end)))

    @model_validator(mode="after")
    def _consistent(self) -> Site:
        expected = {ProviderKind.ESXI: "esxi", ProviderKind.MOCK: "mock"}[self.provider]
        for section in ("esxi", "mock"):
            present = getattr(self, section) is not None
            if present != (section == expected):
                raise PydanticCustomError(
                    "provider_config_mismatch",
                    "site {site} uses provider {provider}: exactly the '{provider}' section "
                    "is required",
                    {"site": self.name, "provider": self.provider.value},
                )
        if AdapterFamily.COMPUTE not in self.adapter_families:
            raise PydanticCustomError(
                "compute_family_required",
                "site {site} must support the compute adapter family",
                {"site": self.name},
            )
        duts = {d.id: d for d in self.duts}
        for iface in self.appliance_interfaces:
            dut = duts.get(iface.dut)
            if dut is None or iface.interface not in dut.interfaces:
                raise PydanticCustomError(
                    "unknown_dut_interface",
                    "appliance interface {iface} names an unknown DUT interface",
                    {"iface": iface.id},
                )
        seen: dict[str, str] = {}
        for kind, ids in (
            ("physical_dut", [d.id for d in self.duts]),
            ("appliance_interface", [i.id for i in self.appliance_interfaces]),
            ("generator_port", [g.id for g in self.generator_ports]),
            ("license", [lic.id for lic in self.licenses]),
        ):
            for resource_id in ids:
                if resource_id in seen:
                    raise PydanticCustomError(
                        "duplicate_resource_id",
                        "resource id {rid} is used for both {a} and {b}",
                        {"rid": resource_id, "a": seen[resource_id], "b": kind},
                    )
                seen[resource_id] = kind
        return self

    # ----------------------------------------------------------------- derived views

    def _mock_config(self) -> MockSiteConfig:
        if self.mock is None:  # unreachable: the model validator enforces it
            raise InvariantViolationError(
                f"site {self.name} has no provider configuration", code="site_corrupt"
            )
        return self.mock

    @property
    def capacity(self) -> Capacity:
        if self.esxi is not None:
            return self.esxi.capacity
        return self._mock_config().capacity

    @property
    def range_vlans(self) -> tuple[IdRange, ...]:
        if self.esxi is not None:
            return self.esxi.distributed_switch.range_vlans
        return self._mock_config().range_vlans

    @property
    def mirroring_sessions_allowed(self) -> bool:
        if self.esxi is not None:
            return self.esxi.distributed_switch.mirroring_sessions_allowed
        return self._mock_config().mirroring_sessions_allowed

    def resource_ids(self, kind: ResourceKind) -> tuple[str, ...]:
        """Sorted IDs of the lockable resources of ``kind``."""
        items: tuple[DomainModel, ...] = {
            ResourceKind.PHYSICAL_DUT: self.duts,
            ResourceKind.APPLIANCE_INTERFACE: self.appliance_interfaces,
            ResourceKind.GENERATOR_PORT: self.generator_ports,
            ResourceKind.LICENSE: self.licenses,
        }[kind]
        return tuple(item.id for item in items)  # type: ignore[attr-defined]

    def has_resource(self, kind: ResourceKind, resource_id: str) -> bool:
        return resource_id in self.resource_ids(kind)

    def license(self, license_id: str) -> License:
        for lic in self.licenses:
            if lic.id == license_id:
                return lic
        raise NotFoundError(f"no licence {license_id!r}", code="resource_not_found")

    def appliance_interface(self, iface_id: str) -> ApplianceInterface:
        for iface in self.appliance_interfaces:
            if iface.id == iface_id:
                return iface
        raise NotFoundError(f"no appliance interface {iface_id!r}", code="resource_not_found")

    def maintenance_overlapping(self, window: TimeWindow) -> tuple[MaintenanceWindow, ...]:
        return tuple(m for m in self.maintenance if m.window.overlaps(window))

    def in_maintenance_at(self, moment: datetime) -> bool:
        return any(m.window.contains(moment) for m in self.maintenance)


class Inventory(DomainModel):
    """All sites known to the platform."""

    schema_version: Literal[1] = 1
    sites: tuple[Site, ...] = Field(min_length=1)

    @field_validator("sites")
    @classmethod
    def _sites(cls, sites: tuple[Site, ...]) -> tuple[Site, ...]:
        ordered = tuple(sorted(sites, key=lambda s: s.name))
        names = [s.name for s in ordered]
        if len(names) != len(set(names)):
            raise PydanticCustomError("duplicate_site", "duplicate site name")
        return ordered

    @property
    def site_names(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.sites)

    def site(self, name: str) -> Site:
        """The named site, or ``NotFoundError`` (``site_not_found``)."""
        for site in self.sites:
            if site.name == name:
                return site
        raise NotFoundError(
            f"no site {name!r} in the inventory", code="site_not_found", details={"site": name}
        )

    def sites_for(self, provider: ProviderKind) -> tuple[Site, ...]:
        return tuple(s for s in self.sites if s.provider is provider)


SAMPLE_INVENTORIES: dict[str, str] = {
    "esxi": "esxi-single-site.yaml",
    "mock": "mock-site.yaml",
}


def load_inventory(path: str | Path) -> Inventory:
    """Parse an inventory YAML file (duplicate keys and unknown fields are rejected)."""
    return Inventory.from_yaml(Path(path).read_text(encoding="utf-8"))


def sample_inventory_text(name: str) -> str:
    """The YAML text of a sample inventory shipped with the package (``esxi`` or ``mock``)."""
    try:
        filename = SAMPLE_INVENTORIES[name]
    except KeyError:
        raise DomainValidationError(
            f"unknown sample inventory {name!r}",
            code="unknown_sample_inventory",
            details={"known": sorted(SAMPLE_INVENTORIES)},
        ) from None
    return (
        resources.files("cyberrange.inventory")
        .joinpath("samples", filename)
        .read_text(encoding="utf-8")
    )


def sample_inventory(name: str) -> Inventory:
    """Load a sample inventory shipped with the package (``esxi`` or ``mock``)."""
    return Inventory.from_yaml(sample_inventory_text(name))
