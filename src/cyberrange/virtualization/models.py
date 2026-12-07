"""Domain and read models for monitored virtualization platforms (task T75; amendment A4.3, A4.4).

Per decision D21, a monitored vCenter (or simulated hypervisor) is always called a
**virtualization platform** (:class:`VirtualizationPlatform`, ID prefix ``vpl_``), never a
"tenant". "Tenant" refers strictly to an organisation on the cyber range.

Every model subclasses :class:`~cyberrange.domain.DomainModel` (frozen, ``extra="forbid"``,
screened against secret- or credential-shaped text).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import (
    AfterValidator,
    Field,
    NonNegativeInt,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    ConnectionId,
    DomainModel,
    DomainValidationError,
    FrozenMap,
    HealthStatus,
    InstanceId,
    Name,
    ScenarioId,
    UtcDatetime,
    VirtualizationPlatformId,
    find_forbidden_content,
    looks_like_secret_value,
)
from cyberrange.providers.esxi import (
    MonitorVm,
    VSphereMonitorSnapshot,
    validate_monitor_endpoint,
)

MAX_SHARED_TENANTS = 100
MIN_POLL_INTERVAL_SECONDS = 60
MAX_POLL_INTERVAL_SECONDS = 3600
DEFAULT_POLL_INTERVAL_SECONDS = 300
STALE_MISSED_POLLS_THRESHOLD = 2

_ERROR_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


def _check_safe_string(value: str, *, field_name: str = "text", max_length: int = 200) -> str:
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


PlatformName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, strip_whitespace=True),
    AfterValidator(lambda v: _check_safe_string(v, field_name="name", max_length=100)),
]


class PlatformKind(StrEnum):
    """Hypervisor / provider kind of a virtualization platform (decision D22, amendment A4.4)."""

    VCENTER = "vcenter"
    SIMULATED = "simulated"


class PlatformSource(StrEnum):
    """How a virtualization platform entered the registry."""

    INVENTORY_SITE = "inventory_site"
    """Automatically surfaced from a configured inventory site (zero setup)."""
    CONNECTION = "connection"
    """Monitor-only platform registered through the setup API / wizard from a vCenter connection."""


class PlatformStatus(StrEnum):
    """Operational status of a monitored virtualization platform (amendment A4.4)."""

    OK = "ok"
    STALE = "stale"
    UNREACHABLE = "unreachable"
    AUTH_FAILED = "auth_failed"
    NOT_OPTED_IN = "not_opted_in"
    DISABLED = "disabled"
    NO_DATA = "no_data"


class PlatformVisibility(StrEnum):
    """Who may observe tenant-scoped provisioned VMs on a virtualization platform (A4.3, A4.4).

    Platform, cluster, host, datastore, and unmanaged-VM figures are always restricted to
    platform administrators regardless of this setting (invariant 16).
    """

    PLATFORM_ADMINS = "platform_admins"
    """Only platform administrators see any data from this platform."""
    SHARED = "shared"
    """Named tenants in ``shared_with`` see their own tenant's provisioned VMs on this platform."""
    ALL_TENANTS = "all_tenants"
    """Every tenant sees its own tenant's provisioned VMs on this platform (inventory sites)."""


class MetricGroups(DomainModel):
    """Which telemetry groups a poll collects for a virtualization platform (amendment A4.3).

    ``capacity`` (clusters, ESXi hosts, datastores) is always enabled.
    """

    capacity: bool = True
    vm_inventory: bool = True
    utilization_history: bool = True
    alarms_and_events: bool = True

    @field_validator("capacity")
    @classmethod
    def _capacity_always_on(cls, value: bool) -> bool:
        if not value:
            raise PydanticCustomError(
                "capacity_always_enabled",
                "capacity metrics (clusters, hosts, datastores) are always enabled",
            )
        return True


class PlatformTypeDescriptor(DomainModel):
    """One virtualization platform type offered by the setup API (decision D22, amendment A4.3)."""

    kind: PlatformKind
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(min_length=1, max_length=400)
    connection_type: str = Field(min_length=1, max_length=40)
    icon: str = Field(default="virtualization", min_length=1, max_length=40)
    supports_tls: bool = True
    requires_credential: bool = True

    @field_validator("name", "description", "connection_type", "icon")
    @classmethod
    def _safe_fields(cls, value: str) -> str:
        return _check_safe_string(value, max_length=400)


VCENTER_PLATFORM_TYPE = PlatformTypeDescriptor(
    kind=PlatformKind.VCENTER,
    name="VMware vCenter",
    description=(
        "Monitor a vCenter with its datacenters, clusters, ESXi hosts, datastores and VMs."
    ),
    connection_type="vcenter",
    icon="virtualization",
    supports_tls=True,
    requires_credential=True,
)

