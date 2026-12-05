"""Frozen dashboard read models and stream event models (task T59; plan §12, §13).

Every model subclasses :class:`~cyberrange.domain.DomainModel` (``frozen=True``,
``extra="forbid"``, deeply immutable sequences and maps). No secret, private key, endpoint or
free-form exception string is carried by any model here.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, NonNegativeInt, PositiveInt

from cyberrange.domain import (
    AuditEventId,
    AuditOutcome,
    DomainModel,
    FrozenMap,
    HealthStatus,
    Name,
    QuotaRequest,
    ScenarioId,
    Text,
    UserId,
    UtcDatetime,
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
