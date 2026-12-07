"""Virtualization platform setup, registry, monitoring detail, and SSE stream API routes (T75, T76).

Per decision D21, a monitored vCenter (or simulated hypervisor) is always called a
**virtualization platform**, never a "tenant".

Setup & registry routes (T75)
    * ``GET /virtualization/platform-types``
    * ``GET /virtualization/platforms``
    * ``POST /virtualization/probe``
    * ``POST /virtualization/platforms``
    * ``PATCH /virtualization/platforms/{platform_id}``
    * ``POST /virtualization/platforms/{platform_id}/test``
    * ``POST /virtualization/platforms/{platform_id}/enable``
    * ``POST /virtualization/platforms/{platform_id}/disable``
    * ``POST /virtualization/platforms/{platform_id}/poll``
    * ``DELETE /virtualization/platforms/{platform_id}``

Read-only monitoring & SSE stream routes (T76; amendment A4.4)
    * ``GET /virtualization/summary``
    * ``GET /virtualization/tree``
    * ``GET /virtualization/platforms/{platform_id}``
    * ``GET /virtualization/hosts``
    * ``GET /virtualization/datastores``
    * ``GET /virtualization/vms``
    * ``GET /virtualization/utilization``
    * ``GET /virtualization/issues``
    * ``GET /virtualization/events``
    * ``GET /virtualization/stream``
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, IdempotencyKeyDep, authorizes, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.domain import DomainValidationError, HealthStatus
from cyberrange.policy.catalog import VIRTUALIZATION_MANAGE, VIRTUALIZATION_VIEW
from cyberrange.providers.esxi import (
    AlarmSeverity,
    EventLevel,
    HostConnectionState,
    HostPowerState,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    VmPowerState,
    VmToolsStatus,
)
from cyberrange.rbac import requires_permission
from cyberrange.virtualization import (
    MAX_POLL_INTERVAL_SECONDS,
    MIN_POLL_INTERVAL_SECONDS,
    AssetSummaryRollup,
    AssetTreeNode,
    AssetTreeNodeType,
    AssetTreeStatusDot,
    EventCounters,
    IssueCode,
    IssueRuleSummary,
    IssueSeverity,
    IssuesReport,
    MetricGroups,
    PlatformAlarmItem,
    PlatformDatastoreItem,
    PlatformDetail,
    PlatformEventItem,
    PlatformHostItem,
    PlatformKind,
    PlatformOverview,
    PlatformProbeOutcome,
    PlatformSource,
    PlatformStatus,
    PlatformTypeDescriptor,
    PlatformVisibility,
    PollCompletedEvent,
    UtilizationGranularity,
    UtilizationLevel,
    UtilizationQueryResult,
    UtilizationRange,
    UtilizationSeries,
    VirtualizationDataStatus,
    VirtualizationIssue,
    VirtualizationPlatform,
    VirtualizationService,
    VirtualizationStreamEvent,
    VirtualizationSummary,
    VirtualizationTree,
    VmListRow,
)

router = APIRouter(tags=["virtualization"])

_SUMMARY_PARAMS = frozenset({"kind", "platform_id", "datacenter", "cluster", "host", "tenant"})
_TREE_PARAMS = frozenset({"kind", "platform_id", "datacenter"})
_DETAIL_PARAMS: frozenset[str] = frozenset()
_UTILIZATION_PARAMS = frozenset(
    {"range", "kind", "platform_id", "datacenter", "cluster", "host", "level"}
)
_ISSUES_PARAMS = frozenset(
    {"kind", "platform_id", "datacenter", "cluster", "host", "code", "severity"}
)
_STREAM_PARAMS = frozenset({"after", "platform_id", "tenant"})


def _check_query_params(request: Request, allowed: frozenset[str]) -> None:
    unknown = sorted(set(request.query_params) - allowed)
    if unknown:
        raise DomainValidationError(
            "unknown query parameter",
            code="unknown_parameter",
            details={"parameters": unknown[:10], "allowed": sorted(allowed)},
        )


def get_virtualization_service(request: Request) -> VirtualizationService:
    state = request.app.state
    service = getattr(state, "virtualization_service", None) or state.services.virtualization
    assert isinstance(service, VirtualizationService)
    return service


VirtualizationServiceDep = Annotated[VirtualizationService, Depends(get_virtualization_service)]


@authorizes
def view_gate(g: GateDep, service: VirtualizationServiceDep) -> Gate:
    """Caller holds ``virtualization.view`` (or ``virtualization.manage``); refused otherwise."""
    service.require_view(g.principal)
    return g


@authorizes
def manage_gate(g: GateDep, service: VirtualizationServiceDep) -> Gate:
    """Caller holds ``virtualization.manage`` (platform admin); refused and audited otherwise."""
    service.require_manage(g.principal)
    return g


requires_permission(view_gate, VIRTUALIZATION_VIEW)
requires_permission(manage_gate, VIRTUALIZATION_MANAGE)
ViewDep = Annotated[Gate, Depends(view_gate)]
ManageDep = Annotated[Gate, Depends(manage_gate)]


# ----------------------------------------------------------------------------- T75 schemas


class PlatformTypeView(m.View):
    kind: PlatformKind
    name: str
    description: str
    connection_type: str
    icon: str
    supports_tls: bool
    requires_credential: bool


class PlatformTypeList(m.View):
    types: list[PlatformTypeView]


class MetricGroupsView(m.View):
    capacity: bool = True
    vm_inventory: bool = True
    utilization_history: bool = True
    alarms_and_events: bool = True


class MetricGroupsRequest(m.StrictRequest):
    capacity: bool = True
    vm_inventory: bool = True
    utilization_history: bool = True
    alarms_and_events: bool = True

    def to_domain(self) -> MetricGroups:
        return MetricGroups.parse(
            {
                "capacity": self.capacity,
                "vm_inventory": self.vm_inventory,
                "utilization_history": self.utilization_history,
                "alarms_and_events": self.alarms_and_events,
            }
        )


class PlatformProbeView(m.View):
    ok: bool
    status: HealthStatus
    reason: str
    latency_ms: int
    product_version: str | None = None
    api_type: str | None = None
    simulated: bool = False
    observed_at: datetime


class PlatformView(m.View):
    id: str
    name: str
    kind: PlatformKind
    source: PlatformSource
    connection_id: str | None = None
    linked_site: str | None = None
    endpoint: str
    visibility: PlatformVisibility
    shared_with: list[str]
    polling_interval_seconds: int
    uses_default_interval: bool
    metric_groups: MetricGroupsView
    enabled: bool
    real_vcenter_opted_in: bool
    simulated: bool
    status: PlatformStatus
    last_poll_at: datetime | None = None
    last_poll_duration_ms: int | None = None
    last_good_poll_at: datetime | None = None
    missed_polls: int = 0
    last_error_code: str | None = None
    product_version: str | None = None
    last_probe: PlatformProbeView | None = None
    has_data: bool = False
    cluster_count: int = 0
    host_count: int = 0
    connected_host_count: int = 0
    datastore_count: int = 0
    vm_count: int = 0
    running_vm_count: int = 0
    deletable: bool = True
    revision: int
    created_at: datetime
    updated_at: datetime
    created_by: str


class PlatformList(m.ListView):
    items: list[PlatformView]


class PlatformPollView(m.View):
    platform: PlatformView
    succeeded: bool
    polled_at: datetime
    duration_ms: int
    error_code: str | None = None
    partial: bool = False
    cluster_count: int = 0
    host_count: int = 0
    datastore_count: int = 0
    vm_count: int = 0
    running_vm_count: int = 0


class ProbeCandidateRequest(m.StrictRequest):
    kind: PlatformKind = PlatformKind.VCENTER
    connection_id: str | None = Field(default=None, max_length=80)
    endpoint: str | None = Field(default=None, max_length=260)
    credential_ref: str | None = Field(default=None, max_length=260)
    username: str | None = Field(default=None, max_length=120)
    tls_verify: bool = True
    ca_ref: str | None = Field(default=None, max_length=260)
    real_vcenter_opted_in: bool = False
    simulated: bool | None = None
    timeout_seconds: float | None = Field(default=None, gt=0, le=300)


class CreatePlatformRequest(m.StrictRequest):
    name: str = Field(min_length=1, max_length=100)
    kind: PlatformKind = PlatformKind.VCENTER
    connection_id: str = Field(min_length=1, max_length=80)
    linked_site: str | None = Field(default=None, max_length=128)
    visibility: PlatformVisibility = PlatformVisibility.PLATFORM_ADMINS
    shared_with: list[str] = Field(default_factory=list, max_length=100)
    polling_interval_seconds: int | None = Field(
        default=None,
        ge=MIN_POLL_INTERVAL_SECONDS,
        le=MAX_POLL_INTERVAL_SECONDS,
    )
    metric_groups: MetricGroupsRequest | None = None
    real_vcenter_opted_in: bool = False
    confirm_endpoint: str | None = Field(default=None, max_length=260)
    simulated: bool | None = None


class UpdatePlatformRequest(m.StrictRequest):
    revision: int | None = Field(default=None, ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=100)
    linked_site: str | None = Field(default=None, max_length=128)
    clear_linked_site: bool = False
    visibility: PlatformVisibility | None = None
    shared_with: list[str] | None = Field(default=None, max_length=100)
    polling_interval_seconds: int | None = Field(
        default=None,
        ge=MIN_POLL_INTERVAL_SECONDS,
        le=MAX_POLL_INTERVAL_SECONDS,
    )
    use_default_polling_interval: bool = False
    metric_groups: MetricGroupsRequest | None = None
    real_vcenter_opted_in: bool | None = None
    confirm_endpoint: str | None = Field(default=None, max_length=260)


class TestPlatformRequest(m.StrictRequest):
    __test__ = False

    timeout_seconds: float | None = Field(default=None, gt=0, le=300)


class PlatformStateRequest(m.StrictRequest):
    revision: int | None = Field(default=None, ge=1)


class PollPlatformRequest(m.StrictRequest):
    timeout_seconds: float | None = Field(default=None, gt=0, le=300)


# ----------------------------------------------------------------------------- T76 schemas


class AssetSummaryRollupView(m.View):
    platform_count: int = 0
    vcenter_count: int = 0
    simulated_count: int = 0
    datacenter_count: int = 0
    cluster_count: int = 0
    resource_pool_count: int = 0
    host_count: int = 0
    clustered_host_count: int = 0
    standalone_host_count: int = 0
    connected_host_count: int = 0
    datastore_count: int = 0
    vm_count: int = 0
    running_vm_count: int = 0
    physical_cores: int = 0
    cpu_capacity_mhz: int = 0
    cpu_used_mhz: int = 0
    cpu_usage_percent: float = 0.0
    memory_capacity_mb: int = 0
    memory_used_mb: int = 0
    memory_usage_percent: float = 0.0
    storage_capacity_bytes: int = 0
    storage_used_bytes: int = 0
    storage_free_bytes: int = 0
    storage_used_percent: float = 0.0
    last_poll_at: datetime | None = None
    last_good_poll_at: datetime | None = None


class PlatformTypeSummaryView(m.View):
    kind: PlatformKind
    label: str
    simulated: bool
    summary: AssetSummaryRollupView


class PlatformAssetSummaryView(m.View):
    platform_id: str
    name: str
    kind: PlatformKind
    simulated: bool
    status: PlatformStatus
    has_data: bool
    reserved_vcpu: int = 0
    reserved_memory_mb: int = 0
    reserved_storage_gb: int = 0
    summary: AssetSummaryRollupView


class ProvisionedVmsRollupView(m.View):
    vm_count: int = 0
    running_vm_count: int = 0
    powered_off_vm_count: int = 0
    suspended_vm_count: int = 0
    running_vcpu: int = 0
    running_memory_mb: int = 0
    running_storage_used_bytes: int = 0
    running_storage_provisioned_bytes: int = 0


class VirtualizationSummaryView(m.View):
    scope: Literal["platform", "tenant"]
    tenant: str | None = None
    monitoring_enabled: bool
    has_platforms: bool
    has_data: bool
    simulated: bool
    status: VirtualizationDataStatus
    last_seq: int = 0
    overall: AssetSummaryRollupView | None = None
    by_platform_type: list[PlatformTypeSummaryView] = Field(default_factory=list)
    by_platform: list[PlatformAssetSummaryView] = Field(default_factory=list)
    provisioned_vms: ProvisionedVmsRollupView


class AssetTreeNodeView(m.View):
    id: str
    label: str
    node_type: AssetTreeNodeType
    status: AssetTreeStatusDot
    status_label: str
    simulated: bool = False
    kind: PlatformKind | None = None
    platform_id: str | None = None
    datacenter: str | None = None
    cluster: str | None = None
    host: str | None = None
    host_count: int = 0
    vm_count: int = 0
    running_vm_count: int = 0
    children: list[AssetTreeNodeView] = Field(default_factory=list)


class VirtualizationTreeView(m.View):
    monitoring_enabled: bool
    has_platforms: bool
    nodes: list[AssetTreeNodeView] = Field(default_factory=list)


class ClusterView(m.View):
    name: str
    datacenter: str
    host_count: int
    physical_cores: int
    cpu_capacity_mhz: int
    cpu_used_mhz: int
    cpu_usage_percent: float
    memory_capacity_mb: int
    memory_used_mb: int
    memory_usage_percent: float


class HostView(m.View):
    platform_id: str
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    name: str
    datacenter: str
    cluster: str | None = None
    standalone: bool
    connection_state: HostConnectionState
    power_state: HostPowerState
    maintenance_mode: bool
    esxi_version: str
    cpu_model: str
    cpu_sockets: int
    physical_cores: int
    logical_threads: int
    cpu_capacity_mhz: int
    cpu_used_mhz: int
    cpu_usage_percent: float
    memory_total_mb: int
    memory_used_mb: int
    memory_usage_percent: float
    uptime_seconds: int | None = None
    running_vms: int
    total_vms: int


class HostList(m.ListView):
    items: list[HostView]


class DatastoreView(m.View):
    platform_id: str
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    name: str
    datacenter: str
    datastore_type: str
    capacity_bytes: int
    free_bytes: int
    used_bytes: int
    used_percent: float
    accessible: bool
    clusters: list[str]


class DatastoreList(m.ListView):
    items: list[DatastoreView]


class PlatformDetailView(m.View):
    platform: PlatformView
    has_data: bool
    partial: bool = False
    datacenters: list[str]
    resource_pool_count: int
    cluster_count: int
    host_count: int
    clustered_host_count: int
    standalone_host_count: int
    connected_host_count: int
    datastore_count: int
    vm_count: int
    running_vm_count: int
    physical_cores: int
    cpu_capacity_mhz: int
    cpu_used_mhz: int
    cpu_usage_percent: float
    memory_capacity_mb: int
    memory_used_mb: int
    memory_usage_percent: float
    storage_capacity_bytes: int
    storage_used_bytes: int
    storage_free_bytes: int
    storage_used_percent: float
    reserved_vcpu: int
    reserved_memory_mb: int
    reserved_storage_gb: int
    range_folder: str | None = None
    clusters: list[ClusterView]
    hosts: list[HostView]
    datastores: list[DatastoreView]
    issue_counts: dict[str, int]


class VmView(m.View):
    moid: str
    name: str
    power_state: VmPowerState
    folder_path: str
    datacenter: str
    cluster: str | None = None
    host: str | None = None
    resource_pool: str | None = None
    vcpu: int
    memory_mb: int
    storage_provisioned_bytes: int
    storage_used_bytes: int
    powered_on_since: datetime | None = None
    running_seconds: int | None = None
    guest_os_family: str | None = None
    tools_status: VmToolsStatus
    managed: bool
    platform_id: str
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    instance_id: str | None = None
    instance_title: str | None = None
    instance_state: str | None = None
    tenant: str | None = None
    owner: str | None = None
    scenario_id: str | None = None
    scenario_title: str | None = None


class VmList(m.ListView):
    items: list[VmView]


class UtilizationPointView(m.View):
    at: datetime
    value: float


class UtilizationSeriesView(m.View):
    id: str
    label: str
    platform_id: str
    platform_name: str
    simulated: bool
    subject_kind: str
    subject_name: str
    datacenter: str | None = None
    cluster: str | None = None
    unit: str = "%"
    latest_value: float | None = None
    average_value: float | None = None
    peak_value: float | None = None
    points: list[UtilizationPointView]


class UtilizationView(m.View):
    range: UtilizationRange
    granularity: UtilizationGranularity
    history_days: int
    window_start: datetime
    window_end: datetime
    subject_kind: str
    cpu_series: list[UtilizationSeriesView]
    memory_series: list[UtilizationSeriesView]
    datastore_series: list[UtilizationSeriesView]


class IssueThresholdsView(m.View):
    host_cpu_percent: int
    host_memory_percent: int
    datastore_used_percent: int


class VirtualizationIssueView(m.View):
    code: IssueCode
    severity: IssueSeverity
    platform_id: str
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    subject_kind: str
    subject_id: str
    subject_name: str
    datacenter: str | None = None
    cluster: str | None = None
    host: str | None = None
    folder_path: str | None = None
    instance_id: str | None = None
    instance_title: str | None = None
    tenant: str | None = None
    observed_value: float | int | str | None = None
    threshold_value: float | int | None = None
    detail: str


class IssueRuleSummaryView(m.View):
    code: IssueCode
    severity: IssueSeverity
    title: str
    description: str
    count: int
    items: list[VirtualizationIssueView]


class IssuesSummaryView(m.View):
    thresholds: IssueThresholdsView
    total_issues: int
    counts_by_severity: dict[str, int]
    rules: list[IssueRuleSummaryView]
    items: list[VirtualizationIssueView]


class EventCountersView(m.View):
    error: int = 0
    warning: int = 0
    info: int = 0
    total: int = 0


class AlarmCountersView(m.View):
    error: int = 0
    warning: int = 0
    total: int = 0


class VirtualizationAlarmView(m.View):
    platform_id: str
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    alarm_key: str
    entity_kind: str
    entity_name: str
    name: str
    severity: AlarmSeverity
    triggered_at: datetime


class VirtualizationEventView(m.View):
    platform_id: str
    platform_name: str
    platform_kind: PlatformKind
    simulated: bool
    event_id: str
    occurred_at: datetime
    level: EventLevel
    entity_kind: str
    entity_name: str
    message: str


class EventList(m.ListView):
    items: list[VirtualizationEventView]
    counters: EventCountersView
    alarms: list[VirtualizationAlarmView]
    alarm_counters: AlarmCountersView


class VirtualizationStreamEventView(m.View):
    seq: int
    at: datetime
    kind: Literal["poll"]
    platform_id: str
    platform_kind: PlatformKind
    simulated: bool
    platform_name: str | None = None
    status: PlatformStatus | None = None
    succeeded: bool | None = None
    duration_ms: int | None = None
    error_code: str | None = None
    tenant: str | None = None
    provisioned_vm_count: int | None = None


# ----------------------------------------------------------------------------- helpers


def _type_view(descriptor: PlatformTypeDescriptor) -> PlatformTypeView:
    return PlatformTypeView(
        kind=descriptor.kind,
        name=descriptor.name,
        description=descriptor.description,
        connection_type=descriptor.connection_type,
        icon=descriptor.icon,
        supports_tls=descriptor.supports_tls,
        requires_credential=descriptor.requires_credential,
    )


def _probe_view(probe: PlatformProbeOutcome) -> PlatformProbeView:
    return PlatformProbeView(
        ok=probe.ok,
        status=probe.status,
        reason=probe.reason,
        latency_ms=probe.latency_ms,
        product_version=probe.product_version,
        api_type=probe.api_type,
        simulated=probe.simulated,
        observed_at=probe.observed_at,
    )


def _platform_view(
    platform: VirtualizationPlatform,
    overview: PlatformOverview | None = None,
) -> PlatformView:
    return PlatformView(
        id=platform.id,
        name=platform.name,
        kind=platform.kind,
        source=platform.source,
        connection_id=platform.connection_id,
        linked_site=platform.linked_site,
        endpoint=platform.endpoint,
        visibility=platform.visibility,
        shared_with=list(platform.shared_with),
        polling_interval_seconds=platform.polling_interval_seconds,
        uses_default_interval=platform.uses_default_interval,
        metric_groups=MetricGroupsView(
            capacity=platform.metric_groups.capacity,
            vm_inventory=platform.metric_groups.vm_inventory,
            utilization_history=platform.metric_groups.utilization_history,
            alarms_and_events=platform.metric_groups.alarms_and_events,
        ),
        enabled=platform.enabled,
        real_vcenter_opted_in=platform.real_vcenter_opted_in,
        simulated=platform.simulated,
        status=platform.status,
        last_poll_at=platform.last_poll_at,
        last_poll_duration_ms=platform.last_poll_duration_ms,
        last_good_poll_at=platform.last_good_poll_at,
        missed_polls=platform.missed_polls,
        last_error_code=platform.last_error_code,
        product_version=platform.product_version,
        last_probe=_probe_view(platform.last_probe) if platform.last_probe is not None else None,
        has_data=overview.has_data if overview is not None else False,
        cluster_count=overview.cluster_count if overview is not None else 0,
        host_count=overview.host_count if overview is not None else 0,
        connected_host_count=overview.connected_host_count if overview is not None else 0,
        datastore_count=overview.datastore_count if overview is not None else 0,
        vm_count=overview.total_vms if overview is not None else 0,
        running_vm_count=overview.running_vms if overview is not None else 0,
        deletable=platform.source is PlatformSource.CONNECTION,
        revision=platform.revision,
        created_at=platform.created_at,
        updated_at=platform.updated_at,
        created_by=platform.created_by,
    )


def _view_with_overview(
    service: VirtualizationService,
    principal: Any,
    platform: VirtualizationPlatform,
) -> PlatformView:
    overviews = service.list_platform_overviews(principal, platform_id=platform.id)
    overview = overviews[0] if overviews else None
    return _platform_view(platform, overview)


def _poll_view(
    service: VirtualizationService,
    principal: Any,
    event: PollCompletedEvent,
) -> PlatformPollView:
    overviews = service.list_platform_overviews(principal, platform_id=event.platform.id)
    overview = overviews[0] if overviews else None
    snap_rec = event.snapshot_record
    return PlatformPollView(
        platform=_platform_view(event.platform, overview),
        succeeded=event.succeeded,
        polled_at=event.polled_at,
        duration_ms=event.duration_ms,
        error_code=event.error_code,
        partial=snap_rec.partial if snap_rec is not None else False,
        cluster_count=overview.cluster_count if overview is not None else 0,
        host_count=overview.host_count if overview is not None else 0,
        datastore_count=overview.datastore_count if overview is not None else 0,
        vm_count=overview.total_vms if overview is not None else 0,
        running_vm_count=overview.running_vms if overview is not None else 0,
    )


def _rollup_view(r: AssetSummaryRollup) -> AssetSummaryRollupView:
    return AssetSummaryRollupView(
        platform_count=r.platform_count,
        vcenter_count=r.vcenter_count,
        simulated_count=r.simulated_count,
        datacenter_count=r.datacenter_count,
        cluster_count=r.cluster_count,
        resource_pool_count=r.resource_pool_count,
        host_count=r.host_count,
        clustered_host_count=r.clustered_host_count,
        standalone_host_count=r.standalone_host_count,
        connected_host_count=r.connected_host_count,
        datastore_count=r.datastore_count,
        vm_count=r.vm_count,
        running_vm_count=r.running_vm_count,
        physical_cores=r.physical_cores,
        cpu_capacity_mhz=r.cpu_capacity_mhz,
        cpu_used_mhz=r.cpu_used_mhz,
        cpu_usage_percent=r.cpu_usage_percent,
        memory_capacity_mb=r.memory_capacity_mb,
        memory_used_mb=r.memory_used_mb,
        memory_usage_percent=r.memory_usage_percent,
        storage_capacity_bytes=r.storage_capacity_bytes,
        storage_used_bytes=r.storage_used_bytes,
        storage_free_bytes=r.storage_free_bytes,
        storage_used_percent=r.storage_used_percent,
        last_poll_at=r.last_poll_at,
        last_good_poll_at=r.last_good_poll_at,
    )


def _summary_view(s: VirtualizationSummary) -> VirtualizationSummaryView:
    return VirtualizationSummaryView(
        scope=s.scope,
        tenant=s.tenant,
        monitoring_enabled=s.monitoring_enabled,
        has_platforms=s.has_platforms,
        has_data=s.has_data,
        simulated=s.simulated,
        status=s.status,
        last_seq=s.last_seq,
        overall=_rollup_view(s.overall) if s.overall is not None else None,
        by_platform_type=[
            PlatformTypeSummaryView(
                kind=t.kind,
                label=t.label,
                simulated=t.simulated,
                summary=_rollup_view(t.summary),
            )
            for t in s.by_platform_type
        ],
        by_platform=[
            PlatformAssetSummaryView(
                platform_id=p.platform_id,
                name=p.name,
                kind=p.kind,
                simulated=p.simulated,
                status=p.status,
                has_data=p.has_data,
                reserved_vcpu=p.reserved_vcpu,
                reserved_memory_mb=p.reserved_memory_mb,
                reserved_storage_gb=p.reserved_storage_gb,
                summary=_rollup_view(p.summary),
            )
            for p in s.by_platform
        ],
        provisioned_vms=ProvisionedVmsRollupView(
            vm_count=s.provisioned_vms.vm_count,
            running_vm_count=s.provisioned_vms.running_vm_count,
            powered_off_vm_count=s.provisioned_vms.powered_off_vm_count,
            suspended_vm_count=s.provisioned_vms.suspended_vm_count,
            running_vcpu=s.provisioned_vms.running_vcpu,
            running_memory_mb=s.provisioned_vms.running_memory_mb,
            running_storage_used_bytes=s.provisioned_vms.running_storage_used_bytes,
            running_storage_provisioned_bytes=s.provisioned_vms.running_storage_provisioned_bytes,
        ),
    )


def _tree_node_view(n: AssetTreeNode) -> AssetTreeNodeView:
    return AssetTreeNodeView(
        id=n.id,
        label=n.label,
        node_type=n.node_type,
        status=n.status,
        status_label=n.status_label,
        simulated=n.simulated,
        kind=n.kind,
        platform_id=n.platform_id,
        datacenter=n.datacenter,
        cluster=n.cluster,
        host=n.host,
        host_count=n.host_count,
        vm_count=n.vm_count,
        running_vm_count=n.running_vm_count,
        children=[_tree_node_view(c) for c in n.children],
    )


def _tree_view(tree: VirtualizationTree) -> VirtualizationTreeView:
    return VirtualizationTreeView(
        monitoring_enabled=tree.monitoring_enabled,
        has_platforms=tree.has_platforms,
        nodes=[_tree_node_view(n) for n in tree.nodes],
    )


def _cluster_view(c: MonitorCluster) -> ClusterView:
    return ClusterView(
        name=c.name,
        datacenter=c.datacenter,
        host_count=c.host_count,
        physical_cores=c.physical_cores,
        cpu_capacity_mhz=c.cpu_capacity_mhz,
        cpu_used_mhz=c.cpu_used_mhz,
        cpu_usage_percent=c.cpu_usage_percent,
        memory_capacity_mb=c.memory_capacity_mb,
        memory_used_mb=c.memory_used_mb,
        memory_usage_percent=c.memory_usage_percent,
    )


def _host_view_from_parts(
    platform_id: str,
    platform_name: str,
    platform_kind: PlatformKind,
    simulated: bool,
    h: MonitorHost,
) -> HostView:
    return HostView(
        platform_id=platform_id,
        platform_name=platform_name,
        platform_kind=platform_kind,
        simulated=simulated,
        name=h.name,
        datacenter=h.datacenter,
        cluster=h.cluster,
        standalone=not h.cluster,
        connection_state=h.connection_state,
        power_state=h.power_state,
        maintenance_mode=h.maintenance_mode,
        esxi_version=h.esxi_version,
        cpu_model=h.cpu_model,
        cpu_sockets=h.cpu_sockets,
        physical_cores=h.physical_cores,
        logical_threads=h.logical_threads,
        cpu_capacity_mhz=h.cpu_capacity_mhz,
        cpu_used_mhz=h.cpu_used_mhz,
        cpu_usage_percent=h.cpu_usage_percent,
        memory_total_mb=h.memory_total_mb,
        memory_used_mb=h.memory_used_mb,
        memory_usage_percent=h.memory_usage_percent,
        uptime_seconds=h.uptime_seconds,
        running_vms=h.running_vms,
        total_vms=h.total_vms,
    )


def _host_item_view(item: PlatformHostItem) -> HostView:
    return _host_view_from_parts(
        item.platform_id,
        item.platform_name,
        item.platform_kind,
        item.simulated,
        item.host,
    )


def _datastore_view_from_parts(
    platform_id: str,
    platform_name: str,
    platform_kind: PlatformKind,
    simulated: bool,
    ds: MonitorDatastore,
) -> DatastoreView:
    return DatastoreView(
        platform_id=platform_id,
        platform_name=platform_name,
        platform_kind=platform_kind,
        simulated=simulated,
        name=ds.name,
        datacenter=ds.datacenter,
        datastore_type=ds.datastore_type,
        capacity_bytes=ds.capacity_bytes,
        free_bytes=ds.free_bytes,
        used_bytes=ds.used_bytes,
        used_percent=ds.used_percent,
        accessible=ds.accessible,
        clusters=list(ds.clusters),
    )


def _datastore_item_view(item: PlatformDatastoreItem) -> DatastoreView:
    return _datastore_view_from_parts(
        item.platform_id,
        item.platform_name,
        item.platform_kind,
        item.simulated,
        item.datastore,
    )


def _detail_view(d: PlatformDetail) -> PlatformDetailView:
    p = d.platform
    pv = PlatformView(
        id=p.id,
        name=p.name,
        kind=p.kind,
        source=p.source,
        connection_id=p.connection_id,
        linked_site=p.linked_site,
        endpoint=p.endpoint,
        visibility=p.visibility,
        shared_with=list(p.shared_with),
        polling_interval_seconds=p.polling_interval_seconds,
        uses_default_interval=p.uses_default_interval,
        metric_groups=MetricGroupsView(
            capacity=p.metric_groups.capacity,
            vm_inventory=p.metric_groups.vm_inventory,
            utilization_history=p.metric_groups.utilization_history,
            alarms_and_events=p.metric_groups.alarms_and_events,
        ),
        enabled=p.enabled,
        real_vcenter_opted_in=p.real_vcenter_opted_in,
        simulated=p.simulated,
        status=p.status,
        last_poll_at=p.last_poll_at,
        last_poll_duration_ms=p.last_poll_duration_ms,
        last_good_poll_at=p.last_good_poll_at,
        missed_polls=p.missed_polls,
        last_error_code=p.last_error_code,
        product_version=p.product_version,
        last_probe=_probe_view(p.last_probe) if p.last_probe is not None else None,
        has_data=d.has_data,
        cluster_count=d.cluster_count,
        host_count=d.host_count,
        connected_host_count=d.connected_host_count,
        datastore_count=d.datastore_count,
        vm_count=d.vm_count,
        running_vm_count=d.running_vm_count,
        deletable=p.source is PlatformSource.CONNECTION,
        revision=p.revision,
        created_at=p.created_at,
        updated_at=p.updated_at,
        created_by=p.created_by,
    )
    return PlatformDetailView(
        platform=pv,
        has_data=d.has_data,
        partial=d.partial,
        datacenters=list(d.datacenters),
        resource_pool_count=d.resource_pool_count,
        cluster_count=d.cluster_count,
        host_count=d.host_count,
        clustered_host_count=d.clustered_host_count,
        standalone_host_count=d.standalone_host_count,
        connected_host_count=d.connected_host_count,
        datastore_count=d.datastore_count,
        vm_count=d.vm_count,
        running_vm_count=d.running_vm_count,
        physical_cores=d.physical_cores,
        cpu_capacity_mhz=d.cpu_capacity_mhz,
        cpu_used_mhz=d.cpu_used_mhz,
        cpu_usage_percent=d.cpu_usage_percent,
        memory_capacity_mb=d.memory_capacity_mb,
        memory_used_mb=d.memory_used_mb,
        memory_usage_percent=d.memory_usage_percent,
        storage_capacity_bytes=d.storage_capacity_bytes,
        storage_used_bytes=d.storage_used_bytes,
        storage_free_bytes=d.storage_free_bytes,
        storage_used_percent=d.storage_used_percent,
        reserved_vcpu=d.reserved_vcpu,
        reserved_memory_mb=d.reserved_memory_mb,
        reserved_storage_gb=d.reserved_storage_gb,
        range_folder=d.range_folder,
        clusters=[_cluster_view(c) for c in d.clusters],
        hosts=[_host_view_from_parts(p.id, p.name, p.kind, p.simulated, h) for h in d.hosts],
        datastores=[
            _datastore_view_from_parts(p.id, p.name, p.kind, p.simulated, ds) for ds in d.datastores
        ],
        issue_counts=dict(d.issue_counts),
    )


def _vm_row_view(row: VmListRow) -> VmView:
    vm = row.vm
    return VmView(
        moid=vm.moid,
        name=vm.name,
        power_state=vm.power_state,
        folder_path=vm.folder_path,
        datacenter=vm.datacenter,
        cluster=vm.cluster,
        host=vm.host,
        resource_pool=vm.resource_pool,
        vcpu=vm.vcpu,
        memory_mb=vm.memory_mb,
        storage_provisioned_bytes=vm.storage_provisioned_bytes,
        storage_used_bytes=vm.storage_used_bytes,
        powered_on_since=vm.powered_on_since,
        running_seconds=vm.running_seconds,
        guest_os_family=vm.guest_os_family,
        tools_status=vm.tools_status,
        managed=row.managed,
        platform_id=row.platform_id,
        platform_name=row.platform_name,
        platform_kind=row.platform_kind,
        simulated=row.simulated,
        instance_id=row.instance_id,
        instance_title=row.instance_title,
        instance_state=row.instance_state,
        tenant=row.tenant,
        owner=row.owner,
        scenario_id=row.scenario_id,
        scenario_title=row.scenario_title,
    )


def _series_view(s: UtilizationSeries) -> UtilizationSeriesView:
    return UtilizationSeriesView(
        id=s.id,
        label=s.label,
        platform_id=s.platform_id,
        platform_name=s.platform_name,
        simulated=s.simulated,
        subject_kind=s.subject_kind.value,
        subject_name=s.subject_name,
        datacenter=s.datacenter,
        cluster=s.cluster,
        unit=s.unit,
        latest_value=s.latest_value,
        average_value=s.average_value,
        peak_value=s.peak_value,
        points=[UtilizationPointView(at=pt.at, value=pt.value) for pt in s.points],
    )


def _utilization_view(res: UtilizationQueryResult) -> UtilizationView:
    return UtilizationView(
        range=res.range,
        granularity=res.granularity,
        history_days=res.history_days,
        window_start=res.window_start,
        window_end=res.window_end,
        subject_kind=res.subject_kind.value,
        cpu_series=[_series_view(s) for s in res.cpu_series],
        memory_series=[_series_view(s) for s in res.memory_series],
        datastore_series=[_series_view(s) for s in res.datastore_series],
    )


def _issue_view(i: VirtualizationIssue) -> VirtualizationIssueView:
    return VirtualizationIssueView(
        code=i.code,
        severity=i.severity,
        platform_id=i.platform_id,
        platform_name=i.platform_name,
        platform_kind=i.platform_kind,
        simulated=i.simulated,
        subject_kind=i.subject_kind.value,
        subject_id=i.subject_id,
        subject_name=i.subject_name,
        datacenter=i.datacenter,
        cluster=i.cluster,
        host=i.host,
        folder_path=i.folder_path,
        instance_id=i.instance_id,
        instance_title=i.instance_title,
        tenant=i.tenant,
        observed_value=i.observed_value,
        threshold_value=i.threshold_value,
        detail=i.detail,
    )


def _rule_summary_view(r: IssueRuleSummary) -> IssueRuleSummaryView:
    return IssueRuleSummaryView(
        code=r.code,
        severity=r.severity,
        title=r.title,
        description=r.description,
        count=r.count,
        items=[_issue_view(i) for i in r.items],
    )


def _issues_report_view(rep: IssuesReport) -> IssuesSummaryView:
    return IssuesSummaryView(
        thresholds=IssueThresholdsView(
            host_cpu_percent=rep.thresholds.host_cpu_percent,
            host_memory_percent=rep.thresholds.host_memory_percent,
            datastore_used_percent=rep.thresholds.datastore_used_percent,
        ),
        total_issues=rep.total_issues,
        counts_by_severity=dict(rep.counts_by_severity),
        rules=[_rule_summary_view(r) for r in rep.rules],
        items=[_issue_view(i) for i in rep.items],
    )


def _alarm_view(a: PlatformAlarmItem) -> VirtualizationAlarmView:
    return VirtualizationAlarmView(
        platform_id=a.platform_id,
        platform_name=a.platform_name,
        platform_kind=a.platform_kind,
        simulated=a.simulated,
        alarm_key=a.alarm_key,
        entity_kind=a.entity_kind,
        entity_name=a.entity_name,
        name=a.name,
        severity=a.severity,
        triggered_at=a.triggered_at,
    )


def _event_item_view(e: PlatformEventItem) -> VirtualizationEventView:
    return VirtualizationEventView(
        platform_id=e.platform_id,
        platform_name=e.platform_name,
        platform_kind=e.platform_kind,
        simulated=e.simulated,
        event_id=e.event_id,
        occurred_at=e.occurred_at,
        level=e.level,
        entity_kind=e.entity_kind,
        entity_name=e.entity_name,
        message=e.message,
    )


def _stream_event_view(e: VirtualizationStreamEvent) -> VirtualizationStreamEventView:
    return VirtualizationStreamEventView(
        seq=e.seq,
        at=e.at,
        kind=e.kind,
        platform_id=e.platform_id,
        platform_kind=e.platform_kind,
        simulated=e.simulated,
        platform_name=e.platform_name,
        status=e.status,
        succeeded=e.succeeded,
        duration_ms=e.duration_ms,
        error_code=e.error_code,
        tenant=e.tenant,
        provisioned_vm_count=e.provisioned_vm_count,
    )


# ----------------------------------------------------------------------------- ListSpecs


_PLATFORMS_SPEC = ListSpec[PlatformView](
    sorts={
        **attr_sorts(
            "polling_interval_seconds", "created_at", "updated_at", "host_count", "vm_count"
        ),
        "name": lambda p: p.name.lower(),
        "kind": lambda p: p.kind.value,
        "status": lambda p: p.status.value,
        "last_poll_at": lambda p: (
            p.last_poll_at.timestamp() if p.last_poll_at is not None else -1.0
        ),
    },
    default_sort="name",
    search=lambda p: (
        p.name,
        p.endpoint,
        p.kind.value,
        p.linked_site or "",
    ),
)

_HOSTS_SPEC = ListSpec[HostView](
    sorts={
        **attr_sorts(
            "physical_cores",
            "cpu_usage_percent",
            "memory_total_mb",
            "memory_usage_percent",
            "running_vms",
            "total_vms",
            "uptime_seconds",
        ),
        "name": lambda h: h.name.lower(),
        "platform_name": lambda h: h.platform_name.lower(),
        "datacenter": lambda h: h.datacenter.lower(),
        "cluster": lambda h: h.cluster.lower() if h.cluster is not None else None,
        "connection_state": lambda h: h.connection_state.value,
    },
    default_sort="name",
    search=lambda h: (
        h.name,
        h.platform_name,
        h.datacenter,
        h.cluster or "",
        h.cpu_model,
        h.esxi_version,
    ),
)

_DATASTORES_SPEC = ListSpec[DatastoreView](
    sorts={
        **attr_sorts(
            "capacity_bytes",
            "free_bytes",
            "used_bytes",
            "used_percent",
        ),
        "name": lambda d: d.name.lower(),
        "platform_name": lambda d: d.platform_name.lower(),
        "datacenter": lambda d: d.datacenter.lower(),
        "datastore_type": lambda d: d.datastore_type.lower(),
    },
    default_sort="name",
    search=lambda d: (
        d.name,
        d.platform_name,
        d.datacenter,
        d.datastore_type,
        *d.clusters,
    ),
)

_VMS_SPEC = ListSpec[VmListRow](
    sorts={
        "name": lambda r: r.vm.name.lower(),
        "vcpu": lambda r: r.vm.vcpu,
        "memory_mb": lambda r: r.vm.memory_mb,
        "storage_used_bytes": lambda r: r.vm.storage_used_bytes,
        "storage_provisioned_bytes": lambda r: r.vm.storage_provisioned_bytes,
        "running_seconds": lambda r: r.vm.running_seconds,
        "power_state": lambda r: r.vm.power_state.value,
        "platform_name": lambda r: r.platform_name.lower(),
        "host": lambda r: r.vm.host.lower() if r.vm.host is not None else None,
        "cluster": lambda r: r.vm.cluster.lower() if r.vm.cluster is not None else None,
        "managed": lambda r: 1 if r.managed else 0,
    },
    default_sort="name",
    search=lambda r: (
        r.vm.name,
        r.vm.folder_path,
        r.vm.datacenter,
        r.vm.cluster,
        r.vm.host,
        r.platform_name,
        r.instance_id,
        r.instance_title,
        r.tenant,
        r.scenario_title,
    ),
)

_EVENTS_SPEC = ListSpec[PlatformEventItem](
    sorts={
        "occurred_at": lambda e: e.occurred_at.timestamp(),
        "level": lambda e: e.level.value,
        "entity_name": lambda e: e.entity_name.lower(),
        "entity_kind": lambda e: e.entity_kind.lower(),
        "platform_name": lambda e: e.platform_name.lower(),
    },
    default_sort="-occurred_at",
    search=lambda e: (
        e.message,
        e.entity_name,
        e.entity_kind,
        e.platform_name,
        e.level.value,
        e.event_id,
    ),
)


# ----------------------------------------------------------------------------- T75 routes


@router.get(
    "/virtualization/platform-types",
    response_model=PlatformTypeList,
    summary="Available virtualization platform types for the monitoring setup wizard",
)
def list_platform_types(
    g: ViewDep,
    service: VirtualizationServiceDep,
) -> PlatformTypeList:
    return PlatformTypeList(types=[_type_view(t) for t in service.platform_types(g.principal)])


@router.get(
    "/virtualization/platforms",
    response_model=PlatformList,
    summary="Registered virtualization platforms (platform administrators only per A4.4)",
)
def list_platforms(
    g: ViewDep,
    service: VirtualizationServiceDep,
    query: ListQueryDep,
    kind: PlatformKind | None = None,
    status: PlatformStatus | None = None,
    enabled: bool | None = None,
    simulated: bool | None = None,
    source: PlatformSource | None = None,
) -> PlatformList:
    overviews = service.list_platform_overviews(g.principal)
    views = [
        _platform_view(o.platform, o)
        for o in overviews
        if (kind is None or o.platform.kind is kind)
        and (status is None or o.platform.status is status)
        and (enabled is None or o.platform.enabled is enabled)
        and (simulated is None or o.platform.simulated is simulated)
        and (source is None or o.platform.source is source)
    ]
    page = paginate(views, query, _PLATFORMS_SPEC)
    return PlatformList(items=list(page.items), **page.meta())


@router.post(
    "/virtualization/probe",
    response_model=PlatformProbeView,
    summary="Stateless read-only probe for a candidate virtualization platform connection",
)
def probe_candidate_platform(
    body: ProbeCandidateRequest,
    g: ManageDep,
    service: VirtualizationServiceDep,
) -> PlatformProbeView:
    outcome = service.probe_candidate(
        g.principal,
        kind=body.kind,
        connection_id=body.connection_id,
        endpoint=body.endpoint,
        credential_ref=body.credential_ref,
        username=body.username,
        tls_verify=body.tls_verify,
        ca_ref=body.ca_ref,
        real_vcenter_opted_in=body.real_vcenter_opted_in,
        simulated=body.simulated,
        timeout_seconds=body.timeout_seconds,
    )
    return _probe_view(outcome)


@router.post(
    "/virtualization/platforms",
    response_model=PlatformView,
    status_code=201,
    summary="Register a monitor-only virtualization platform from a vCenter connection",
)
def create_platform(
    body: CreatePlatformRequest,
    request: Request,
    g: ManageDep,
    service: VirtualizationServiceDep,
    key: IdempotencyKeyDep,
) -> Any:
    def work() -> PlatformView:
        created = service.create_platform(
            g.principal,
            name=body.name,
            kind=body.kind,
            connection_id=body.connection_id,
            linked_site=body.linked_site,
            visibility=body.visibility,
            shared_with=body.shared_with,
            polling_interval_seconds=body.polling_interval_seconds,
            metric_groups=body.metric_groups.to_domain() if body.metric_groups else None,
            real_vcenter_opted_in=body.real_vcenter_opted_in,
            confirm_endpoint=body.confirm_endpoint,
            simulated=body.simulated,
        )
        return _view_with_overview(service, g.principal, created)

    return run_idempotent(
        g.s,
        g.principal,
        request,
        key,
        body,
        201,
        work,
        location=lambda b: f"/api/v1/virtualization/platforms/{b['id']}",
    )


@router.get(
    "/virtualization/platforms/{platform_id}",
    response_model=PlatformDetailView,
    summary="Detailed read-only capacity, clusters, hosts, datastores, and issue counts",
)
def get_platform_detail(
    platform_id: str,
    request: Request,
    g: ViewDep,
    service: VirtualizationServiceDep,
) -> PlatformDetailView:
    _check_query_params(request, _DETAIL_PARAMS)
    return _detail_view(service.platform_detail(g.principal, platform_id))


@router.patch(
    "/virtualization/platforms/{platform_id}",
    response_model=PlatformView,
    summary="Update a virtualization platform's polling, metric groups, visibility, or opt-in",
)
def update_platform(
    platform_id: str,
    body: UpdatePlatformRequest,
    g: ManageDep,
    service: VirtualizationServiceDep,
) -> PlatformView:
    updated = service.update_platform(
        g.principal,
        platform_id,
        expected_revision=body.revision,
        name=body.name,
        linked_site=body.linked_site,
        clear_linked_site=body.clear_linked_site,
        visibility=body.visibility,
        shared_with=body.shared_with,
        polling_interval_seconds=body.polling_interval_seconds,
        use_default_polling_interval=body.use_default_polling_interval,
        metric_groups=body.metric_groups.to_domain() if body.metric_groups else None,
        real_vcenter_opted_in=body.real_vcenter_opted_in,
        confirm_endpoint=body.confirm_endpoint,
    )
    return _view_with_overview(service, g.principal, updated)


@router.post(
    "/virtualization/platforms/{platform_id}/test",
    response_model=PlatformProbeView,
    summary="Run a read-only connection probe against a registered virtualization platform",
)
def test_platform(
    platform_id: str,
    g: ManageDep,
    service: VirtualizationServiceDep,
    body: TestPlatformRequest | None = None,
) -> PlatformProbeView:
    outcome = service.test_platform(
        g.principal,
        platform_id,
        timeout_seconds=None if body is None else body.timeout_seconds,
    )
    return _probe_view(outcome)


@router.post(
    "/virtualization/platforms/{platform_id}/enable",
    response_model=PlatformView,
    summary="Enable periodic polling for a virtualization platform (requires passing probe)",
)
def enable_platform(
    platform_id: str,
    g: ManageDep,
    service: VirtualizationServiceDep,
    body: PlatformStateRequest | None = None,
) -> PlatformView:
    updated = service.enable_platform(
        g.principal,
        platform_id,
        expected_revision=None if body is None else body.revision,
    )
    return _view_with_overview(service, g.principal, updated)


@router.post(
    "/virtualization/platforms/{platform_id}/disable",
    response_model=PlatformView,
    summary="Disable periodic polling for a virtualization platform",
)
def disable_platform(
    platform_id: str,
    g: ManageDep,
    service: VirtualizationServiceDep,
    body: PlatformStateRequest | None = None,
) -> PlatformView:
    updated = service.disable_platform(
        g.principal,
        platform_id,
        expected_revision=None if body is None else body.revision,
    )
    return _view_with_overview(service, g.principal, updated)


@router.post(
    "/virtualization/platforms/{platform_id}/poll",
    response_model=PlatformPollView,
    summary="Run an immediate read-only snapshot poll on a virtualization platform",
)
def poll_platform(
    platform_id: str,
    g: ManageDep,
    service: VirtualizationServiceDep,
    body: PollPlatformRequest | None = None,
) -> PlatformPollView:
    event = service.poll_platform(
        g.principal,
        platform_id,
        timeout_seconds=None if body is None else body.timeout_seconds,
    )
    return _poll_view(service, g.principal, event)


@router.delete(
    "/virtualization/platforms/{platform_id}",
    status_code=204,
    summary="Delete a monitor-only platform's own records and snapshots (vCenter is untouched)",
)
def delete_platform(
    platform_id: str,
    g: ManageDep,
    service: VirtualizationServiceDep,
) -> Response:
    service.delete_platform(g.principal, platform_id)
    return Response(status_code=204)


# ----------------------------------------------------------------------------- T76 routes


@router.get(
    "/virtualization/summary",
    response_model=VirtualizationSummaryView,
    summary="Asset summary overall, per platform type, and per platform (A4.4, T76 c1)",
)
def get_virtualization_summary(
    request: Request,
    g: ViewDep,
    service: VirtualizationServiceDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    host: Annotated[str | None, Query(max_length=256)] = None,
    tenant: Annotated[str | None, Query(min_length=1, max_length=63)] = None,
) -> VirtualizationSummaryView:
    _check_query_params(request, _SUMMARY_PARAMS)
    return _summary_view(
        service.asset_summary(
            g.principal,
            kind=kind,
            platform_id=platform_id,
            datacenter=datacenter,
            cluster=cluster,
            host=host,
            tenant=tenant,
        )
    )


@router.get(
    "/virtualization/tree",
    response_model=VirtualizationTreeView,
    summary="Hierarchical Assets tree (platform type -> platform -> datacenter -> cluster -> host)",
)
def get_virtualization_tree(
    request: Request,
    g: ViewDep,
    service: VirtualizationServiceDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
) -> VirtualizationTreeView:
    _check_query_params(request, _TREE_PARAMS)
    return _tree_view(
        service.asset_tree(
            g.principal,
            kind=kind,
            platform_id=platform_id,
            datacenter=datacenter,
        )
    )


@router.get(
    "/virtualization/hosts",
    response_model=HostList,
    summary="Paginated ESXi hosts across monitored platforms (platform administrators only)",
)
def list_virtualization_hosts(
    g: ViewDep,
    service: VirtualizationServiceDep,
    query: ListQueryDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    standalone: bool | None = None,
    connection_state: HostConnectionState | None = None,
    power_state: HostPowerState | None = None,
    maintenance_mode: bool | None = None,
    simulated: bool | None = None,
) -> HostList:
    items = service.list_hosts(
        g.principal,
        kind=kind,
        platform_id=platform_id,
        datacenter=datacenter,
        cluster=cluster,
        standalone=standalone,
        connection_state=connection_state,
        power_state=power_state,
        maintenance_mode=maintenance_mode,
        simulated=simulated,
    )
    views = [_host_item_view(i) for i in items]
    page = paginate(views, query, _HOSTS_SPEC)
    return HostList(items=list(page.items), **page.meta())


@router.get(
    "/virtualization/datastores",
    response_model=DatastoreList,
    summary="Paginated datastores across monitored platforms (platform administrators only)",
)
def list_virtualization_datastores(
    g: ViewDep,
    service: VirtualizationServiceDep,
    query: ListQueryDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    datastore_type: Annotated[str | None, Query(max_length=64)] = None,
    accessible: bool | None = None,
    simulated: bool | None = None,
) -> DatastoreList:
    items = service.list_datastores(
        g.principal,
        kind=kind,
        platform_id=platform_id,
        datacenter=datacenter,
        cluster=cluster,
        datastore_type=datastore_type,
        accessible=accessible,
        simulated=simulated,
    )
    views = [_datastore_item_view(i) for i in items]
    page = paginate(views, query, _DATASTORES_SPEC)
    return DatastoreList(items=list(page.items), **page.meta())


@router.get(
    "/virtualization/vms",
    response_model=VmList,
    summary="Paginated VMs with instance/tenant ownership and O(1) store-call budget (T76 c4, c5)",
)
def list_virtualization_vms(
    g: ViewDep,
    service: VirtualizationServiceDep,
    query: ListQueryDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    host: Annotated[str | None, Query(max_length=256)] = None,
    power_state: VmPowerState | None = None,
    tenant: Annotated[str | None, Query(min_length=1, max_length=63)] = None,
    instance_id: Annotated[str | None, Query(max_length=80)] = None,
    managed: bool | None = None,
    simulated: bool | None = None,
) -> VmList:
    rows = service.query_vm_rows(
        g.principal,
        kind=kind,
        platform_id=platform_id,
        datacenter=datacenter,
        cluster=cluster,
        host=host,
        power_state=power_state,
        tenant=tenant,
        instance_id=instance_id,
        managed=managed,
        simulated=simulated,
    )
    page = paginate(rows, query, _VMS_SPEC)
    return VmList(items=[_vm_row_view(r) for r in page.items], **page.meta())


@router.get(
    "/virtualization/utilization",
    response_model=UtilizationView,
    summary="Top-5 busiest CPU %, memory %, and datastore used % history series (T76 c2)",
)
def get_virtualization_utilization(
    request: Request,
    g: ViewDep,
    service: VirtualizationServiceDep,
    chart_range: Annotated[
        UtilizationRange,
        Query(alias="range", description="Time range: 1h, 24h, 7d, or 30d."),
    ] = UtilizationRange.TWENTY_FOUR_HOURS,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    host: Annotated[str | None, Query(max_length=256)] = None,
    level: UtilizationLevel = UtilizationLevel.AUTO,
) -> UtilizationView:
    _check_query_params(request, _UTILIZATION_PARAMS)
    return _utilization_view(
        service.utilization(
            g.principal,
            chart_range=chart_range,
            kind=kind,
            platform_id=platform_id,
            datacenter=datacenter,
            cluster=cluster,
            host=host,
            level=level,
        )
    )


@router.get(
    "/virtualization/issues",
    response_model=IssuesSummaryView,
    summary="Read-only rule-based potential issues with live Settings thresholds (T76 c3)",
)
def get_virtualization_issues(
    request: Request,
    g: ViewDep,
    service: VirtualizationServiceDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    host: Annotated[str | None, Query(max_length=256)] = None,
    code: IssueCode | None = None,
    severity: IssueSeverity | None = None,
) -> IssuesSummaryView:
    _check_query_params(request, _ISSUES_PARAMS)
    return _issues_report_view(
        service.issues(
            g.principal,
            kind=kind,
            platform_id=platform_id,
            datacenter=datacenter,
            cluster=cluster,
            host=host,
            code=code,
            severity=severity,
        )
    )


@router.get(
    "/virtualization/events",
    response_model=EventList,
    summary="Bounded triggered alarms and time-ordered, paged, text-screened events (T76 c7)",
)
def list_virtualization_events(
    g: ViewDep,
    service: VirtualizationServiceDep,
    query: ListQueryDep,
    kind: PlatformKind | None = None,
    platform_id: Annotated[str | None, Query(max_length=80)] = None,
    datacenter: Annotated[str | None, Query(max_length=256)] = None,
    cluster: Annotated[str | None, Query(max_length=256)] = None,
    host: Annotated[str | None, Query(max_length=256)] = None,
    level: EventLevel | None = None,
    entity_kind: Annotated[str | None, Query(max_length=64)] = None,
    simulated: bool | None = None,
) -> EventList:
    res = service.alarms_and_events(
        g.principal,
        kind=kind,
        platform_id=platform_id,
        datacenter=datacenter,
        cluster=cluster,
        host=host,
        level=None,
        entity_kind=entity_kind,
        simulated=simulated,
    )
    alarms = list(res.alarms)
    scoped_events = list(res.events)
    if query.q is not None:
        needle = query.q.lower()
        alarms = [
            a
            for a in alarms
            if any(
                needle in (t or "").lower()
                for t in (
                    a.name,
                    a.entity_name,
                    a.entity_kind,
                    a.platform_name,
                    a.severity.value,
                    a.alarm_key,
                )
            )
        ]
        scoped_events = [
            e
            for e in scoped_events
            if any(
                needle in (t or "").lower()
                for t in (
                    e.message,
                    e.entity_name,
                    e.entity_kind,
                    e.platform_name,
                    e.level.value,
                    e.event_id,
                )
            )
        ]
        counters = EventCounters(
            error=sum(1 for e in scoped_events if e.level is EventLevel.ERROR),
            warning=sum(1 for e in scoped_events if e.level is EventLevel.WARNING),
            info=sum(1 for e in scoped_events if e.level is EventLevel.INFO),
            total=len(scoped_events),
        )
    else:
        counters = res.counters

    candidate_events = (
        scoped_events if level is None else [e for e in scoped_events if e.level is level]
    )
    page = paginate(candidate_events, query, _EVENTS_SPEC)

    alarm_views = [_alarm_view(a) for a in alarms]
    alarm_counters = AlarmCountersView(
        error=sum(1 for a in alarm_views if a.severity is AlarmSeverity.ERROR),
        warning=sum(1 for a in alarm_views if a.severity is AlarmSeverity.WARNING),
        total=len(alarm_views),
    )

    return EventList(
        items=[_event_item_view(e) for e in page.items],
        counters=EventCountersView(
            error=counters.error,
            warning=counters.warning,
            info=counters.info,
            total=counters.total,
        ),
        alarms=alarm_views,
        alarm_counters=alarm_counters,
        **page.meta(),
    )


@router.get(
    "/virtualization/stream",
    summary="Virtualization poll stream as server-sent events (Last-Event-ID or `after`)",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
def stream_virtualization(
    request: Request,
    g: ViewDep,
    service: VirtualizationServiceDep,
    after: Annotated[int, Query(ge=0)] = 0,
    platform_id: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
    tenant: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=63,
            description="Platform administrators only: stream updates for a single tenant.",
        ),
    ] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Deliver one SSE event per completed poll visible to the caller, then close cleanly."""
    _check_query_params(request, _STREAM_PARAMS)
    start = after
    if last_event_id is not None:
        if not last_event_id.isdigit() or len(last_event_id) > 12:
            raise DomainValidationError(
                "Last-Event-ID must be a sequence number",
                code="last_event_id_invalid",
            )
        start = max(start, int(last_event_id))
    events = service.stream_events(
        g.principal,
        after=start,
        platform_id=platform_id,
        tenant=tenant,
        limit=1000,
    )

    def frames() -> Iterator[str]:
        yield "retry: 2000\n\n"
        for event in events:
            data = json.dumps(
                _stream_event_view(event).model_dump(mode="json"),
                separators=(",", ":"),
            )
            yield f"id: {event.seq}\nevent: {event.kind}\ndata: {data}\n\n"

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
