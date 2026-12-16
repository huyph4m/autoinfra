"""Domain and read models for Virtualization Core IPAM & User-Tagged IP Ranges.

Covers SolarWinds-inspired core IPAM capabilities for virtual environments (no DHCP/DNS):
* Supernets, subnets, VLAN/switch/portgroup bindings, utilization thresholds, and tagging;
* Per-user assigned tagged IP ranges enforced strictly during topology provisioning;
* IP Address Tracker records across VMs, ESXi host VMkernel NICs, and range reservations;
* Automatic IP address conflict detection and resolution tracking;
* Read-only discovery scan runs against monitored virtualization platforms.

All models are frozen :class:`~cyberrange.domain.DomainModel` instances screened against
secret- or credential-shaped text (safety invariants 8 & 13).
"""

from __future__ import annotations

import ipaddress
import re
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    IdPrefix,
    Plane,
    UtcDatetime,
    find_forbidden_content,
    looks_like_secret_value,
    prefixed_id,
)

IpamSubnetId = prefixed_id(IdPrefix.IPAM_SUBNET)
IpamAddressId = prefixed_id(IdPrefix.IPAM_ADDRESS)
IpamConflictId = prefixed_id(IdPrefix.IPAM_CONFLICT)
IpamScanId = prefixed_id(IdPrefix.IPAM_SCAN)

_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._:/-]{0,63}$")
_USER_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@:-]{0,127}$")
MAX_TAGS = 32


