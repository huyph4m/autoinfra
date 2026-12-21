"""Virtualization Networking & Core IPAM API routes.

Exposes SolarWinds-inspired Core IPAM & virtual network monitoring under ``/virtualization``:
* ``GET  /virtualization/networks`` — vSwitches, Distributed Switches, Port Groups, VLANs
* ``GET  /virtualization/ipam/summary`` — IPAM overview KPIs & top utilized subnets
* ``GET  /virtualization/ipam/subnets`` — list/filter subnets, supernets, and utilization
* ``POST /virtualization/ipam/subnets`` — create subnet, supernet, or user-assigned tagged IP range
* ``PATCH /virtualization/ipam/subnets/{subnet_id}`` — update tags, user assignment, VLAN/PG link
* ``DELETE /virtualization/ipam/subnets/{subnet_id}`` — delete unused subnet
* ``POST /virtualization/ipam/subnets/{subnet_id}/split`` — split subnet into planned child blocks
* ``POST /virtualization/ipam/calculator`` — CIDR subnet calculator & split overlap planner
* ``GET  /virtualization/ipam/addresses`` — IP Address Tracker & Find IP Address search
* ``PATCH /virtualization/ipam/addresses/{address_id}`` — tag/reserve/annotate tracked IP
* ``POST /virtualization/ipam/scan`` — read-only discovery & conflict scan across platforms
* ``GET  /virtualization/ipam/conflicts`` — list IP & subnet conflicts
* ``POST /virtualization/ipam/conflicts/{conflict_id}/resolve`` — resolve conflict
* ``GET  /virtualization/ipam/user-ranges`` — list per-user tagged IP ranges for provisioning
* ``POST /virtualization/ipam/user-ranges/auto-assign`` — auto-carve user ranges from site pools
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, authorizes
from cyberrange.domain import DomainValidationError, Plane
from cyberrange.ipam import (
    ConflictResolutionAction,
    ConflictStatus,
    IpAddressStatus,
    IpamAddress,
    IpamConflict,
    IpamScanRun,
    IpamService,
    IpamSubnet,
    IpamSummary,
    PlannedSplitBlock,
    SubnetCalculation,
    SubnetUtilization,
    SubnetWithUtilization,
    VirtualNetworksReport,
)
from cyberrange.policy.catalog import VIRTUALIZATION_MANAGE, VIRTUALIZATION_VIEW
from cyberrange.rbac import requires_permission
from cyberrange.virtualization import VirtualizationService

router = APIRouter(tags=["virtualization"])


def get_ipam_service(request: Request) -> IpamService:
    service = request.app.state.services.ipam
    assert isinstance(service, IpamService)
    return service


def get_virt_service(request: Request) -> VirtualizationService:
    state = request.app.state
    service = getattr(state, "virtualization_service", None) or state.services.virtualization
    assert isinstance(service, VirtualizationService)
    return service


IpamDep = Annotated[IpamService, Depends(get_ipam_service)]
VirtDep = Annotated[VirtualizationService, Depends(get_virt_service)]


@authorizes
def ipam_view_gate(g: GateDep, virt: VirtDep) -> Gate:
    """Caller holds ``virtualization.view`` (or ``virtualization.manage``)."""
    virt.require_view(g.principal)
    return g


@authorizes
def ipam_manage_gate(g: GateDep, virt: VirtDep) -> Gate:
    """Caller holds ``virtualization.manage`` (platform administrator)."""
    virt.require_manage(g.principal)
    return g


@authorizes
def user_ranges_gate(g: GateDep, virt: VirtDep) -> Gate:
    """Authenticated caller holding ``virtualization.view`` or ``range.view``."""
    try:
        virt.require_view(g.principal)
        return g
    except Exception:
        pass
    from cyberrange.policy import Action

    g.require(Action.RANGE_VIEW, resource_type="ipam_user_range")
    return g


requires_permission(ipam_view_gate, VIRTUALIZATION_VIEW)
requires_permission(ipam_manage_gate, VIRTUALIZATION_MANAGE)
requires_permission(user_ranges_gate, VIRTUALIZATION_VIEW)

ViewDep = Annotated[Gate, Depends(ipam_view_gate)]
ManageDep = Annotated[Gate, Depends(ipam_manage_gate)]
UserRangesDep = Annotated[Gate, Depends(user_ranges_gate)]


# ----------------------------------------------------------------------------- schemas


class VirtualSwitchView(m.View):
    platform_id: str
    platform_name: str
    simulated: bool
    datacenter: str
    name: str
    switch_type: str
    version: str
    mtu: int
    uplinks: list[str]
    hosts: list[str]
    portgroup_count: int
    connected_vms: int
    vlan_ranges: list[str]


class VirtualPortGroupView(m.View):
    platform_id: str
    platform_name: str
    simulated: bool
    datacenter: str
    name: str
    switch_name: str
    switch_type: str
    vlan_id: int | None
    vlan_range: str | None
    vlan_mode: str
    subnet_cidr: str | None
    subnet_id: str | None
    port_count: int
    connected_vms: int
    hosts: list[str]
    reservation_id: str | None
    tags: list[str]


class VlanSummaryView(m.View):
    vlan_id: int
    platform_ids: list[str]
    switches: list[str]
    portgroups: list[str]
    subnets: list[str]
    connected_vms: int
    tracked_ips: int
    tags: list[str]


class VirtualNetworksView(m.View):
    standard_switch_count: int
    distributed_switch_count: int
    portgroup_count: int
    vlan_count: int
    switches: list[VirtualSwitchView]
    portgroups: list[VirtualPortGroupView]
    vlans: list[VlanSummaryView]


class SubnetUtilizationView(m.View):
    usable_total: int
    used: int
    reserved: int
    transient: int
    conflict: int
    available: int
    utilization_percent: float
    threshold_status: str


class IpamSubnetView(m.View):
    id: str
    name: str
    cidr: str
    tenant: str | None
    parent_id: str | None
    is_supernet: bool
    site: str | None
    platform_id: str | None
    plane: str | None
    vlan_id: int | None
    switch_name: str | None
    portgroup_name: str | None
    gateway: str | None
    assigned_user: str | None
    tags: list[str]
    description: str
    auto_discovered: bool
    warn_threshold_percent: int
    critical_threshold_percent: int
    created_at: datetime
    updated_at: datetime
    created_by: str
    utilization: SubnetUtilizationView
    child_count: int


class IpamSubnetListView(m.View):
    items: list[IpamSubnetView]
    total: int


class CreateSubnetBody(m.StrictRequest):
    name: str = Field(min_length=1, max_length=120)
    cidr: str = Field(min_length=3, max_length=64)
    tenant: str | None = Field(default=None, max_length=64)
    parent_id: str | None = Field(default=None, max_length=64)
    is_supernet: bool = False
    site: str | None = Field(default=None, max_length=64)
    platform_id: str | None = Field(default=None, max_length=64)
    plane: Plane | None = None
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    switch_name: str | None = Field(default=None, max_length=128)
    portgroup_name: str | None = Field(default=None, max_length=128)
    gateway: str | None = Field(default=None, max_length=64)
    assigned_user: str | None = Field(default=None, max_length=128)
    tags: list[str] = Field(default_factory=list, max_length=32)
    description: str = Field(default="", max_length=400)
    warn_threshold_percent: int = Field(default=80, ge=1, le=99)
    critical_threshold_percent: int = Field(default=95, ge=2, le=100)


class UpdateSubnetBody(m.StrictRequest):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=400)
    tenant: str | None = Field(default=None, max_length=64)
    site: str | None = Field(default=None, max_length=64)
    platform_id: str | None = Field(default=None, max_length=64)
    plane: Plane | None = None
    vlan_id: int | None = Field(default=None, ge=0, le=4094)
    switch_name: str | None = Field(default=None, max_length=128)
    portgroup_name: str | None = Field(default=None, max_length=128)
    gateway: str | None = Field(default=None, max_length=64)
    assigned_user: str | None = Field(default=None, max_length=128)
    tags: list[str] | None = Field(default=None, max_length=32)
    warn_threshold_percent: int | None = Field(default=None, ge=1, le=99)
    critical_threshold_percent: int | None = Field(default=None, ge=2, le=100)


class SplitSubnetBody(m.StrictRequest):
    target_prefix: int = Field(ge=1, le=128)
    name_prefix: str | None = Field(default=None, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=32)


class CalculatorBody(m.StrictRequest):
    cidr: str = Field(min_length=3, max_length=64)
    split_prefix: int | None = Field(default=None, ge=1, le=128)


class SubnetCalculationView(m.View):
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


class PlannedSplitBlockView(m.View):
    cidr: str
    usable_hosts: int
    first_usable: str
    last_usable: str
    overlapping_subnet_ids: list[str]
    available: bool


class CalculatorResultView(m.View):
    calculation: SubnetCalculationView
    planned_blocks: list[PlannedSplitBlockView]


class IpamAddressView(m.View):
    id: str
    ip: str
    subnet_id: str | None
    tenant: str | None
    status: str
    mac_address: str | None
    hostname: str | None
    asset_kind: str | None
    asset_id: str | None
    asset_name: str | None
    platform_id: str | None
    switch_name: str | None
    portgroup_name: str | None
    vlan_id: int | None
    reservation_id: str | None
    instance_id: str | None
    component_id: str | None
    assigned_user: str | None
    tags: list[str]
    description: str
    first_seen_at: datetime
    last_seen_at: datetime
    updated_at: datetime


class IpamAddressListView(m.View):
    items: list[IpamAddressView]
    total: int
    limit: int
    offset: int


class UpdateAddressBody(m.StrictRequest):
    status: IpAddressStatus | None = None
    hostname: str | None = Field(default=None, max_length=200)
    assigned_user: str | None = Field(default=None, max_length=128)
    tags: list[str] | None = Field(default=None, max_length=32)
    description: str | None = Field(default=None, max_length=400)


class ConflictClaimantView(m.View):
    asset_kind: str
    asset_id: str
    asset_name: str
    mac_address: str | None
    platform_id: str | None
    portgroup_name: str | None
    vlan_id: int | None
    reservation_id: str | None
    assigned_user: str | None


class IpamConflictView(m.View):
    id: str
    ip: str
    subnet_id: str | None
    platform_id: str | None
    tenant: str | None
    kind: str
    severity: str
    status: str
    claimants: list[ConflictClaimantView]
    detail: str
    resolution_action: str | None
    resolution_note: str | None
    resolved_by: str | None
    resolved_at: datetime | None
    detected_at: datetime


class IpamConflictListView(m.View):
    items: list[IpamConflictView]
    total: int


class ResolveConflictBody(m.StrictRequest):
    action: ConflictResolutionAction
    note: str = Field(default="", max_length=400)


class ScanBody(m.StrictRequest):
    platform_id: str | None = Field(default=None, max_length=64)


class IpamScanRunView(m.View):
    id: str
    platform_id: str | None
    actor: str
    started_at: datetime
    completed_at: datetime
    platforms_scanned: int
    subnets_discovered: int
    ips_scanned: int
    ips_used: int
    ips_reserved: int
    ips_transient: int
    conflicts_detected: int


class IpamSummaryView(m.View):
    total_subnets: int
    supernet_count: int
    user_range_count: int
    tracked_ips: int
    used_ips: int
    reserved_ips: int
    transient_ips: int
    conflict_ips: int
    open_conflicts: int
    switches: int
    dswitches: int
    portgroups: int
    vlans: int
    last_scan: IpamScanRunView | None
    top_utilized: list[IpamSubnetView]


class AutoAssignUserRangeBody(m.StrictRequest):
    user: str = Field(min_length=1, max_length=128)
    tenant: str = Field(min_length=1, max_length=64)
    site: str | None = Field(default=None, max_length=64)
    tags: list[str] = Field(default_factory=list, max_length=32)


# ----------------------------------------------------------------------------- mappers


def _util_view(u: SubnetUtilization) -> SubnetUtilizationView:
    return SubnetUtilizationView(
        usable_total=u.usable_total,
        used=u.used,
        reserved=u.reserved,
        transient=u.transient,
        conflict=u.conflict,
        available=u.available,
        utilization_percent=u.utilization_percent,
        threshold_status=u.threshold_status,
    )


def _subnet_view(item: SubnetWithUtilization) -> IpamSubnetView:
    s: IpamSubnet = item.subnet
    return IpamSubnetView(
        id=s.id,
        name=s.name,
        cidr=s.cidr,
        tenant=s.tenant,
        parent_id=s.parent_id,
        is_supernet=s.is_supernet,
        site=s.site,
        platform_id=s.platform_id,
        plane=s.plane.value if s.plane is not None else None,
        vlan_id=s.vlan_id,
        switch_name=s.switch_name,
        portgroup_name=s.portgroup_name,
        gateway=s.gateway,
        assigned_user=s.assigned_user,
        tags=list(s.tags),
        description=s.description,
        auto_discovered=s.auto_discovered,
        warn_threshold_percent=s.warn_threshold_percent,
        critical_threshold_percent=s.critical_threshold_percent,
        created_at=s.created_at,
        updated_at=s.updated_at,
        created_by=s.created_by,
        utilization=_util_view(item.utilization),
        child_count=item.child_count,
    )


def _address_view(a: IpamAddress) -> IpamAddressView:
    return IpamAddressView(
        id=a.id,
        ip=a.ip,
        subnet_id=a.subnet_id,
        tenant=a.tenant,
        status=a.status.value,
        mac_address=a.mac_address,
        hostname=a.hostname,
        asset_kind=a.asset_kind,
        asset_id=a.asset_id,
        asset_name=a.asset_name,
        platform_id=a.platform_id,
        switch_name=a.switch_name,
        portgroup_name=a.portgroup_name,
        vlan_id=a.vlan_id,
        reservation_id=a.reservation_id,
        instance_id=a.instance_id,
        component_id=a.component_id,
        assigned_user=a.assigned_user,
        tags=list(a.tags),
        description=a.description,
        first_seen_at=a.first_seen_at,
        last_seen_at=a.last_seen_at,
        updated_at=a.updated_at,
    )


def _conflict_view(c: IpamConflict) -> IpamConflictView:
    return IpamConflictView(
        id=c.id,
        ip=c.ip,
        subnet_id=c.subnet_id,
        platform_id=c.platform_id,
        tenant=c.tenant,
        kind=c.kind.value,
        severity=c.severity,
        status=c.status.value,
        claimants=[
            ConflictClaimantView(
                asset_kind=cl.asset_kind,
                asset_id=cl.asset_id,
                asset_name=cl.asset_name,
                mac_address=cl.mac_address,
                platform_id=cl.platform_id,
                portgroup_name=cl.portgroup_name,
                vlan_id=cl.vlan_id,
                reservation_id=cl.reservation_id,
                assigned_user=cl.assigned_user,
            )
            for cl in c.claimants
        ],
        detail=c.detail,
        resolution_action=c.resolution_action.value if c.resolution_action else None,
        resolution_note=c.resolution_note,
        resolved_by=c.resolved_by,
        resolved_at=c.resolved_at,
        detected_at=c.detected_at,
    )


def _scan_view(r: IpamScanRun) -> IpamScanRunView:
    return IpamScanRunView(
        id=r.id,
        platform_id=r.platform_id,
        actor=r.actor,
        started_at=r.started_at,
        completed_at=r.completed_at,
        platforms_scanned=r.platforms_scanned,
        subnets_discovered=r.subnets_discovered,
        ips_scanned=r.ips_scanned,
        ips_used=r.ips_used,
        ips_reserved=r.ips_reserved,
        ips_transient=r.ips_transient,
        conflicts_detected=r.conflicts_detected,
    )


def _networks_view(rep: VirtualNetworksReport) -> VirtualNetworksView:
    return VirtualNetworksView(
        standard_switch_count=rep.standard_switch_count,
        distributed_switch_count=rep.distributed_switch_count,
        portgroup_count=rep.portgroup_count,
        vlan_count=rep.vlan_count,
        switches=[
            VirtualSwitchView(
                platform_id=s.platform_id,
                platform_name=s.platform_name,
                simulated=s.simulated,
                datacenter=s.datacenter,
                name=s.name,
                switch_type=s.switch_type,
                version=s.version,
                mtu=s.mtu,
                uplinks=list(s.uplinks),
                hosts=list(s.hosts),
                portgroup_count=s.portgroup_count,
                connected_vms=s.connected_vms,
                vlan_ranges=list(s.vlan_ranges),
            )
            for s in rep.switches
        ],
        portgroups=[
            VirtualPortGroupView(
                platform_id=pg.platform_id,
                platform_name=pg.platform_name,
                simulated=pg.simulated,
                datacenter=pg.datacenter,
                name=pg.name,
                switch_name=pg.switch_name,
                switch_type=pg.switch_type,
                vlan_id=pg.vlan_id,
                vlan_range=pg.vlan_range,
                vlan_mode=pg.vlan_mode,
                subnet_cidr=pg.subnet_cidr,
                subnet_id=pg.subnet_id,
                port_count=pg.port_count,
                connected_vms=pg.connected_vms,
                hosts=list(pg.hosts),
                reservation_id=pg.reservation_id,
                tags=list(pg.tags),
            )
            for pg in rep.portgroups
        ],
        vlans=[
            VlanSummaryView(
                vlan_id=v.vlan_id,
                platform_ids=list(v.platform_ids),
                switches=list(v.switches),
                portgroups=list(v.portgroups),
                subnets=list(v.subnets),
                connected_vms=v.connected_vms,
                tracked_ips=v.tracked_ips,
                tags=list(v.tags),
            )
            for v in rep.vlans
        ],
    )


def _is_admin(g: Gate, virt: VirtDep) -> bool:
    try:
        virt.require_manage(g.principal)
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------- routes


@router.get("/virtualization/networks", response_model=VirtualNetworksView)
def list_virtual_networks(
    g: ViewDep,
    ipam: IpamDep,
    virt: VirtDep,
    platform_id: str | None = Query(default=None),
    switch_type: str | None = Query(default=None),
    vlan_id: int | None = Query(default=None, ge=0, le=4094),
    q: str | None = Query(default=None, max_length=200),
) -> VirtualNetworksView:
    """List monitored vSwitches, Distributed Switches (dSwitches), Port Groups, and VLANs."""
    if not _is_admin(g, virt):
        # Platform infrastructure (switches, port groups, VLANs) is restricted to platform admins
        return _networks_view(VirtualNetworksReport())
    report = ipam.list_virtual_networks(
        platform_id=platform_id, switch_type=switch_type, vlan_id=vlan_id, q=q
    )
    return _networks_view(report)


@router.get("/virtualization/ipam/summary", response_model=IpamSummaryView)
def ipam_summary(
    g: ViewDep,
    ipam: IpamDep,
    virt: VirtDep,
    platform_id: str | None = Query(default=None),
    tenant: str | None = Query(default=None),
) -> IpamSummaryView:
    """SolarWinds-style IPAM overview KPIs, conflict count, and top utilized subnets."""
    is_admin = _is_admin(g, virt)
    scoped_tenant = tenant if is_admin else g.principal.tenant
    scoped_platform = platform_id if is_admin else None
    rep: IpamSummary = ipam.summary(platform_id=scoped_platform, tenant=scoped_tenant)
    return IpamSummaryView(
        total_subnets=rep.total_subnets,
        supernet_count=rep.supernet_count,
        user_range_count=rep.user_range_count,
        tracked_ips=rep.tracked_ips,
        used_ips=rep.used_ips,
        reserved_ips=rep.reserved_ips,
        transient_ips=rep.transient_ips,
        conflict_ips=rep.conflict_ips,
        open_conflicts=rep.open_conflicts,
        switches=rep.switches,
        dswitches=rep.dswitches,
        portgroups=rep.portgroups,
        vlans=rep.vlans,
        last_scan=_scan_view(rep.last_scan) if rep.last_scan else None,
        top_utilized=[_subnet_view(item) for item in rep.top_utilized],
    )


@router.get("/virtualization/ipam/subnets", response_model=IpamSubnetListView)
def list_ipam_subnets(
    g: ViewDep,
    ipam: IpamDep,
    virt: VirtDep,
    platform_id: str | None = Query(default=None),
    site: str | None = Query(default=None),
    tenant: str | None = Query(default=None),
    plane: Plane | None = Query(default=None),
    vlan_id: int | None = Query(default=None, ge=0, le=4094),
    assigned_user: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    user_ranges_only: bool = Query(default=False),
) -> IpamSubnetListView:
    """List IPAM supernets, subnets, and user-assigned tagged IP ranges with live utilization."""
    is_admin = _is_admin(g, virt)
    scoped_tenant = tenant if is_admin else g.principal.tenant
    items = ipam.list_subnets(
        tenant=scoped_tenant,
        platform_id=platform_id if is_admin else None,
        site=site,
        plane=plane,
        vlan_id=vlan_id,
        assigned_user=assigned_user,
        tag=tag,
        q=q,
        user_ranges_only=user_ranges_only if is_admin else True,
    )
    return IpamSubnetListView(items=[_subnet_view(i) for i in items], total=len(items))


@router.post("/virtualization/ipam/subnets", response_model=IpamSubnetView, status_code=201)
def create_ipam_subnet(
    body: CreateSubnetBody,
    g: ManageDep,
    ipam: IpamDep,
) -> IpamSubnetView:
    """Create a managed subnet, supernet, or user-assigned tagged IP range."""
    created = ipam.create_subnet(
        actor=g.principal.id,
        name=body.name,
        cidr=body.cidr,
        tenant=body.tenant,
        parent_id=body.parent_id,
        is_supernet=body.is_supernet,
        site=body.site,
        platform_id=body.platform_id,
        plane=body.plane,
        vlan_id=body.vlan_id,
        switch_name=body.switch_name,
        portgroup_name=body.portgroup_name,
        gateway=body.gateway,
        assigned_user=body.assigned_user,
        tags=body.tags,
        description=body.description,
        warn_threshold_percent=body.warn_threshold_percent,
        critical_threshold_percent=body.critical_threshold_percent,
    )
    return _subnet_view(ipam.get_subnet(created.id))


@router.patch("/virtualization/ipam/subnets/{subnet_id}", response_model=IpamSubnetView)
def update_ipam_subnet(
    subnet_id: str,
    body: UpdateSubnetBody,
    g: ManageDep,
    ipam: IpamDep,
) -> IpamSubnetView:
    """Update tags, assigned user, VLAN/portgroup binding, or thresholds on a subnet."""
    fields = body.model_fields_set
    kwargs: dict[str, Any] = {"actor": g.principal.id}
    for key in (
        "name",
        "description",
        "tenant",
        "site",
        "platform_id",
        "plane",
        "vlan_id",
        "switch_name",
        "portgroup_name",
        "gateway",
        "assigned_user",
        "tags",
        "warn_threshold_percent",
        "critical_threshold_percent",
    ):
        if key in fields:
            kwargs[key] = getattr(body, key)
    updated = ipam.update_subnet(subnet_id, **kwargs)
    return _subnet_view(ipam.get_subnet(updated.id))


@router.delete("/virtualization/ipam/subnets/{subnet_id}", status_code=204)
def delete_ipam_subnet(
    subnet_id: str,
    g: ManageDep,
    ipam: IpamDep,
) -> Response:
    """Delete an unused IPAM subnet or user IP range (refused if live allocations overlap)."""
    ipam.delete_subnet(subnet_id, actor=g.principal.id)
    return Response(status_code=204)


@router.post(
    "/virtualization/ipam/subnets/{subnet_id}/split",
    response_model=IpamSubnetListView,
    status_code=201,
)
def split_ipam_subnet(
    subnet_id: str,
    body: SplitSubnetBody,
    g: ManageDep,
    ipam: IpamDep,
) -> IpamSubnetListView:
    """Split a subnet/supernet into child blocks of ``target_prefix``."""
    children = ipam.split_subnet(
        subnet_id,
        actor=g.principal.id,
        target_prefix=body.target_prefix,
        name_prefix=body.name_prefix,
        tags=body.tags,
    )
    views = [_subnet_view(ipam.get_subnet(c.id)) for c in children]
    return IpamSubnetListView(items=views, total=len(views))


@router.post("/virtualization/ipam/calculator", response_model=CalculatorResultView)
def ipam_calculator(
    body: CalculatorBody,
    g: ViewDep,
    ipam: IpamDep,
) -> CalculatorResultView:
    """IP Subnetting & Planning calculator with live overlap checking."""
    _ = g
    calc: SubnetCalculation
    blocks: tuple[PlannedSplitBlock, ...]
    calc, blocks = ipam.calculate_and_plan(body.cidr, split_prefix=body.split_prefix)
    return CalculatorResultView(
        calculation=SubnetCalculationView(
            cidr=calc.cidr,
            version=calc.version,
            network_address=calc.network_address,
            broadcast_address=calc.broadcast_address,
            netmask=calc.netmask,
            hostmask=calc.hostmask,
            prefix_length=calc.prefix_length,
            total_addresses=calc.total_addresses,
            usable_hosts=calc.usable_hosts,
            first_usable=calc.first_usable,
            last_usable=calc.last_usable,
            is_private=calc.is_private,
        ),
        planned_blocks=[
            PlannedSplitBlockView(
                cidr=b.cidr,
                usable_hosts=b.usable_hosts,
                first_usable=b.first_usable,
                last_usable=b.last_usable,
                overlapping_subnet_ids=list(b.overlapping_subnet_ids),
                available=b.available,
            )
            for b in blocks
        ],
    )


@router.get("/virtualization/ipam/addresses", response_model=IpamAddressListView)
def list_ipam_addresses(
    g: ViewDep,
    ipam: IpamDep,
    virt: VirtDep,
    platform_id: str | None = Query(default=None),
    subnet_id: str | None = Query(default=None),
    status: IpAddressStatus | None = Query(default=None),
    vlan_id: int | None = Query(default=None, ge=0, le=4094),
    assigned_user: str | None = Query(default=None),
    tag: str | None = Query(default=None),
    reservation_id: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> IpamAddressListView:
    """IP Address Tracker & Find IP Address search across virtual assets and reservations."""
    is_admin = _is_admin(g, virt)
    all_rows = ipam.search_addresses(
        tenant=None if is_admin else g.principal.tenant,
        platform_id=platform_id if is_admin else None,
        subnet_id=subnet_id,
        status=status,
        vlan_id=vlan_id,
        assigned_user=assigned_user,
        tag=tag,
        reservation_id=reservation_id,
        q=q,
    )
    page = all_rows[offset : offset + limit]
    return IpamAddressListView(
        items=[_address_view(a) for a in page],
        total=len(all_rows),
        limit=limit,
        offset=offset,
    )


@router.patch("/virtualization/ipam/addresses/{address_id}", response_model=IpamAddressView)
def update_ipam_address(
    address_id: str,
    body: UpdateAddressBody,
    g: ManageDep,
    ipam: IpamDep,
) -> IpamAddressView:
    """Tag, reserve, or annotate a tracked IP address."""
    fields = body.model_fields_set
    kwargs: dict[str, Any] = {"actor": g.principal.id}
    for key in ("status", "hostname", "assigned_user", "tags", "description"):
        if key in fields:
            kwargs[key] = getattr(body, key)
    return _address_view(ipam.update_address(address_id, **kwargs))


@router.post("/virtualization/ipam/scan", response_model=IpamScanRunView)
def scan_ipam(
    g: ManageDep,
    ipam: IpamDep,
    body: ScanBody | None = None,
) -> IpamScanRunView:
    """Trigger a read-only IPAM discovery & conflict scan across monitored platforms."""
    target_platform = body.platform_id if body is not None else None
    run = ipam.scan_virtualization(actor=g.principal.id, platform_id=target_platform)
    return _scan_view(run)


@router.get("/virtualization/ipam/conflicts", response_model=IpamConflictListView)
def list_ipam_conflicts(
    g: ViewDep,
    ipam: IpamDep,
    virt: VirtDep,
    status: ConflictStatus | None = Query(default=None),
    platform_id: str | None = Query(default=None),
) -> IpamConflictListView:
    """List detected IP and subnet conflicts."""
    is_admin = _is_admin(g, virt)
    items = ipam.list_conflicts(
        status=status,
        platform_id=platform_id if is_admin else None,
        tenant=None if is_admin else g.principal.tenant,
    )
    return IpamConflictListView(items=[_conflict_view(c) for c in items], total=len(items))


@router.post(
    "/virtualization/ipam/conflicts/{conflict_id}/resolve",
    response_model=IpamConflictView,
)
def resolve_ipam_conflict(
    conflict_id: str,
    body: ResolveConflictBody,
    g: ManageDep,
    ipam: IpamDep,
) -> IpamConflictView:
    """Resolve or ignore an IPAM conflict with an audited resolution note."""
    resolved = ipam.resolve_conflict(
        conflict_id,
        actor=g.principal.id,
        action=body.action,
        note=body.note,
    )
    return _conflict_view(resolved)


@router.get("/virtualization/ipam/user-ranges", response_model=IpamSubnetListView)
def list_user_ip_ranges(
    g: UserRangesDep,
    ipam: IpamDep,
    virt: VirtDep,
    user: str | None = Query(default=None),
    tenant: str | None = Query(default=None),
    site: str | None = Query(default=None),
    plane: Plane | None = Query(default=None),
) -> IpamSubnetListView:
    """List tagged per-user IP ranges used during topology provisioning."""
    is_admin = _is_admin(g, virt)
    scoped_tenant = tenant if is_admin else g.principal.tenant
    items = ipam.list_subnets(
        tenant=scoped_tenant,
        site=site,
        plane=plane,
        assigned_user=user if is_admin else g.principal.id,
        user_ranges_only=True,
    )
    # Non-admin callers may have ranges assigned by login instead of user_id
    if not is_admin and not items:
        try:
            u_obj = g.s.identity.users.get_user(g.principal.id)
            items = ipam.list_subnets(
                tenant=scoped_tenant,
                site=site,
                plane=plane,
                assigned_user=u_obj.login,
                user_ranges_only=True,
            )
        except Exception:
            pass
    return IpamSubnetListView(items=[_subnet_view(i) for i in items], total=len(items))


@router.post(
    "/virtualization/ipam/user-ranges/auto-assign",
    response_model=IpamSubnetListView,
    status_code=201,
)
def auto_assign_user_ranges(
    body: AutoAssignUserRangeBody,
    g: ManageDep,
    ipam: IpamDep,
) -> IpamSubnetListView:
    """Auto-carve non-overlapping tagged IP ranges for a user from an inventory site's pools."""
    inv = g.s.inventory
    if body.site:
        sites = [s for s in inv.sites if s.name == body.site]
        if not sites:
            raise DomainValidationError(
                f"unknown inventory site {body.site!r}",
                code="site_not_found",
                details={"site": body.site},
            )
    else:
        sites = list(inv.sites)
    created: list[IpamSubnetView] = []
    for inv_site in sites:
        subs = ipam.assign_user_ranges_from_site(
            actor=g.principal.id,
            tenant=body.tenant,
            user=body.user,
            site=inv_site,
            tags=body.tags,
        )
        created.extend(_subnet_view(ipam.get_subnet(s.id)) for s in subs)
    return IpamSubnetListView(items=created, total=len(created))
