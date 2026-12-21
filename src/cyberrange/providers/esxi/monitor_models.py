"""Read-only vCenter monitoring protocol, frozen snapshot models, and screening (task T74).

Covers every object and field of amendment A4.4 for a monitored virtualization platform
(one vCenter managing clusters, ESXi hosts, datastores, and VMs, or its deterministic fake).
Per decision D21, a vCenter is always called a virtualization platform, never a "tenant".

Every snapshot model subclasses :class:`~cyberrange.domain.DomainModel` (frozen,
``extra="forbid"``, hashable) and normalises collection ordering so identical provider
inventories produce identical snapshots and hashes regardless of enumeration order.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import StrEnum
from typing import Protocol, runtime_checkable

from pydantic import Field, NonNegativeInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    ReservationId,
    UtcDatetime,
    find_forbidden_content,
    looks_like_secret_value,
)
from cyberrange.providers.esxi.client import AboutInfo, VSphereError

# -- stable error codes ---------------------------------------------------------------

MONITOR_NOT_VCENTER = "not_vcenter"
MONITOR_TLS_FAILED = "tls_verification_failed"
MONITOR_AUTH_FAILED = "auth_failed"
MONITOR_TIMEOUT = "timeout"
MONITOR_UNREACHABLE = "unreachable"
MONITOR_NOT_CONNECTED = "not_connected"
MONITOR_READ_FAILED = "monitor_read_failed"
MONITOR_PYVMOMI_UNAVAILABLE = "pyvmomi_unavailable"

# -- bounds & patterns ----------------------------------------------------------------

MAX_MONITOR_TEXT_LENGTH = 500
MAX_ENTITY_NAME_LENGTH = 256
MAX_FOLDER_PATH_LENGTH = 1024

_ENDPOINT_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(?::([0-9]{1,5}))?$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_SECRET_REF_RE = re.compile(r"secret://\S+", re.IGNORECASE)
_URL_CRED_RE = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9+.-]*://)?[A-Za-z0-9_.+-]+(?:@[A-Za-z0-9_.-]+)?:\S+@[A-Za-z0-9_.-]+"
)
_KV_CRED_RE = re.compile(
    r"\b(password|passwd|pwd|secret|token|apikey|api_key|passphrase|psk|credential|credentials)"
    r"\s*([:=])\s*\S+",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\b(bearer)\s+\S+", re.IGNORECASE)
_PEM_BLOCK_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]+-----.*?-----END [A-Z0-9 ]+-----",
    re.DOTALL,
)


class VSphereMonitorError(VSphereError):
    """A read-only vCenter monitoring failure with a stable machine-readable ``code``."""


def split_monitor_endpoint(endpoint: str) -> tuple[str, int]:
    """Validate ``host`` or ``host:port`` (no scheme, path, or user info) and split port."""
    if not isinstance(endpoint, str) or not endpoint:
        raise DomainValidationError("vCenter endpoint must be non-empty", code="invalid_endpoint")
    if looks_like_secret_value(endpoint) or "://" in endpoint or "@" in endpoint or "/" in endpoint:
        raise DomainValidationError(
            "vCenter endpoint must be host or host:port with no scheme, path, or credentials",
            code="invalid_endpoint",
        )
    match = _ENDPOINT_RE.fullmatch(endpoint)
    if match is None:
        raise DomainValidationError(
            "vCenter endpoint must be a valid host or host:port",
            code="invalid_endpoint",
        )
    port_text = match.group(2)
    if port_text is None:
        return endpoint, 443
    port = int(port_text)
    if port < 1 or port > 65535:
        raise DomainValidationError(
            "vCenter endpoint port must be between 1 and 65535",
            code="invalid_endpoint",
        )
    host = endpoint[: -(len(port_text) + 1)]
    return host, port


def validate_monitor_endpoint(endpoint: str) -> str:
    """Validate ``endpoint`` as ``host`` or ``host:port`` and return it unchanged."""
    split_monitor_endpoint(endpoint)
    return endpoint


def screen_monitor_text(text: str | None, *, max_length: int = MAX_MONITOR_TEXT_LENGTH) -> str:
    """Sanitise untrusted text read from vCenter (event messages, alarm names, product strings).

    Collapses control characters, redacts credential-shaped patterns and ``secret://``
    references, bounds length, and fails closed to ``"[redacted]"`` if the domain secret
    heuristics still flag the result.
    """
    if not text:
        return ""
    cleaned = _PEM_BLOCK_RE.sub("[redacted]", text)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned).strip()
    cleaned = _SECRET_REF_RE.sub("[redacted]", cleaned)
    cleaned = _URL_CRED_RE.sub("[redacted]", cleaned)
    cleaned = _KV_CRED_RE.sub(r"\1\2[redacted]", cleaned)
    cleaned = _BEARER_RE.sub(r"\1 [redacted]", cleaned)
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 3].rstrip() + "..."
    if looks_like_secret_value(cleaned) or find_forbidden_content({"message": cleaned}):
        return "[redacted]"
    return cleaned


def compute_percent(used: int | float, capacity: int | float) -> float:
    """Return ``used / capacity`` as a percentage clamped to ``[0.0, 100.0]`` (2 decimals)."""
    if capacity <= 0 or used <= 0:
        return 0.0
    raw = (float(used) * 100.0) / float(capacity)
    return round(min(100.0, max(0.0, raw)), 2)


def _check_safe_text(value: str, field_name: str, max_length: int) -> str:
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
        or find_forbidden_content({"text": value})
    ):
        raise PydanticCustomError(
            "secret_value_forbidden",
            "{field} must not contain secret- or credential-like text",
            {"field": field_name},
        )
    return value


def _check_percent(value: float, field_name: str) -> float:
    val = float(value)
    if val < 0.0 or val > 100.0:
        raise PydanticCustomError(
            "percent_out_of_range",
            "{field} must be between 0 and 100",
            {"field": field_name},
        )
    return round(val, 2)


# -- enums ----------------------------------------------------------------------------


class HostConnectionState(StrEnum):
    """Connection state of an ESXi host in vCenter."""

    CONNECTED = "connected"
    DISCONNECTED = "disconnected"
    NOT_RESPONDING = "not_responding"


class HostPowerState(StrEnum):
    """Power state of an ESXi host in vCenter."""

    POWERED_ON = "powered_on"
    POWERED_OFF = "powered_off"
    STAND_BY = "stand_by"
    UNKNOWN = "unknown"


class VmPowerState(StrEnum):
    """Power state of a virtual machine in vCenter."""

    POWERED_ON = "powered_on"
    POWERED_OFF = "powered_off"
    SUSPENDED = "suspended"


class VmToolsStatus(StrEnum):
    """Guest tools running/installation status of a virtual machine."""

    RUNNING = "running"
    NOT_RUNNING = "not_running"
    NOT_INSTALLED = "not_installed"
    UNKNOWN = "unknown"


class SwitchType(StrEnum):
    """Virtual switch kind on ESXi / vCenter (Standard vSwitch or Distributed Switch)."""

    STANDARD = "standard"
    DISTRIBUTED = "distributed"


class VlanMode(StrEnum):
    """Port group VLAN tagging mode."""

    NONE = "none"
    ACCESS = "access"
    TRUNK = "trunk"


class AlarmSeverity(StrEnum):
    """Severity of a triggered vCenter alarm."""

    ERROR = "error"
    WARNING = "warning"


class EventLevel(StrEnum):
    """Severity level of a vCenter event."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


