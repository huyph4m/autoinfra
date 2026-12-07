"""Virtualization platform setup and registry API routes (task T75; amendment A4.3, A4.4, A4.8).

Per decision D21, a monitored vCenter (or simulated hypervisor) is always called a
**virtualization platform**, never a "tenant".

Routes
    * ``GET /virtualization/platform-types`` — dynamic list of supported platform types (today
      ``vcenter``, decision D22; requires ``virtualization.view``).
    * ``GET /virtualization/platforms`` — paginated list of virtualization platforms (requires
      ``virtualization.view``; platform figures are returned to platform administrators only,
      while non-admin tenant callers receive an empty list per A4.4 / invariant 16).
    * ``POST /virtualization/probe`` — stateless read-only pre-creation connection probe for
      Step 2 of the Add-a-Virtualization-Platform wizard (requires ``virtualization.manage``).
    * ``POST /virtualization/platforms`` — register a monitor-only vCenter from a ``vcenter``
      connection, probing reachability (requires ``virtualization.manage``; audited).
    * ``PATCH /virtualization/platforms/{platform_id}`` — update name, linked inventory site,
      visibility, polling interval, metric groups, or explicit real-vCenter opt-in (audited).
    * ``POST /virtualization/platforms/{platform_id}/test`` — probe an existing platform and
      record ``last_probe`` (audited).
    * ``POST /virtualization/platforms/{platform_id}/enable`` — enable polling after verifying
      a passing probe (audited).
    * ``POST /virtualization/platforms/{platform_id}/disable`` — disable polling (audited).
    * ``POST /virtualization/platforms/{platform_id}/poll`` — run an immediate read-only poll
      and return what was discovered (audited).
    * ``DELETE /virtualization/platforms/{platform_id}`` — remove a monitor-only platform's own
      records, snapshot, and history without touching vCenter (audited).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, IdempotencyKeyDep, authorizes, run_idempotent
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.domain import HealthStatus
from cyberrange.policy.catalog import VIRTUALIZATION_MANAGE, VIRTUALIZATION_VIEW
from cyberrange.rbac import requires_permission
from cyberrange.virtualization import (
    MAX_POLL_INTERVAL_SECONDS,
    MIN_POLL_INTERVAL_SECONDS,
    MetricGroups,
    PlatformKind,
    PlatformOverview,
    PlatformProbeOutcome,
    PlatformSource,
    PlatformStatus,
    PlatformTypeDescriptor,
    PlatformVisibility,
    PollCompletedEvent,
    VirtualizationPlatform,
    VirtualizationService,
)

router = APIRouter(tags=["virtualization"])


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


# ----------------------------------------------------------------------------- schemas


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


# ----------------------------------------------------------------------------- routes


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