AVAILABLE_PLATFORM_TYPES: tuple[PlatformTypeDescriptor, ...] = (VCENTER_PLATFORM_TYPE,)


class PlatformProbeOutcome(DomainModel):
    """Sanitised read-only probe outcome for a virtualization platform or candidate endpoint."""

    ok: bool
    status: HealthStatus
    reason: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    latency_ms: NonNegativeInt = 0
    product_version: str | None = None
    api_type: str | None = None
    simulated: bool = False
    observed_at: UtcDatetime

    @field_validator("product_version", "api_type")
    @classmethod
    def _safe_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_string(value, max_length=128)


class VirtualizationPlatform(DomainModel):
    """Registered virtualization platform record (task T75; amendment A4.3, A4.4)."""

    id: VirtualizationPlatformId
    name: PlatformName
    kind: PlatformKind
    source: PlatformSource = PlatformSource.CONNECTION
    connection_id: ConnectionId | None = None
    linked_site: Name | None = None
    endpoint: str
    visibility: PlatformVisibility = PlatformVisibility.PLATFORM_ADMINS
    shared_with: tuple[Name, ...] = ()
    polling_interval_seconds: int = Field(
        default=DEFAULT_POLL_INTERVAL_SECONDS,
        ge=MIN_POLL_INTERVAL_SECONDS,
        le=MAX_POLL_INTERVAL_SECONDS,
    )
    uses_default_interval: bool = True
    metric_groups: MetricGroups = Field(default_factory=MetricGroups)
    enabled: bool = True
    real_vcenter_opted_in: bool = False
    simulated: bool = False
    status: PlatformStatus = PlatformStatus.NO_DATA
    last_poll_at: UtcDatetime | None = None
    last_poll_duration_ms: NonNegativeInt | None = None
    last_good_poll_at: UtcDatetime | None = None
    missed_polls: NonNegativeInt = 0
    last_error_code: str | None = None
    product_version: str | None = None
    last_probe: PlatformProbeOutcome | None = None
    revision: PositiveInt = 1
    created_at: UtcDatetime
    updated_at: UtcDatetime
    created_by: str = "system.virtualization"

    @field_validator("endpoint")
    @classmethod
    def _valid_endpoint(cls, value: str) -> str:
        try:
            return validate_monitor_endpoint(value)
        except DomainValidationError as exc:
            raise PydanticCustomError("invalid_endpoint", exc.message) from None

    @field_validator("shared_with")
    @classmethod
    def _sorted_shared(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        deduped = tuple(sorted(set(value)))
        if len(deduped) > MAX_SHARED_TENANTS:
            raise PydanticCustomError(
                "too_many_shared_tenants",
                "shared_with supports at most {limit} tenants",
                {"limit": MAX_SHARED_TENANTS},
            )
        return deduped

    @field_validator("last_error_code")
    @classmethod
    def _valid_error_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _ERROR_CODE_RE.fullmatch(value):
            raise PydanticCustomError(
                "invalid_error_code",
                "last_error_code must be a snake_case identifier",
            )
        return value

    @field_validator("product_version", "created_by")
    @classmethod
    def _safe_metadata(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_string(value, max_length=128)

    @model_validator(mode="after")
    def _consistent(self) -> VirtualizationPlatform:
        if self.kind is PlatformKind.SIMULATED and not self.simulated:
            raise PydanticCustomError(
                "simulated_flag_mismatch",
                "a platform of kind 'simulated' must have simulated=True",
            )
        if self.source is PlatformSource.CONNECTION and self.connection_id is None:
            raise PydanticCustomError(
                "connection_required",
                "a monitor-only platform requires a connection_id",
            )
        if self.source is PlatformSource.INVENTORY_SITE and self.linked_site is None:
            raise PydanticCustomError(
                "linked_site_required",
                "an inventory-site platform requires linked_site",
            )
        if self.visibility is PlatformVisibility.SHARED and not self.shared_with:
            raise PydanticCustomError(
                "shared_tenants_required",
                "visibility 'shared' requires at least one tenant in shared_with",
            )
        if self.visibility is not PlatformVisibility.SHARED and self.shared_with:
            raise PydanticCustomError(
                "shared_tenants_forbidden",
                "shared_with is only permitted when visibility is 'shared'",
            )
        return self

    def shares_vms_with_tenant(self, tenant: str) -> bool:
        """Whether users of ``tenant`` may view their own provisioned VMs on this platform."""
        if self.visibility is PlatformVisibility.ALL_TENANTS:
            return True
        if self.visibility is PlatformVisibility.SHARED:
            return tenant in self.shared_with
        return False


class PlatformSnapshotRecord(DomainModel):
    """Latest stored point-in-time snapshot and poll timing metadata for one platform."""

    platform_id: VirtualizationPlatformId
    snapshot: VSphereMonitorSnapshot
    polled_at: UtcDatetime
    duration_ms: NonNegativeInt
    partial: bool = False


class EnrichedVm(DomainModel):
    """A monitored VM mapped to its owning instance, tenant, owner, and scenario (amendment A4.4).

    ``managed=True`` denotes a **provisioned VM** carrying a reservation tag that matches an
    instance; ``managed=False`` denotes an **unmanaged VM** visible only to platform
    administrators.
    """

    platform_id: VirtualizationPlatformId
    platform_name: str
    platform_kind: PlatformKind
    platform_simulated: bool
    vm: MonitorVm
    managed: bool
    instance_id: InstanceId | None = None
    instance_title: str | None = None
    instance_state: str | None = None
    tenant: Name | None = None
    owner: Name | None = None
    scenario_id: ScenarioId | None = None
    scenario_title: str | None = None

    @field_validator("platform_name")
    @classmethod
    def _safe_platform_name(cls, value: str) -> str:
        return _check_safe_string(value, field_name="platform_name", max_length=100)

    @field_validator("instance_title", "scenario_title", "instance_state")
    @classmethod
    def _safe_titles(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _check_safe_string(value, field_name="title", max_length=256)

    @model_validator(mode="after")
    def _ownership_consistent(self) -> EnrichedVm:
        if not self.managed and any(
            v is not None
            for v in (
                self.instance_id,
                self.instance_title,
                self.instance_state,
                self.tenant,
                self.owner,
                self.scenario_id,
                self.scenario_title,
            )
        ):
            raise PydanticCustomError(
                "unmanaged_vm_has_owner",
                "an unmanaged VM cannot carry instance ownership metadata",
            )
        if self.managed and (self.instance_id is None or self.tenant is None):
            raise PydanticCustomError(
                "managed_vm_missing_owner",
                "a provisioned VM must carry instance_id and tenant",
            )
        return self


class PlatformOverview(DomainModel):
    """Platform-administrator capacity & inventory summary for one platform (for T76 & T77)."""

    platform: VirtualizationPlatform
    snapshot_record: PlatformSnapshotRecord | None = None
    has_data: bool = False
    cluster_count: NonNegativeInt = 0
    resource_pool_count: NonNegativeInt = 0
    host_count: NonNegativeInt = 0
    connected_host_count: NonNegativeInt = 0
    datastore_count: NonNegativeInt = 0
    total_vms: NonNegativeInt = 0
    running_vms: NonNegativeInt = 0
    physical_cores: NonNegativeInt = 0
    cpu_capacity_mhz: NonNegativeInt = 0
    cpu_used_mhz: NonNegativeInt = 0
    cpu_usage_percent: float = 0.0
    memory_capacity_mb: NonNegativeInt = 0
    memory_used_mb: NonNegativeInt = 0
    memory_usage_percent: float = 0.0
    storage_capacity_bytes: NonNegativeInt = 0
    storage_used_bytes: NonNegativeInt = 0
    storage_free_bytes: NonNegativeInt = 0
    storage_used_percent: float = 0.0
    reserved_vcpu: NonNegativeInt = 0
    reserved_memory_mb: NonNegativeInt = 0
    reserved_storage_gb: NonNegativeInt = 0
    range_folder: str | None = None


class ProvisionedVmsQueryResult(DomainModel):
    """Visibility-scoped provisioned-VMs query result (for T76 & T77 Widget 2)."""

    monitoring_enabled: bool
    has_platforms: bool
    has_data: bool
    vms: tuple[EnrichedVm, ...] = ()
    counts_by_power_state: FrozenMap[str, NonNegativeInt] = Field(default_factory=dict)
    running_count: NonNegativeInt = 0
    running_vcpu: NonNegativeInt = 0
    running_memory_mb: NonNegativeInt = 0
    running_storage_used_bytes: NonNegativeInt = 0
    running_storage_provisioned_bytes: NonNegativeInt = 0


class PollCompletedEvent(DomainModel):
    """Notification emitted after every completed poll attempt (for T76 history/stream & T77)."""

    platform: VirtualizationPlatform
    snapshot_record: PlatformSnapshotRecord | None = None
    succeeded: bool
    polled_at: UtcDatetime
    duration_ms: NonNegativeInt
    error_code: str | None = None


class CollectorTickReport(DomainModel):
    """Deterministic summary of one :meth:`VirtualizationCollector.tick` pass."""

    polled: tuple[VirtualizationPlatformId, ...] = ()
    failed: tuple[VirtualizationPlatformId, ...] = ()
    skipped: tuple[VirtualizationPlatformId, ...] = ()