# -- snapshot models (amendment A4.4) -------------------------------------------------


class MonitorPlatformMetadata(DomainModel):
    """Platform-level metadata captured on one poll of a vCenter virtualization platform."""

    endpoint: str
    api_type: str = "VirtualCenter"
    product_version: str
    product_name: str = ""
    instance_uuid: str = ""
    polled_at: UtcDatetime
    partial: bool = False
    simulated: bool = False

    @field_validator("endpoint")
    @classmethod
    def _valid_endpoint(cls, value: str) -> str:
        try:
            return validate_monitor_endpoint(value)
        except DomainValidationError as exc:
            raise PydanticCustomError("invalid_endpoint", exc.message) from None

    @field_validator("api_type", "product_version", "instance_uuid")
    @classmethod
    def _short_id_text(cls, value: str) -> str:
        if not value and cls is MonitorPlatformMetadata:
            return value
        return _check_safe_text(value, "platform_metadata", MAX_ENTITY_NAME_LENGTH)

    @field_validator("product_name")
    @classmethod
    def _safe_product_name(cls, value: str) -> str:
        return _check_safe_text(value, "product_name", MAX_MONITOR_TEXT_LENGTH)

    @model_validator(mode="after")
    def _non_empty_required(self) -> MonitorPlatformMetadata:
        if not self.api_type.strip():
            raise PydanticCustomError("empty_api_type", "api_type must be non-empty")
        if not self.product_version.strip():
            raise PydanticCustomError("empty_product_version", "product_version must be non-empty")
        return self


