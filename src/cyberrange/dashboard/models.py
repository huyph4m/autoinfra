"""Frozen dashboard read models and stream event models (task T59; plan §12, §13).

Every model subclasses :class:`~cyberrange.domain.DomainModel` (``frozen=True``,
``extra="forbid"``, deeply immutable sequences and maps). No secret, private key, endpoint or
free-form exception string is carried by any model here.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import Field, NonNegativeInt, PositiveInt, field_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    AuditEventId,
    AuditOutcome,
    DomainModel,
    FrozenMap,
    HealthStatus,
    InstanceId,
    Name,
    QuotaRequest,
    ScenarioId,
    Text,
    UserId,
    UtcDatetime,
    VirtualizationPlatformId,
    find_forbidden_content,
    looks_like_secret_value,
)

LAUNCHING_STATES: frozenset[str] = frozenset(
    {
        "launching",
        "draft",
        "validating",
        "waiting_for_approval",
        "scheduled",
        "provisioning",
        "configuring",
        "readiness_verification",
    }
)
"""Instance states counted under ``launching`` while provisioning has not yet reached ``active``."""

RUNNING_STATES: frozenset[str] = frozenset({"active"})
"""Instance states counted as running on the live operations dashboard."""

FAILED_STATES: frozenset[str] = frozenset({"failed", "invalid", "stopped"})
"""Instance exception states counted under ``failed``."""


class DashboardConfig(DomainModel):
    """Tunable windows, list bounds, cache lifetime and stream retention (all injected)."""

    active_users_window_seconds: PositiveInt = 900
    recently_changed_hours: PositiveInt = 24
    expiring_within_hours: PositiveInt = 24
    recent_scenarios_limit: PositiveInt = 10
    recent_activity_limit: PositiveInt = 25
    vpn_items_limit: PositiveInt = 100
    active_users_limit: PositiveInt = 100
    orphans_limit: PositiveInt = 100
    provisioned_vms_limit: PositiveInt = 25
    cache_ttl_seconds: float = Field(default=5.0, ge=0.0, le=300.0)
    max_cache_entries: PositiveInt = 256
    max_stream_events: PositiveInt = 1000


class DashboardScope(DomainModel):
    """What slice of the platform a summary describes."""

    mode: Literal["platform", "tenant"]
    tenant: Name | None = None
    available_tenants: tuple[Name, ...] = ()


class RecentScenarioItem(DomainModel):
    id: ScenarioId
    tenant: Name
    title: str
    status: str
    owner: Name
    updated_at: UtcDatetime


class ScenarioFigures(DomainModel):
    total: NonNegativeInt
    by_status: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)
    recently_changed_count: NonNegativeInt = 0
    recently_changed: tuple[RecentScenarioItem, ...] = ()


class InstanceFigures(DomainModel):
    total: NonNegativeInt
    """Live (non-archived) instances visible to the caller."""
    archived: NonNegativeInt = 0
    running: NonNegativeInt = 0
    launching: NonNegativeInt = 0
    suspended: NonNegativeInt = 0
    failed: NonNegativeInt = 0
    expiring_within_24h: NonNegativeInt = 0
    by_state: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)
    by_owner: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)


class DashboardVpnSession(DomainModel):
    id: str
    tenant: Name
    user: str
    instance_id: str
    reservation_id: str
    connected: bool
    connected_since: UtcDatetime | None = None
    last_seen: UtcDatetime | None = None
    expires_at: UtcDatetime


class VpnFigures(DomainModel):
    total: NonNegativeInt
    connected: NonNegativeInt
    gateway_readable: bool = True
    items: tuple[DashboardVpnSession, ...] = ()


class ActiveUserItem(DomainModel):
    id: UserId
    login: str
    display_name: str
    tenants: tuple[Name, ...]
    last_activity_at: UtcDatetime
    last_sign_in_at: UtcDatetime | None = None


class ActiveUsersFigures(DomainModel):
    total: NonNegativeInt
    window_seconds: PositiveInt
    items: tuple[ActiveUserItem, ...] = ()


class DashboardIntegrationItem(DomainModel):
    id: str
    kind: str
    name: str
    connection_type: str | None = None
    tenant: Name | None = None
    scope: str | None = None
    status: HealthStatus
    availability: str
    reason: str
    latency_ms: NonNegativeInt = 0
    last_checked_at: UtcDatetime | None = None
    maintenance: bool = False


class IntegrationHealthRollup(DomainModel):
    total: NonNegativeInt
    healthy: NonNegativeInt = 0
    degraded: NonNegativeInt = 0
    down: NonNegativeInt = 0
    unknown: NonNegativeInt = 0
    in_maintenance: NonNegativeInt = 0
    by_status: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)
    items: tuple[DashboardIntegrationItem, ...] = ()


class QuotaDimensions(DomainModel):
    vcpu: NonNegativeInt = 0
    memory_mb: NonNegativeInt = 0
    storage_gb: NonNegativeInt = 0
    physical_duts: NonNegativeInt = 0
    generator_ports: NonNegativeInt = 0
    licenses: NonNegativeInt = 0
    access_grants: NonNegativeInt = 0

    @classmethod
    def from_quota(cls, quota: QuotaRequest) -> QuotaDimensions:
        return cls(
            vcpu=quota.vcpu,
            memory_mb=quota.memory_mb,
            storage_gb=quota.storage_gb,
            physical_duts=quota.physical_duts,
            generator_ports=quota.generator_ports,
            licenses=quota.licenses,
            access_grants=quota.access_grants,
        )

    def minus_clamped(self, used: QuotaDimensions) -> QuotaDimensions:
        return QuotaDimensions(
            vcpu=max(0, self.vcpu - used.vcpu),
            memory_mb=max(0, self.memory_mb - used.memory_mb),
            storage_gb=max(0, self.storage_gb - used.storage_gb),
            physical_duts=max(0, self.physical_duts - used.physical_duts),
            generator_ports=max(0, self.generator_ports - used.generator_ports),
            licenses=max(0, self.licenses - used.licenses),
            access_grants=max(0, self.access_grants - used.access_grants),
        )


class TenantCapacityQuota(DomainModel):
    tenant: Name
    held_reservations: NonNegativeInt
    limit: QuotaDimensions | None = None
    used: QuotaDimensions = Field(default_factory=QuotaDimensions)
    active_now: QuotaDimensions = Field(default_factory=QuotaDimensions)
    remaining: QuotaDimensions | None = None


class SiteCapacitySummary(DomainModel):
    site: Name
    provider: str
    capacity_vcpu: NonNegativeInt
    capacity_memory_mb: NonNegativeInt
    capacity_storage_gb: NonNegativeInt
    used_vcpu: NonNegativeInt
    used_memory_mb: NonNegativeInt
    used_storage_gb: NonNegativeInt
    free_vcpu: NonNegativeInt
    free_memory_mb: NonNegativeInt
    free_storage_gb: NonNegativeInt


class CapacityQuotaRollup(DomainModel):
    tenants: tuple[TenantCapacityQuota, ...] = ()
    sites: tuple[SiteCapacitySummary, ...] = ()


class ActivityItem(DomainModel):
    sequence: PositiveInt
    id: AuditEventId
    timestamp: UtcDatetime
    actor: str
    action: str
    subject_type: str
    subject_id: str
    tenant: Name | None = None
    outcome: AuditOutcome
    correlation_id: str


class RecentActivityFigures(DomainModel):
    may_view: bool
    total: NonNegativeInt
    items: tuple[ActivityItem, ...] = ()


class OrphanedResourceItem(DomainModel):
    site: Name
    resource_id: Text
    kind: Name
    name: Text
    reservation_id: Text | None = None
    range_id: Text | None = None
    tenant: Name | None = None
    reconciled_at: UtcDatetime


class OrphanedResourcesFigures(DomainModel):
    total: NonNegativeInt
    last_reconciled_at: UtcDatetime | None = None
    items: tuple[OrphanedResourceItem, ...] = ()


class ReconciliationSnapshot(DomainModel):
    """Latest reconciliation outcome recorded for one site or range."""

    scope_key: Text
    site: Name
    range_id: Text | None = None
    reservation_id: Text | None = None
    tenant: Name | None = None
    reconciled_at: UtcDatetime
    orphans: tuple[OrphanedResourceItem, ...] = ()


def _screen_dashboard_text(value: str, *, max_length: int = 1024) -> str:
    if len(value) > max_length:
        raise PydanticCustomError(
            "value_too_long",
            "field exceeds maximum length of {limit}",
            {"limit": max_length},
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        raise PydanticCustomError(
            "control_characters_forbidden",
            "field must not contain control characters",
        )
    if (
        "secret://" in value.lower()
        or looks_like_secret_value(value)
        or find_forbidden_content({"text": value})
    ):
        raise PydanticCustomError(
            "secret_value_forbidden",
            "field must not contain secret- or credential-like text",
        )
    return value


class VirtualizationWidgetStatus(StrEnum):
    """Explicit readiness/data status for dashboard virtualization widgets (amendment A4.5, T77)."""

    OK = "ok"
    STALE = "stale"
    NO_PLATFORMS = "no_platforms"
    MONITORING_OFF = "monitoring_off"
    NO_DATA = "no_data"


class DashboardHostCapacityItem(DomainModel):
    """Expandable ESXi host row under a virtualization platform capacity card (amendment A4.5)."""

    name: str = Field(min_length=1, max_length=256)
    cluster: str | None = None
    state: str = Field(min_length=1, max_length=32)
    connection_state: str = Field(min_length=1, max_length=32)
    power_state: str = Field(min_length=1, max_length=32)
    maintenance_mode: bool = False
    physical_cores: NonNegativeInt
    cpu_usage_percent: float = Field(ge=0.0, le=100.0)
    memory_usage_percent: float = Field(ge=0.0, le=100.0)
    memory_total_mb: NonNegativeInt = 0
    memory_used_mb: NonNegativeInt = 0
    running_vms: NonNegativeInt
    total_vms: NonNegativeInt
    uptime_seconds: NonNegativeInt | None = None

    @field_validator("name", "state", "connection_state", "power_state")
    @classmethod
    def _safe_host_strings(cls, value: str) -> str:
        return _screen_dashboard_text(value, max_length=256)

    @field_validator("cluster")
    @classmethod
    def _safe_cluster(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _screen_dashboard_text(value, max_length=256)


class DashboardPlatformCapacityItem(DomainModel):
    """Per-platform capacity, reservation marker, and host rows (Widget 1, amendment A4.5).

    Per decision D21, a monitored vCenter or simulated hypervisor is always called a
    **virtualization platform**, never a "tenant". When ``has_data=False`` (before the first poll),
    all observed measurement and reservation-marker fields remain ``None`` so zeros are never
    presented as measurements (T77 criterion 6).
    """

    platform_id: VirtualizationPlatformId
    name: str = Field(min_length=1, max_length=100)
    kind: str = Field(min_length=1, max_length=32)
    simulated: bool
    enabled: bool = True
    status: str = Field(min_length=1, max_length=32)
    has_data: bool = False
    linked_site: Name | None = None
    last_poll_at: UtcDatetime | None = None
    last_good_poll_at: UtcDatetime | None = None
    last_error_code: str | None = None
    hosts_connected: NonNegativeInt | None = None
    hosts_total: NonNegativeInt | None = None
    physical_cores: NonNegativeInt | None = None
    vms_running: NonNegativeInt | None = None
    vms_total: NonNegativeInt | None = None
    cpu_used_mhz: NonNegativeInt | None = None
    cpu_capacity_mhz: NonNegativeInt | None = None
    cpu_usage_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    memory_used_mb: NonNegativeInt | None = None
    memory_capacity_mb: NonNegativeInt | None = None
    memory_usage_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    storage_used_bytes: NonNegativeInt | None = None
    storage_capacity_bytes: NonNegativeInt | None = None
    storage_free_bytes: NonNegativeInt | None = None
    storage_used_percent: float | None = Field(default=None, ge=0.0, le=100.0)
    reserved_vcpu: NonNegativeInt | None = None
    reserved_cpu_mhz: NonNegativeInt | None = None
    reserved_memory_mb: NonNegativeInt | None = None
    reserved_storage_gb: NonNegativeInt | None = None
    reserved_storage_bytes: NonNegativeInt | None = None
    hosts: tuple[DashboardHostCapacityItem, ...] = ()

    @field_validator("name", "kind", "status")
    @classmethod
    def _safe_platform_strings(cls, value: str) -> str:
        return _screen_dashboard_text(value, max_length=100)

    @field_validator("last_error_code")
    @classmethod
    def _safe_error_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _screen_dashboard_text(value, max_length=64)


class VirtualizationCapacityFigures(DomainModel):
    """Platform-administrator virtualization capacity figure (Widget 1, amendment A4.5, T77)."""

    status: VirtualizationWidgetStatus
    monitoring_enabled: bool = False
    has_platforms: bool = False
    has_data: bool = False
    platforms: tuple[DashboardPlatformCapacityItem, ...] = ()


class DashboardProvisionedVmItem(DomainModel):
    """One provisioned VM row in Widget 2 with every column of amendment A4.5 (task T77)."""

    moid: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=256)
    power_state: str = Field(min_length=1, max_length=32)
    instance_id: InstanceId
    instance_title: str = Field(min_length=1, max_length=256)
    tenant: Name | None = None
    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    platform_kind: str = Field(min_length=1, max_length=32)
    simulated: bool
    folder_path: str = Field(min_length=1, max_length=1024)
    vcpu: NonNegativeInt
    memory_mb: NonNegativeInt
    storage_used_bytes: NonNegativeInt
    storage_provisioned_bytes: NonNegativeInt
    running_seconds: NonNegativeInt | None = None
    powered_on_since: UtcDatetime | None = None

    @field_validator(
        "moid", "name", "power_state", "instance_title", "platform_name", "platform_kind"
    )
    @classmethod
    def _safe_vm_strings(cls, value: str) -> str:
        return _screen_dashboard_text(value, max_length=256)

    @field_validator("folder_path")
    @classmethod
    def _safe_folder_path(cls, value: str) -> str:
        return _screen_dashboard_text(value, max_length=1024)


class ProvisionedVmsFigures(DomainModel):
    """Visibility-scoped provisioned VMs figure (Widget 2, amendment A4.5, T77).

    When ``has_data=False`` (no platform, monitoring off without data, or before the first poll),
    all power-state counts and running-VM resource totals remain ``None`` so zeros are never
    presented as measurements (T77 criterion 6).
    """

    may_view: bool = True
    status: VirtualizationWidgetStatus = VirtualizationWidgetStatus.NO_PLATFORMS
    monitoring_enabled: bool = False
    has_platforms: bool = False
    has_data: bool = False
    running: NonNegativeInt | None = None
    powered_off: NonNegativeInt | None = None
    suspended: NonNegativeInt | None = None
    total: NonNegativeInt | None = None
    counts_by_power_state: FrozenMap[str, NonNegativeInt] | None = None
    running_vcpu: NonNegativeInt | None = None
    running_memory_mb: NonNegativeInt | None = None
    running_storage_used_bytes: NonNegativeInt | None = None
    running_storage_provisioned_bytes: NonNegativeInt | None = None
    items: tuple[DashboardProvisionedVmItem, ...] = ()


class DashboardSummary(DomainModel):
    """Complete read model returned by ``GET /dashboard``."""

    generated_at: UtcDatetime
    last_seq: NonNegativeInt
    scope: DashboardScope
    scenarios: ScenarioFigures
    instances: InstanceFigures
    vpn: VpnFigures
    active_users: ActiveUsersFigures
    integrations: IntegrationHealthRollup
    capacity_and_quota: CapacityQuotaRollup
    recent_activity: RecentActivityFigures
    orphaned_resources: OrphanedResourcesFigures
    virtualization_capacity: VirtualizationCapacityFigures | None = None
    provisioned_vms: ProvisionedVmsFigures = Field(default_factory=ProvisionedVmsFigures)


class DashboardEvent(DomainModel):
    """One stream update emitted on ``GET /dashboard/stream``."""

    seq: PositiveInt
    at: UtcDatetime
    kind: Name
    action: str
    subject_type: str
    subject_id: Text
    tenant: Name | None = None
    actor: Text
    correlation_id: str | None = None
    reservation_id: Text | None = None