def _screen_text(value: str, *, field_name: str = "text", max_length: int = 200) -> str:
    if len(value) > max_length:
        raise PydanticCustomError(
            "value_too_long",
            "{field} exceeds maximum length of {limit}",
            {"field": field_name, "limit": max_length},
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise PydanticCustomError(
            "control_characters_forbidden",
            "{field} must not contain control characters",
            {"field": field_name},
        )
    if (
        "secret://" in value.lower()
        or looks_like_secret_value(value)
        or find_forbidden_content({field_name: value})
    ):
        raise PydanticCustomError(
            "secret_value_forbidden",
            "{field} must not contain secret- or credential-like text",
            {"field": field_name},
        )
    return value


def normalize_tags(tags: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Validate, lowercase, deduplicate, and deterministically sort IPAM tags."""
    cleaned: set[str] = set()
    for raw in tags:
        tag = raw.strip().lower()
        if not tag:
            continue
        _screen_text(tag, field_name="tag", max_length=64)
        if not _TAG_RE.fullmatch(tag):
            raise PydanticCustomError(
                "invalid_tag",
                "tag {tag!r} must match lowercase alphanumeric, '.', '_', ':', '/', or '-'",
                {"tag": tag},
            )
        cleaned.add(tag)
    if len(cleaned) > MAX_TAGS:
        raise PydanticCustomError(
            "too_many_tags",
            "at most {limit} tags are allowed",
            {"limit": MAX_TAGS},
        )
    return tuple(sorted(cleaned))


def normalize_cidr(raw: str) -> str:
    """Parse and canonicalise an IPv4 or IPv6 CIDR network (strict host bits = 0)."""
    text = raw.strip()
    try:
        net = ipaddress.ip_network(text, strict=True)
    except ValueError as exc:
        raise PydanticCustomError(
            "invalid_cidr",
            "invalid CIDR {cidr!r}: {reason}",
            {"cidr": raw, "reason": str(exc)},
        ) from None
    return str(net)


def normalize_ip(raw: str) -> str:
    """Parse and canonicalise an IPv4 or IPv6 address."""
    text = raw.strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError as exc:
        raise PydanticCustomError(
            "invalid_ip",
            "invalid IP address {ip!r}: {reason}",
            {"ip": raw, "reason": str(exc)},
        ) from None
    return str(addr)


class IpAddressStatus(StrEnum):
    """Lifecycle status of a tracked IP address (SolarWinds IPAM model)."""

    USED = "used"
    AVAILABLE = "available"
    RESERVED = "reserved"
    TRANSIENT = "transient"
    CONFLICT = "conflict"


class ConflictKind(StrEnum):
    """Category of IPAM conflict detected during scanning or planning."""

    DUPLICATE_IP = "duplicate_ip"
    UNMANAGED_ON_RESERVED = "unmanaged_on_reserved"
    OVERLAPPING_SUBNET = "overlapping_subnet"
    USER_RANGE_VIOLATION = "user_range_violation"


class ConflictStatus(StrEnum):
    """Resolution state of an IPAM conflict."""

    OPEN = "open"
    RESOLVED = "resolved"
    IGNORED = "ignored"


class ConflictResolutionAction(StrEnum):
    """Operator resolution action for an open conflict."""

    KEEP_PRIMARY = "keep_primary"
    RELEASE_STALE = "release_stale"
    ACKNOWLEDGE = "acknowledge"
    IGNORE = "ignore"


class IpamSubnet(DomainModel):
    """One managed supernet, subnet, or user-assigned tagged IP range."""

    id: IpamSubnetId  # type: ignore[valid-type]
    name: Annotated[str, Field(min_length=1, max_length=120)]
    cidr: str = Field(min_length=3, max_length=64)
    tenant: str | None = Field(default=None, max_length=64)
    parent_id: IpamSubnetId | None = None  # type: ignore[valid-type]
    is_supernet: bool = False
    site: str | None = Field(default=None, max_length=64)
    platform_id: str | None = Field(default=None, max_length=64)
    plane: Plane | None = None
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    switch_name: str | None = Field(default=None, max_length=128)
    portgroup_name: str | None = Field(default=None, max_length=128)
    gateway: str | None = Field(default=None, max_length=64)
    assigned_user: str | None = Field(default=None, max_length=128)
    """When set, this tagged IP range is dedicated to ``assigned_user`` for provisioning."""
    tags: tuple[str, ...] = ()
    description: str = Field(default="", max_length=400)
    auto_discovered: bool = False
    warn_threshold_percent: int = Field(default=80, ge=1, le=99)
    critical_threshold_percent: int = Field(default=95, ge=2, le=100)
    created_at: UtcDatetime
    updated_at: UtcDatetime
    created_by: str = Field(default="system.ipam", max_length=128)

    @field_validator("cidr")
    @classmethod
    def _valid_cidr(cls, value: str) -> str:
        return normalize_cidr(value)

    @field_validator("gateway")
    @classmethod
    def _valid_gateway(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_ip(value)

    @field_validator("name", "description", "created_by")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        return _screen_text(value, max_length=400)

    @field_validator("tenant", "site", "platform_id", "switch_name", "portgroup_name")
    @classmethod
    def _safe_optional_text(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return _screen_text(value.strip(), max_length=128)

    @field_validator("assigned_user")
    @classmethod
    def _valid_user(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        _screen_text(cleaned, field_name="assigned_user", max_length=128)
        if not _USER_REF_RE.fullmatch(cleaned):
            raise PydanticCustomError(
                "invalid_assigned_user",
                "assigned_user must be a valid user identifier or login",
            )
        return cleaned

    @field_validator("tags")
    @classmethod
    def _valid_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return normalize_tags(value)

    @model_validator(mode="after")
    def _check_thresholds_and_gateway(self) -> IpamSubnet:
        if self.critical_threshold_percent <= self.warn_threshold_percent:
            raise PydanticCustomError(
                "invalid_thresholds",
                "critical_threshold_percent must exceed warn_threshold_percent",
            )
        if self.gateway is not None:
            net = ipaddress.ip_network(self.cidr, strict=True)
            gw = ipaddress.ip_address(self.gateway)
            if gw not in net:
                raise PydanticCustomError(
                    "gateway_outside_subnet",
                    "gateway {gw} is outside subnet {cidr}",
                    {"gw": self.gateway, "cidr": self.cidr},
                )
        if self.assigned_user is not None:
            user_tag = f"user:{self.assigned_user.lower()}"
            if user_tag not in self.tags:
                object.__setattr__(self, "tags", normalize_tags((*self.tags, user_tag)))
        return self


class IpamAddress(DomainModel):
    """One tracked IP address record across virtualization assets and reservations."""

    id: IpamAddressId  # type: ignore[valid-type]
    ip: str = Field(min_length=2, max_length=64)
    subnet_id: IpamSubnetId | None = None  # type: ignore[valid-type]
    tenant: str | None = Field(default=None, max_length=64)
    status: IpAddressStatus = IpAddressStatus.USED
    mac_address: str | None = Field(default=None, max_length=32)
    hostname: str | None = Field(default=None, max_length=200)
    asset_kind: str | None = Field(default=None, max_length=32)
    asset_id: str | None = Field(default=None, max_length=128)
    asset_name: str | None = Field(default=None, max_length=200)
    platform_id: str | None = Field(default=None, max_length=64)
    switch_name: str | None = Field(default=None, max_length=128)
    portgroup_name: str | None = Field(default=None, max_length=128)
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    reservation_id: str | None = Field(default=None, max_length=64)
    instance_id: str | None = Field(default=None, max_length=64)
    component_id: str | None = Field(default=None, max_length=128)
    assigned_user: str | None = Field(default=None, max_length=128)
    tags: tuple[str, ...] = ()
    description: str = Field(default="", max_length=400)
    first_seen_at: UtcDatetime
    last_seen_at: UtcDatetime
    updated_at: UtcDatetime

    @field_validator("ip")
    @classmethod
    def _valid_ip(cls, value: str) -> str:
        return normalize_ip(value)

    @field_validator("description")
    @classmethod
    def _safe_desc(cls, value: str) -> str:
        return _screen_text(value, field_name="description", max_length=400)

    @field_validator(
        "tenant",
        "mac_address",
        "hostname",
        "asset_kind",
        "asset_id",
        "asset_name",
        "platform_id",
        "switch_name",
        "portgroup_name",
        "reservation_id",
        "instance_id",
        "component_id",
        "assigned_user",
    )
    @classmethod
    def _safe_opt(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return _screen_text(value.strip(), max_length=200)

    @field_validator("tags")
    @classmethod
    def _valid_tags(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return normalize_tags(value)


class ConflictClaimant(DomainModel):
    """One asset or reservation claiming a conflicting IP address or CIDR."""

    asset_kind: str = Field(min_length=1, max_length=32)
    asset_id: str = Field(min_length=1, max_length=128)
    asset_name: str = Field(min_length=1, max_length=200)
    mac_address: str | None = Field(default=None, max_length=32)
    platform_id: str | None = Field(default=None, max_length=64)
    portgroup_name: str | None = Field(default=None, max_length=128)
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    reservation_id: str | None = Field(default=None, max_length=64)
    assigned_user: str | None = Field(default=None, max_length=128)


class IpamConflict(DomainModel):
    """One detected IP address or subnet conflict with resolution history."""

    id: IpamConflictId  # type: ignore[valid-type]
    ip: str = Field(min_length=2, max_length=64)
    subnet_id: IpamSubnetId | None = None  # type: ignore[valid-type]
    platform_id: str | None = Field(default=None, max_length=64)
    tenant: str | None = Field(default=None, max_length=64)
    kind: ConflictKind
    severity: str = Field(default="critical", pattern=r"^(warning|critical)$")
    status: ConflictStatus = ConflictStatus.OPEN
    claimants: tuple[ConflictClaimant, ...] = ()
    detail: str = Field(min_length=1, max_length=500)
    resolution_action: ConflictResolutionAction | None = None
    resolution_note: str | None = Field(default=None, max_length=400)
    resolved_by: str | None = Field(default=None, max_length=128)
    resolved_at: UtcDatetime | None = None
    detected_at: UtcDatetime

    @field_validator("detail")
    @classmethod
    def _safe_detail(cls, value: str) -> str:
        return _screen_text(value, field_name="detail", max_length=500)

    @field_validator("resolution_note", "resolved_by")
    @classmethod
    def _safe_opt(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return _screen_text(value.strip(), max_length=400)


class IpamScanRun(DomainModel):
    """Summary of one read-only IPAM discovery & conflict scan run."""

    id: IpamScanId  # type: ignore[valid-type]
    platform_id: str | None = Field(default=None, max_length=64)
    actor: str = Field(min_length=1, max_length=128)
    started_at: UtcDatetime
    completed_at: UtcDatetime
    platforms_scanned: NonNegativeInt = 0
    subnets_discovered: NonNegativeInt = 0
    ips_scanned: NonNegativeInt = 0
    ips_used: NonNegativeInt = 0
    ips_reserved: NonNegativeInt = 0
    ips_transient: NonNegativeInt = 0
    conflicts_detected: NonNegativeInt = 0


# ------------------------------------------------------------------------- read models


class SubnetUtilization(DomainModel):
    """Calculated capacity and utilization counters for one subnet."""

    usable_total: NonNegativeInt
    used: NonNegativeInt
    reserved: NonNegativeInt
    transient: NonNegativeInt
    conflict: NonNegativeInt
    available: NonNegativeInt
    utilization_percent: float
    threshold_status: str = Field(pattern=r"^(normal|warning|critical)$")


class SubnetWithUtilization(DomainModel):
    """An :class:`IpamSubnet` paired with live utilization figures."""

    subnet: IpamSubnet
    utilization: SubnetUtilization
    child_count: NonNegativeInt = 0


class SubnetCalculation(DomainModel):
    """Pure CIDR subnet calculation result."""

    cidr: str
    version: int
    network_address: str
    broadcast_address: str
    netmask: str
    hostmask: str
    prefix_length: int
    total_addresses: int
    usable_hosts: int
    first_usable: str
    last_usable: str
    is_private: bool


class PlannedSplitBlock(DomainModel):
    """One child CIDR produced by planning a subnet split."""

    cidr: str
    usable_hosts: int
    first_usable: str
    last_usable: str
    overlapping_subnet_ids: tuple[str, ...] = ()
    available: bool = True


class VirtualSwitchRow(DomainModel):
    """Monitored vSwitch or Distributed Switch (dSwitch) across virtualization platforms."""

    platform_id: str
    platform_name: str
    simulated: bool
    datacenter: str
    name: str
    switch_type: str
    version: str
    mtu: NonNegativeInt
    uplinks: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()
    portgroup_count: NonNegativeInt = 0
    connected_vms: NonNegativeInt = 0
    vlan_ranges: tuple[str, ...] = ()


class VirtualPortGroupRow(DomainModel):
    """Monitored Standard or Distributed Port Group with VLAN and IPAM subnet link."""

    platform_id: str
    platform_name: str
    simulated: bool
    datacenter: str
    name: str
    switch_name: str
    switch_type: str
    vlan_id: int | None = None
    vlan_range: str | None = None
    vlan_mode: str = "none"
    subnet_cidr: str | None = None
    subnet_id: str | None = None
    port_count: NonNegativeInt = 0
    connected_vms: NonNegativeInt = 0
    hosts: tuple[str, ...] = ()
    reservation_id: str | None = None
    tags: tuple[str, ...] = ()


class VlanSummaryRow(DomainModel):
    """Aggregated VLAN inventory across all monitored switches, port groups, and IPAM subnets."""

    vlan_id: int
    platform_ids: tuple[str, ...] = ()
    switches: tuple[str, ...] = ()
    portgroups: tuple[str, ...] = ()
    subnets: tuple[str, ...] = ()
    connected_vms: NonNegativeInt = 0
    tracked_ips: NonNegativeInt = 0
    tags: tuple[str, ...] = ()


class VirtualNetworksReport(DomainModel):
    """Combined view of switches, distributed switches, port groups, and VLANs."""

    standard_switch_count: NonNegativeInt = 0
    distributed_switch_count: NonNegativeInt = 0
    portgroup_count: NonNegativeInt = 0
    vlan_count: NonNegativeInt = 0
    switches: tuple[VirtualSwitchRow, ...] = ()
    portgroups: tuple[VirtualPortGroupRow, ...] = ()
    vlans: tuple[VlanSummaryRow, ...] = ()


class IpamSummary(DomainModel):
    """High-level SolarWinds-style IPAM overview KPIs."""

    total_subnets: NonNegativeInt = 0
    supernet_count: NonNegativeInt = 0
    user_range_count: NonNegativeInt = 0
    tracked_ips: NonNegativeInt = 0
    used_ips: NonNegativeInt = 0
    reserved_ips: NonNegativeInt = 0
    transient_ips: NonNegativeInt = 0
    conflict_ips: NonNegativeInt = 0
    open_conflicts: NonNegativeInt = 0
    switches: NonNegativeInt = 0
    dswitches: NonNegativeInt = 0
    portgroups: NonNegativeInt = 0
    vlans: NonNegativeInt = 0
    last_scan: IpamScanRun | None = None
    top_utilized: tuple[SubnetWithUtilization, ...] = ()