class MonitorCluster(DomainModel):
    """One vCenter compute cluster and its aggregated CPU and memory capacity/usage."""

    name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    datacenter: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    host_count: NonNegativeInt = 0
    physical_cores: NonNegativeInt = 0
    cpu_capacity_mhz: NonNegativeInt = 0
    cpu_used_mhz: NonNegativeInt = 0
    cpu_usage_percent: float = 0.0
    memory_capacity_mb: NonNegativeInt = 0
    memory_used_mb: NonNegativeInt = 0
    memory_usage_percent: float = 0.0

    @field_validator("name", "datacenter")
    @classmethod
    def _safe_names(cls, value: str) -> str:
        return _check_safe_text(value, "cluster", MAX_ENTITY_NAME_LENGTH)

    @field_validator("cpu_usage_percent", "memory_usage_percent")
    @classmethod
    def _valid_percent(cls, value: float) -> float:
        return _check_percent(value, "cluster_usage_percent")


class MonitorHostVmkNic(DomainModel):
    """One ESXi host VMkernel NIC (management, vMotion, storage, etc.)."""

    device: str = Field(min_length=1, max_length=32)
    mac_address: str = Field(default="", max_length=32)
    ip_address: str | None = Field(default=None, max_length=64)
    prefix_length: int | None = Field(default=None, ge=0, le=128)
    portgroup: str | None = Field(default=None, max_length=MAX_ENTITY_NAME_LENGTH)
    switch_name: str | None = Field(default=None, max_length=MAX_ENTITY_NAME_LENGTH)
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    services: tuple[str, ...] = ()

    @field_validator("device", "mac_address")
    @classmethod
    def _safe_str(cls, value: str) -> str:
        return _check_safe_text(value, "vmknic", 64)

    @field_validator("ip_address", "portgroup", "switch_name")
    @classmethod
    def _safe_opt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_text(value, "vmknic_field", MAX_ENTITY_NAME_LENGTH)

    @field_validator("services")
    @classmethod
    def _sorted_services(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for svc in value:
            _check_safe_text(svc, "vmknic_service", 64)
        return tuple(sorted(set(value)))


class MonitorVmNic(DomainModel):
    """One virtual NIC attached to a monitored VM, with discovered IPs, MAC, and port group."""

    label: str = Field(min_length=1, max_length=64)
    mac_address: str = Field(default="", max_length=32)
    ip_addresses: tuple[str, ...] = ()
    portgroup: str | None = Field(default=None, max_length=MAX_ENTITY_NAME_LENGTH)
    switch_name: str | None = Field(default=None, max_length=MAX_ENTITY_NAME_LENGTH)
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    connected: bool = True

    @field_validator("label", "mac_address")
    @classmethod
    def _safe_str(cls, value: str) -> str:
        return _check_safe_text(value, "vm_nic", 64)

    @field_validator("portgroup", "switch_name")
    @classmethod
    def _safe_opt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_text(value, "vm_nic_field", MAX_ENTITY_NAME_LENGTH)

    @field_validator("ip_addresses")
    @classmethod
    def _sorted_ips(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for ip in value:
            _check_safe_text(ip, "vm_ip", 64)
        return tuple(sorted(set(value)))


class MonitorSwitch(DomainModel):
    """One virtual switch (Standard vSwitch or vSphere Distributed Switch / dSwitch)."""

    name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    datacenter: str = ""
    switch_type: SwitchType = SwitchType.STANDARD
    version: str = ""
    mtu: NonNegativeInt = 1500
    uplinks: tuple[str, ...] = ()
    hosts: tuple[str, ...] = ()
    portgroup_count: NonNegativeInt = 0
    connected_vms: NonNegativeInt = 0
    vlan_ranges: tuple[str, ...] = ()

    @field_validator("name", "datacenter", "version")
    @classmethod
    def _safe_str(cls, value: str) -> str:
        return _check_safe_text(value, "switch", MAX_ENTITY_NAME_LENGTH)

    @field_validator("uplinks", "hosts", "vlan_ranges")
    @classmethod
    def _sorted_tuples(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            _check_safe_text(item, "switch_item", MAX_ENTITY_NAME_LENGTH)
        return tuple(sorted(set(value)))


class MonitorPortGroup(DomainModel):
    """One virtual port group (standard or distributed) with its VLAN and attached counts."""

    name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    datacenter: str = ""
    switch_name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    switch_type: SwitchType = SwitchType.STANDARD
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    vlan_range: str | None = Field(default=None, max_length=64)
    vlan_mode: VlanMode = VlanMode.NONE
    subnet_cidr: str | None = Field(default=None, max_length=64)
    port_count: NonNegativeInt = 0
    connected_vms: NonNegativeInt = 0
    hosts: tuple[str, ...] = ()
    reservation_id: ReservationId | None = None

    @field_validator("name", "datacenter", "switch_name")
    @classmethod
    def _safe_str(cls, value: str) -> str:
        return _check_safe_text(value, "portgroup", MAX_ENTITY_NAME_LENGTH)

    @field_validator("vlan_range", "subnet_cidr")
    @classmethod
    def _safe_opt(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_text(value, "portgroup_field", 64)

    @field_validator("hosts")
    @classmethod
    def _sorted_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            _check_safe_text(item, "portgroup_host", MAX_ENTITY_NAME_LENGTH)
        return tuple(sorted(set(value)))


class MonitorHost(DomainModel):
    """One ESXi host managed by vCenter (clustered or standalone)."""

    name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    datacenter: str = ""
    cluster: str | None = None
    connection_state: HostConnectionState = HostConnectionState.CONNECTED
    power_state: HostPowerState = HostPowerState.POWERED_ON
    maintenance_mode: bool = False
    esxi_version: str = ""
    cpu_model: str = ""
    cpu_sockets: NonNegativeInt = 0
    physical_cores: NonNegativeInt = 0
    logical_threads: NonNegativeInt = 0
    cpu_capacity_mhz: NonNegativeInt = 0
    cpu_used_mhz: NonNegativeInt = 0
    cpu_usage_percent: float = 0.0
    memory_total_mb: NonNegativeInt = 0
    memory_used_mb: NonNegativeInt = 0
    memory_usage_percent: float = 0.0
    uptime_seconds: NonNegativeInt | None = None
    running_vms: NonNegativeInt = 0
    total_vms: NonNegativeInt = 0
    vmknics: tuple[MonitorHostVmkNic, ...] = ()

    @field_validator("name", "datacenter", "esxi_version", "cpu_model")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        return _check_safe_text(value, "host", MAX_ENTITY_NAME_LENGTH)

    @field_validator("cluster")
    @classmethod
    def _safe_cluster(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_text(value, "cluster", MAX_ENTITY_NAME_LENGTH)

    @field_validator("cpu_usage_percent", "memory_usage_percent")
    @classmethod
    def _valid_percent(cls, value: float) -> float:
        return _check_percent(value, "host_usage_percent")

    @model_validator(mode="after")
    def _vm_counts_consistent(self) -> MonitorHost:
        if self.running_vms > self.total_vms:
            raise PydanticCustomError(
                "invalid_vm_counts",
                "running_vms cannot exceed total_vms on a host",
            )
        return self


class MonitorDatastore(DomainModel):
    """One vCenter datastore with capacity, free space, accessibility, and mounted clusters."""

    name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    datacenter: str = ""
    datastore_type: str = Field(min_length=1, max_length=64)
    capacity_bytes: NonNegativeInt = 0
    free_bytes: NonNegativeInt = 0
    used_bytes: NonNegativeInt = 0
    used_percent: float = 0.0
    accessible: bool = True
    clusters: tuple[str, ...] = ()

    @field_validator("name", "datacenter", "datastore_type")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        return _check_safe_text(value, "datastore", MAX_ENTITY_NAME_LENGTH)

    @field_validator("used_percent")
    @classmethod
    def _valid_percent(cls, value: float) -> float:
        return _check_percent(value, "used_percent")

    @field_validator("clusters")
    @classmethod
    def _sorted_clusters(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            _check_safe_text(name, "cluster", MAX_ENTITY_NAME_LENGTH)
        return tuple(sorted(set(value)))


class MonitorVm(DomainModel):
    """One non-template virtual machine in vCenter (provisioned or unmanaged)."""

    moid: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    power_state: VmPowerState
    folder_path: str = Field(min_length=1, max_length=MAX_FOLDER_PATH_LENGTH)
    datacenter: str = ""
    cluster: str | None = None
    host: str | None = None
    resource_pool: str | None = None
    vcpu: NonNegativeInt = 0
    memory_mb: NonNegativeInt = 0
    storage_provisioned_bytes: NonNegativeInt = 0
    storage_used_bytes: NonNegativeInt = 0
    powered_on_since: UtcDatetime | None = None
    running_seconds: NonNegativeInt | None = None
    guest_os_family: str | None = None
    tools_status: VmToolsStatus = VmToolsStatus.UNKNOWN
    reservation_id: ReservationId | None = None
    nics: tuple[MonitorVmNic, ...] = ()

    @field_validator("moid", "name", "datacenter")
    @classmethod
    def _safe_text(cls, value: str) -> str:
        return _check_safe_text(value, "vm", MAX_ENTITY_NAME_LENGTH)

    @field_validator("folder_path")
    @classmethod
    def _safe_folder_path(cls, value: str) -> str:
        if not value.startswith("/"):
            raise PydanticCustomError("invalid_folder_path", "folder_path must start with '/'")
        return _check_safe_text(value, "folder_path", MAX_FOLDER_PATH_LENGTH)

    @field_validator("cluster", "host", "resource_pool", "guest_os_family")
    @classmethod
    def _safe_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_text(value, "vm_attribute", MAX_ENTITY_NAME_LENGTH)


class MonitorAlarm(DomainModel):
    """One active triggered alarm on a vCenter entity."""

    alarm_key: str = ""
    entity_kind: str = Field(min_length=1, max_length=64)
    entity_name: str = Field(min_length=1, max_length=MAX_ENTITY_NAME_LENGTH)
    name: str = Field(min_length=1, max_length=MAX_MONITOR_TEXT_LENGTH)
    severity: AlarmSeverity
    triggered_at: UtcDatetime

    @field_validator("alarm_key", "entity_kind", "entity_name")
    @classmethod
    def _safe_entity_fields(cls, value: str) -> str:
        return _check_safe_text(value, "alarm_entity", MAX_ENTITY_NAME_LENGTH)

    @field_validator("name")
    @classmethod
    def _safe_alarm_name(cls, value: str) -> str:
        return _check_safe_text(value, "alarm_name", MAX_MONITOR_TEXT_LENGTH)


class MonitorEvent(DomainModel):
    """One bounded, text-screened vCenter event."""

    event_id: str = ""
    occurred_at: UtcDatetime
    level: EventLevel
    entity_kind: str = ""
    entity_name: str = ""
    message: str = Field(max_length=MAX_MONITOR_TEXT_LENGTH)

    @field_validator("event_id", "entity_kind", "entity_name")
    @classmethod
    def _safe_entity_fields(cls, value: str) -> str:
        return _check_safe_text(value, "event_entity", MAX_ENTITY_NAME_LENGTH)

    @field_validator("message")
    @classmethod
    def _safe_message(cls, value: str) -> str:
        return _check_safe_text(value, "event_message", MAX_MONITOR_TEXT_LENGTH)


class VSphereMonitorSnapshot(DomainModel):
    """Point-in-time read-only snapshot of a vCenter virtualization platform (amendment A4.4).

    Collections are stored in canonical deterministic order. ``partial=True`` marks a
    snapshot cut short by the poll timeout so incomplete data is never mistaken for complete.
    """

    platform: MonitorPlatformMetadata
    datacenters: tuple[str, ...] = ()
    resource_pool_count: NonNegativeInt = 0
    clusters: tuple[MonitorCluster, ...] = ()
    hosts: tuple[MonitorHost, ...] = ()
    datastores: tuple[MonitorDatastore, ...] = ()
    vms: tuple[MonitorVm, ...] = ()
    switches: tuple[MonitorSwitch, ...] = ()
    portgroups: tuple[MonitorPortGroup, ...] = ()
    alarms: tuple[MonitorAlarm, ...] = ()
    events: tuple[MonitorEvent, ...] = ()

    @field_validator("datacenters")
    @classmethod
    def _safe_datacenters(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for dc in value:
            _check_safe_text(dc, "datacenter", MAX_ENTITY_NAME_LENGTH)
        return tuple(sorted(set(value)))

    @model_validator(mode="after")
    def _canonical_order(self) -> VSphereMonitorSnapshot:
        discovered_dcs = set(self.datacenters)
        discovered_dcs.update(c.datacenter for c in self.clusters if c.datacenter)
        discovered_dcs.update(h.datacenter for h in self.hosts if h.datacenter)
        discovered_dcs.update(d.datacenter for d in self.datastores if d.datacenter)
        discovered_dcs.update(v.datacenter for v in self.vms if v.datacenter)
        discovered_dcs.update(s.datacenter for s in self.switches if s.datacenter)
        discovered_dcs.update(pg.datacenter for pg in self.portgroups if pg.datacenter)

        sorted_dcs = tuple(sorted(discovered_dcs))
        sorted_clusters = tuple(sorted(self.clusters, key=lambda c: (c.datacenter, c.name)))
        sorted_hosts = tuple(
            sorted(self.hosts, key=lambda h: (h.datacenter, h.cluster or "", h.name))
        )
        sorted_datastores = tuple(sorted(self.datastores, key=lambda d: (d.datacenter, d.name)))
        sorted_vms = tuple(
            sorted(self.vms, key=lambda v: (v.datacenter, v.folder_path, v.name, v.moid))
        )
        sorted_switches = tuple(
            sorted(self.switches, key=lambda s: (s.datacenter, s.switch_type.value, s.name))
        )
        sorted_portgroups = tuple(
            sorted(self.portgroups, key=lambda pg: (pg.datacenter, pg.switch_name, pg.name))
        )
        sorted_alarms = tuple(
            sorted(
                self.alarms,
                key=lambda a: (
                    -a.triggered_at.timestamp(),
                    a.severity.value,
                    a.entity_kind,
                    a.entity_name,
                    a.name,
                    a.alarm_key,
                ),
            )
        )
        sorted_events = tuple(
            sorted(
                self.events,
                key=lambda e: (
                    -e.occurred_at.timestamp(),
                    e.level.value,
                    e.entity_kind,
                    e.entity_name,
                    e.event_id,
                    e.message,
                ),
            )
        )
        object.__setattr__(self, "datacenters", sorted_dcs)
        object.__setattr__(self, "clusters", sorted_clusters)
        object.__setattr__(self, "hosts", sorted_hosts)
        object.__setattr__(self, "datastores", sorted_datastores)
        object.__setattr__(self, "vms", sorted_vms)
        object.__setattr__(self, "switches", sorted_switches)
        object.__setattr__(self, "portgroups", sorted_portgroups)
        object.__setattr__(self, "alarms", sorted_alarms)
        object.__setattr__(self, "events", sorted_events)
        return self

    @property
    def partial(self) -> bool:
        return self.platform.partial

    @property
    def polled_at(self) -> datetime:
        return self.platform.polled_at

    @property
    def simulated(self) -> bool:
        return self.platform.simulated

    @property
    def endpoint(self) -> str:
        return self.platform.endpoint

    @property
    def product_version(self) -> str:
        return self.platform.product_version


@runtime_checkable
class VSphereMonitorReader(Protocol):
    """Read-only vCenter monitoring reader (amendment A4.4, task T74).

    Exposes only ``connect()`` and ``snapshot()``; implementations never mutate vCenter.
    """

    def connect(self) -> AboutInfo:
        """Connect (or validate a shared session) and verify ``apiType == 'VirtualCenter'``."""
        ...

    def snapshot(self, *, timeout_seconds: float | None = None) -> VSphereMonitorSnapshot:
        """Collect a point-in-time read-only snapshot within ``timeout_seconds``."""
        ...
