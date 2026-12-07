"""Operations dashboard routes (task T59; plan §12, §13; safety invariant 16).

* ``GET /dashboard`` - live summary across scenarios, instances, VPN connections, active users,
  integration health, per-tenant capacity and quota, viewer-permitted audit activity, and
  orphaned resources from the last reconciliation.
* ``GET /dashboard/stream`` - server-sent events (``text/event-stream``) delivering coalesced,
  viewer-scoped updates with ``Last-Event-ID`` / ``after`` resumption.

Tenant members see only their own tenant; platform administrators see all tenants and may pass
``?tenant=<name>`` to filter. Unknown query parameters fail closed with 422 ``unknown_parameter``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, authorizes
from cyberrange.dashboard import (
    DashboardEvent,
    DashboardService,
    DashboardSummary,
    ProvisionedVmsFigures,
    QuotaDimensions,
    VirtualizationCapacityFigures,
    VirtualizationWidgetStatus,
)
from cyberrange.domain import DomainValidationError, HealthStatus
from cyberrange.policy.catalog import DASHBOARD_VIEW
from cyberrange.rbac import requires_permission

router = APIRouter(tags=["dashboard"])

_SUMMARY_PARAMS = frozenset({"tenant", "include_inactive_vms"})
_STREAM_PARAMS = frozenset({"after", "tenant"})


def get_dashboard_service(request: Request) -> DashboardService:
    state = request.app.state
    service = getattr(state, "dashboard_service", None) or state.services.dashboard
    assert isinstance(service, DashboardService)
    return service


DashboardDep = Annotated[DashboardService, Depends(get_dashboard_service)]


@authorizes
def dashboard_gate(g: GateDep, service: DashboardDep) -> Gate:
    """Require ``dashboard.view`` (refused and audited with 403 otherwise)."""
    service.require_view(g.principal)
    return g


requires_permission(dashboard_gate, DASHBOARD_VIEW)
ViewDep = Annotated[Gate, Depends(dashboard_gate)]


def _check_query_params(request: Request, allowed: frozenset[str]) -> None:
    unknown = sorted(set(request.query_params) - allowed)
    if unknown:
        raise DomainValidationError(
            "unknown query parameter",
            code="unknown_parameter",
            details={"parameters": unknown},
        )


# ----------------------------------------------------------------------------- views


class ScopeView(m.View):
    mode: Literal["platform", "tenant"]
    tenant: str | None
    available_tenants: list[str]


class RecentScenarioView(m.View):
    id: str
    tenant: str
    title: str
    status: str
    owner: str
    updated_at: datetime


class ScenariosSummaryView(m.View):
    total: int
    by_status: dict[str, int]
    recently_changed_count: int
    recently_changed: list[RecentScenarioView]


class InstancesSummaryView(m.View):
    total: int = Field(description="Live (non-archived) instances visible to the caller.")
    archived: int
    running: int
    launching: int
    suspended: int
    failed: int
    expiring_within_24h: int
    by_state: dict[str, int]
    by_owner: dict[str, int]


class DashboardVpnSessionView(m.View):
    id: str
    tenant: str
    user: str
    instance_id: str
    reservation_id: str
    connected: bool
    connected_since: datetime | None
    last_seen: datetime | None
    expires_at: datetime


class VpnSummaryView(m.View):
    total: int
    connected: int
    gateway_readable: bool
    items: list[DashboardVpnSessionView]


class ActiveUserView(m.View):
    id: str
    login: str
    display_name: str
    tenants: list[str]
    last_activity_at: datetime
    last_sign_in_at: datetime | None


class ActiveUsersSummaryView(m.View):
    total: int
    window_seconds: int
    items: list[ActiveUserView]


class DashboardIntegrationView(m.View):
    id: str
    kind: str
    name: str
    connection_type: str | None
    tenant: str | None
    scope: str | None
    status: HealthStatus
    availability: str
    reason: str
    latency_ms: int
    last_checked_at: datetime | None
    maintenance: bool


class IntegrationsSummaryView(m.View):
    total: int
    healthy: int
    degraded: int
    down: int
    unknown: int
    in_maintenance: int
    by_status: dict[str, int]
    items: list[DashboardIntegrationView]


class QuotaDimensionsView(m.View):
    vcpu: int
    memory_mb: int
    storage_gb: int
    physical_duts: int
    generator_ports: int
    licenses: int
    access_grants: int


class TenantCapacityQuotaView(m.View):
    tenant: str
    held_reservations: int
    limit: QuotaDimensionsView | None
    used: QuotaDimensionsView
    active_now: QuotaDimensionsView
    remaining: QuotaDimensionsView | None


class SiteCapacityView(m.View):
    site: str
    provider: str
    capacity_vcpu: int
    capacity_memory_mb: int
    capacity_storage_gb: int
    used_vcpu: int
    used_memory_mb: int
    used_storage_gb: int
    free_vcpu: int
    free_memory_mb: int
    free_storage_gb: int


class CapacityQuotaSummaryView(m.View):
    tenants: list[TenantCapacityQuotaView]
    sites: list[SiteCapacityView]


class ActivityItemView(m.View):
    sequence: int
    id: str
    timestamp: datetime
    actor: str
    action: str
    subject_type: str
    subject_id: str
    tenant: str | None
    outcome: str
    correlation_id: str


class RecentActivitySummaryView(m.View):
    may_view: bool
    total: int
    items: list[ActivityItemView]


class OrphanedResourceView(m.View):
    site: str
    resource_id: str
    kind: str
    name: str
    reservation_id: str | None
    range_id: str | None
    tenant: str | None
    reconciled_at: datetime


class OrphanedResourcesSummaryView(m.View):
    total: int
    last_reconciled_at: datetime | None
    items: list[OrphanedResourceView]


class DashboardHostCapacityView(m.View):
    name: str
    cluster: str | None = None
    state: str
    connection_state: str
    power_state: str
    maintenance_mode: bool
    physical_cores: int
    cpu_usage_percent: float
    memory_usage_percent: float
    memory_total_mb: int
    memory_used_mb: int
    running_vms: int
    total_vms: int
    uptime_seconds: int | None = None


class DashboardPlatformCapacityView(m.View):
    platform_id: str
    name: str
    kind: str
    simulated: bool
    enabled: bool
    status: str
    has_data: bool
    linked_site: str | None = None
    last_poll_at: datetime | None = None
    last_good_poll_at: datetime | None = None
    last_error_code: str | None = None
    hosts_connected: int | None = None
    hosts_total: int | None = None
    physical_cores: int | None = None
    vms_running: int | None = None
    vms_total: int | None = None
    cpu_used_mhz: int | None = None
    cpu_capacity_mhz: int | None = None
    cpu_usage_percent: float | None = None
    memory_used_mb: int | None = None
    memory_capacity_mb: int | None = None
    memory_usage_percent: float | None = None
    storage_used_bytes: int | None = None
    storage_capacity_bytes: int | None = None
    storage_free_bytes: int | None = None
    storage_used_percent: float | None = None
    reserved_vcpu: int | None = None
    reserved_cpu_mhz: int | None = None
    reserved_memory_mb: int | None = None
    reserved_storage_gb: int | None = None
    reserved_storage_bytes: int | None = None
    hosts: list[DashboardHostCapacityView]


class VirtualizationCapacitySummaryView(m.View):
    status: VirtualizationWidgetStatus
    monitoring_enabled: bool
    has_platforms: bool
    has_data: bool
    platforms: list[DashboardPlatformCapacityView]


class DashboardProvisionedVmView(m.View):
    moid: str
    name: str
    power_state: str
    instance_id: str
    instance_title: str
    tenant: str | None = None
    platform_id: str
    platform_name: str
    platform_kind: str
    simulated: bool
    folder_path: str
    vcpu: int
    memory_mb: int
    storage_used_bytes: int
    storage_provisioned_bytes: int
    running_seconds: int | None = None
    powered_on_since: datetime | None = None


class ProvisionedVmsSummaryView(m.View):
    may_view: bool
    status: VirtualizationWidgetStatus
    monitoring_enabled: bool
    has_platforms: bool
    has_data: bool
    running: int | None = None
    powered_off: int | None = None
    suspended: int | None = None
    total: int | None = None
    counts_by_power_state: dict[str, int] | None = None
    running_vcpu: int | None = None
    running_memory_mb: int | None = None
    running_storage_used_bytes: int | None = None
    running_storage_provisioned_bytes: int | None = None
    items: list[DashboardProvisionedVmView]


class DashboardSummaryView(m.View):
    generated_at: datetime
    last_seq: int
    scope: ScopeView
    scenarios: ScenariosSummaryView
    instances: InstancesSummaryView
    vpn: VpnSummaryView
    active_users: ActiveUsersSummaryView
    integrations: IntegrationsSummaryView
    capacity_and_quota: CapacityQuotaSummaryView
    recent_activity: RecentActivitySummaryView
    orphaned_resources: OrphanedResourcesSummaryView
    virtualization_capacity: VirtualizationCapacitySummaryView | None = None
    provisioned_vms: ProvisionedVmsSummaryView


class DashboardEventView(m.View):
    seq: int
    at: datetime
    kind: str
    action: str
    subject_type: str
    subject_id: str
    tenant: str | None
    actor: str


def _dims_view(d: QuotaDimensions | None) -> QuotaDimensionsView | None:
    if d is None:
        return None
    return QuotaDimensionsView(
        vcpu=d.vcpu,
        memory_mb=d.memory_mb,
        storage_gb=d.storage_gb,
        physical_duts=d.physical_duts,
        generator_ports=d.generator_ports,
        licenses=d.licenses,
        access_grants=d.access_grants,
    )


def _virt_capacity_view(
    vc: VirtualizationCapacityFigures | None,
) -> VirtualizationCapacitySummaryView | None:
    if vc is None:
        return None
    return VirtualizationCapacitySummaryView(
        status=vc.status,
        monitoring_enabled=vc.monitoring_enabled,
        has_platforms=vc.has_platforms,
        has_data=vc.has_data,
        platforms=[
            DashboardPlatformCapacityView(
                platform_id=p.platform_id,
                name=p.name,
                kind=p.kind,
                simulated=p.simulated,
                enabled=p.enabled,
                status=p.status,
                has_data=p.has_data,
                linked_site=p.linked_site,
                last_poll_at=p.last_poll_at,
                last_good_poll_at=p.last_good_poll_at,
                last_error_code=p.last_error_code,
                hosts_connected=p.hosts_connected,
                hosts_total=p.hosts_total,
                physical_cores=p.physical_cores,
                vms_running=p.vms_running,
                vms_total=p.vms_total,
                cpu_used_mhz=p.cpu_used_mhz,
                cpu_capacity_mhz=p.cpu_capacity_mhz,
                cpu_usage_percent=p.cpu_usage_percent,
                memory_used_mb=p.memory_used_mb,
                memory_capacity_mb=p.memory_capacity_mb,
                memory_usage_percent=p.memory_usage_percent,
                storage_used_bytes=p.storage_used_bytes,
                storage_capacity_bytes=p.storage_capacity_bytes,
                storage_free_bytes=p.storage_free_bytes,
                storage_used_percent=p.storage_used_percent,
                reserved_vcpu=p.reserved_vcpu,
                reserved_cpu_mhz=p.reserved_cpu_mhz,
                reserved_memory_mb=p.reserved_memory_mb,
                reserved_storage_gb=p.reserved_storage_gb,
                reserved_storage_bytes=p.reserved_storage_bytes,
                hosts=[
                    DashboardHostCapacityView(
                        name=h.name,
                        cluster=h.cluster,
                        state=h.state,
                        connection_state=h.connection_state,
                        power_state=h.power_state,
                        maintenance_mode=h.maintenance_mode,
                        physical_cores=h.physical_cores,
                        cpu_usage_percent=h.cpu_usage_percent,
                        memory_usage_percent=h.memory_usage_percent,
                        memory_total_mb=h.memory_total_mb,
                        memory_used_mb=h.memory_used_mb,
                        running_vms=h.running_vms,
                        total_vms=h.total_vms,
                        uptime_seconds=h.uptime_seconds,
                    )
                    for h in p.hosts
                ],
            )
            for p in vc.platforms
        ],
    )


def _provisioned_vms_view(pv: ProvisionedVmsFigures) -> ProvisionedVmsSummaryView:
    return ProvisionedVmsSummaryView(
        may_view=pv.may_view,
        status=pv.status,
        monitoring_enabled=pv.monitoring_enabled,
        has_platforms=pv.has_platforms,
        has_data=pv.has_data,
        running=pv.running,
        powered_off=pv.powered_off,
        suspended=pv.suspended,
        total=pv.total,
        counts_by_power_state=(
            dict(pv.counts_by_power_state) if pv.counts_by_power_state is not None else None
        ),
        running_vcpu=pv.running_vcpu,
        running_memory_mb=pv.running_memory_mb,
        running_storage_used_bytes=pv.running_storage_used_bytes,
        running_storage_provisioned_bytes=pv.running_storage_provisioned_bytes,
        items=[
            DashboardProvisionedVmView(
                moid=v.moid,
                name=v.name,
                power_state=v.power_state,
                instance_id=v.instance_id,
                instance_title=v.instance_title,
                tenant=v.tenant,
                platform_id=v.platform_id,
                platform_name=v.platform_name,
                platform_kind=v.platform_kind,
                simulated=v.simulated,
                folder_path=v.folder_path,
                vcpu=v.vcpu,
                memory_mb=v.memory_mb,
                storage_used_bytes=v.storage_used_bytes,
                storage_provisioned_bytes=v.storage_provisioned_bytes,
                running_seconds=v.running_seconds,
                powered_on_since=v.powered_on_since,
            )
            for v in pv.items
        ],
    )


def _summary_view(s: DashboardSummary) -> DashboardSummaryView:
    return DashboardSummaryView(
        generated_at=s.generated_at,
        last_seq=s.last_seq,
        scope=ScopeView(
            mode=s.scope.mode,
            tenant=s.scope.tenant,
            available_tenants=list(s.scope.available_tenants),
        ),
        scenarios=ScenariosSummaryView(
            total=s.scenarios.total,
            by_status=dict(s.scenarios.by_status),
            recently_changed_count=s.scenarios.recently_changed_count,
            recently_changed=[
                RecentScenarioView(
                    id=item.id,
                    tenant=item.tenant,
                    title=item.title,
                    status=item.status,
                    owner=item.owner,
                    updated_at=item.updated_at,
                )
                for item in s.scenarios.recently_changed
            ],
        ),
        instances=InstancesSummaryView(
            total=s.instances.total,
            archived=s.instances.archived,
            running=s.instances.running,
            launching=s.instances.launching,
            suspended=s.instances.suspended,
            failed=s.instances.failed,
            expiring_within_24h=s.instances.expiring_within_24h,
            by_state=dict(s.instances.by_state),
            by_owner=dict(s.instances.by_owner),
        ),
        vpn=VpnSummaryView(
            total=s.vpn.total,
            connected=s.vpn.connected,
            gateway_readable=s.vpn.gateway_readable,
            items=[
                DashboardVpnSessionView(
                    id=v.id,
                    tenant=v.tenant,
                    user=v.user,
                    instance_id=v.instance_id,
                    reservation_id=v.reservation_id,
                    connected=v.connected,
                    connected_since=v.connected_since,
                    last_seen=v.last_seen,
                    expires_at=v.expires_at,
                )
                for v in s.vpn.items
            ],
        ),
        active_users=ActiveUsersSummaryView(
            total=s.active_users.total,
            window_seconds=s.active_users.window_seconds,
            items=[
                ActiveUserView(
                    id=u.id,
                    login=u.login,
                    display_name=u.display_name,
                    tenants=list(u.tenants),
                    last_activity_at=u.last_activity_at,
                    last_sign_in_at=u.last_sign_in_at,
                )
                for u in s.active_users.items
            ],
        ),
        integrations=IntegrationsSummaryView(
            total=s.integrations.total,
            healthy=s.integrations.healthy,
            degraded=s.integrations.degraded,
            down=s.integrations.down,
            unknown=s.integrations.unknown,
            in_maintenance=s.integrations.in_maintenance,
            by_status=dict(s.integrations.by_status),
            items=[
                DashboardIntegrationView(
                    id=i.id,
                    kind=i.kind,
                    name=i.name,
                    connection_type=i.connection_type,
                    tenant=i.tenant,
                    scope=i.scope,
                    status=i.status,
                    availability=i.availability,
                    reason=i.reason,
                    latency_ms=i.latency_ms,
                    last_checked_at=i.last_checked_at,
                    maintenance=i.maintenance,
                )
                for i in s.integrations.items
            ],
        ),
        capacity_and_quota=CapacityQuotaSummaryView(
            tenants=[
                TenantCapacityQuotaView(
                    tenant=t.tenant,
                    held_reservations=t.held_reservations,
                    limit=_dims_view(t.limit),
                    used=_dims_view(t.used),  # type: ignore[arg-type]
                    active_now=_dims_view(t.active_now),  # type: ignore[arg-type]
                    remaining=_dims_view(t.remaining),
                )
                for t in s.capacity_and_quota.tenants
            ],
            sites=[
                SiteCapacityView(
                    site=st.site,
                    provider=st.provider,
                    capacity_vcpu=st.capacity_vcpu,
                    capacity_memory_mb=st.capacity_memory_mb,
                    capacity_storage_gb=st.capacity_storage_gb,
                    used_vcpu=st.used_vcpu,
                    used_memory_mb=st.used_memory_mb,
                    used_storage_gb=st.used_storage_gb,
                    free_vcpu=st.free_vcpu,
                    free_memory_mb=st.free_memory_mb,
                    free_storage_gb=st.free_storage_gb,
                )
                for st in s.capacity_and_quota.sites
            ],
        ),
        recent_activity=RecentActivitySummaryView(
            may_view=s.recent_activity.may_view,
            total=s.recent_activity.total,
            items=[
                ActivityItemView(
                    sequence=a.sequence,
                    id=a.id,
                    timestamp=a.timestamp,
                    actor=a.actor,
                    action=a.action,
                    subject_type=a.subject_type,
                    subject_id=a.subject_id,
                    tenant=a.tenant,
                    outcome=a.outcome.value,
                    correlation_id=a.correlation_id,
                )
                for a in s.recent_activity.items
            ],
        ),
        orphaned_resources=OrphanedResourcesSummaryView(
            total=s.orphaned_resources.total,
            last_reconciled_at=s.orphaned_resources.last_reconciled_at,
            items=[
                OrphanedResourceView(
                    site=o.site,
                    resource_id=o.resource_id,
                    kind=o.kind,
                    name=o.name,
                    reservation_id=o.reservation_id,
                    range_id=o.range_id,
                    tenant=o.tenant,
                    reconciled_at=o.reconciled_at,
                )
                for o in s.orphaned_resources.items
            ],
        ),
        virtualization_capacity=_virt_capacity_view(s.virtualization_capacity),
        provisioned_vms=_provisioned_vms_view(s.provisioned_vms),
    )


def _event_view(e: DashboardEvent) -> DashboardEventView:
    return DashboardEventView(
        seq=e.seq,
        at=e.at,
        kind=e.kind,
        action=e.action,
        subject_type=e.subject_type,
        subject_id=e.subject_id,
        tenant=e.tenant,
        actor=e.actor,
    )


# ---------------------------------------------------------------------------- routes


@router.get(
    "/dashboard",
    response_model=DashboardSummaryView,
    summary="Live operations dashboard summary (tenant-scoped; platform admins see all or filter)",
)
def get_dashboard_summary(
    request: Request,
    g: ViewDep,
    service: DashboardDep,
    tenant: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=63,
            description="Platform administrators only: filter figures to a single tenant.",
        ),
    ] = None,
    include_inactive_vms: Annotated[
        bool,
        Query(
            description=(
                "Include powered-off and suspended provisioned VMs alongside running VMs."
            ),
        ),
    ] = True,
) -> DashboardSummaryView:
    _check_query_params(request, _SUMMARY_PARAMS)
    return _summary_view(
        service.summary(
            g.principal,
            tenant=tenant,
            include_inactive_vms=include_inactive_vms,
        )
    )


@router.get(
    "/dashboard/stream",
    summary="Dashboard change stream as server-sent events (resume with Last-Event-ID or `after`)",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
def stream_dashboard(
    request: Request,
    g: ViewDep,
    service: DashboardDep,
    after: Annotated[int, Query(ge=0)] = 0,
    tenant: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=63,
            description="Platform administrators only: stream updates of a single tenant.",
        ),
    ] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Delivers every coalesced change after the resume point, then ends; browsers reconnect via
    ``EventSource`` with ``Last-Event-ID`` (paced by ``retry: 2000``)."""
    _check_query_params(request, _STREAM_PARAMS)
    start = after
    if last_event_id is not None:
        if not last_event_id.isdigit() or len(last_event_id) > 12:
            raise DomainValidationError(
                "Last-Event-ID must be a sequence number", code="last_event_id_invalid"
            )
        start = max(start, int(last_event_id))
    events = service.events(g.principal, tenant=tenant, after=start, limit=1000)

    def frames() -> Iterator[str]:
        yield "retry: 2000\n\n"
        for event in events:
            data = json.dumps(_event_view(event).model_dump(mode="json"), separators=(",", ":"))
            yield f"id: {event.seq}\nevent: {event.kind}\ndata: {data}\n\n"

    return StreamingResponse(
        frames(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
