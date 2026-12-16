"""Core IPAM unit tests: store parity (memory + sqlite), subnetting/planning, scanner,
conflict detection/resolution, tagging, and strict per-user IP range enforcement."""

from __future__ import annotations

import ipaddress
from pathlib import Path

import pytest

from cyberrange.audit import InMemoryAuditStore
from cyberrange.domain import (
    DEFAULT_EPOCH,
    ConflictError,
    DomainValidationError,
    FixedClock,
    Plane,
    PolicyDeniedError,
    SequentialIdFactory,
)
from cyberrange.ipam import (
    ConflictKind,
    ConflictResolutionAction,
    ConflictStatus,
    InMemoryIpamStore,
    IpAddressStatus,
    IpamService,
    MonitoredPlatformView,
    SqliteIpamStore,
    calculate_subnet,
    plan_subnet_split,
)
from cyberrange.providers.esxi import (
    MonitorHost,
    MonitorHostVmkNic,
    MonitorPlatformMetadata,
    MonitorPortGroup,
    MonitorSwitch,
    MonitorVm,
    MonitorVmNic,
    SwitchType,
    VlanMode,
    VmPowerState,
    VSphereMonitorSnapshot,
)


class _StubVirtSource:
    def __init__(self, views: list[MonitoredPlatformView]) -> None:
        self._views = views

    def list_platform_snapshots(
        self, *, platform_id: str | None = None
    ) -> tuple[MonitoredPlatformView, ...]:
        if platform_id is None:
            return tuple(self._views)
        return tuple(v for v in self._views if v.platform_id == platform_id)


@pytest.fixture(params=["memory", "sqlite"])
def ipam_svc(request: pytest.FixtureRequest, tmp_path: Path) -> IpamService:
    store = (
        SqliteIpamStore(tmp_path / "ipam.db") if request.param == "sqlite" else InMemoryIpamStore()
    )
    svc = IpamService(
        store=store,
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
        audit=InMemoryAuditStore(),
    )
    yield svc
    store.close()


def test_subnet_calculator_and_split_planner_detect_overlaps(ipam_svc: IpamService) -> None:
    calc = calculate_subnet("10.10.0.15/24")
    assert calc.cidr == "10.10.0.0/24"
    assert calc.network_address == "10.10.0.0"
    assert calc.broadcast_address == "10.10.0.255"
    assert calc.usable_hosts == 254
    assert calc.first_usable == "10.10.0.1"
    assert calc.last_usable == "10.10.0.254"

    ipam_svc.create_subnet(
        actor="admin",
        name="Taken Quarter",
        cidr="10.10.0.0/26",
        tenant="acme",
        tags=("team:red",),
    )
    _, blocks = ipam_svc.calculate_and_plan("10.10.0.0/24", split_prefix=26)
    assert len(blocks) == 4
    assert blocks[0].cidr == "10.10.0.0/26" and not blocks[0].available
    assert all(b.available for b in blocks[1:])

    # Huge split is bounded (fail closed against DoS)
    with pytest.raises(DomainValidationError) as exc:
        plan_subnet_split("10.0.0.0/8", 24)
    assert exc.value.code == "split_too_large"


def test_subnet_crud_tagging_splitting_and_user_range_non_overlap(ipam_svc: IpamService) -> None:
    parent = ipam_svc.create_subnet(
        actor="admin",
        name="Lab Supernet",
        cidr="10.10.0.0/22",
        tenant="acme",
        is_supernet=True,
        plane=Plane.LAB_DATA,
        tags=("env:lab",),
    )
    children = ipam_svc.split_subnet(
        parent.id, actor="admin", target_prefix=24, tags=("pool:auto",)
    )
    assert len(children) == 4
    assert all(c.parent_id == parent.id for c in children)
    assert all("env:lab" in c.tags and "pool:auto" in c.tags for c in children)

    # Assigning a range to alice auto-attaches user:alice tag
    alice_range = ipam_svc.update_subnet(
        children[0].id,
        actor="admin",
        assigned_user="usr_alice",
        tags=("team:red", "vlan:110"),
        vlan_id=110,
    )
    assert alice_range.assigned_user == "usr_alice"
    assert "user:usr_alice" in alice_range.tags
    assert "team:red" in alice_range.tags

    # Overlapping user range for bob is refused (fail closed)
    with pytest.raises(ConflictError) as exc:
        ipam_svc.create_subnet(
            actor="admin",
            name="Bob Overlap",
            cidr="10.10.0.0/25",
            tenant="acme",
            plane=Plane.LAB_DATA,
            assigned_user="usr_bob",
        )
    assert exc.value.code == "user_range_overlap"

    # Secret-like tags are refused (Invariants 8 & 13)
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ipam_svc.create_subnet(
            actor="admin",
            name="Secret Tag",
            cidr="10.10.50.0/24",
            tags=("secret://vault/pass",),
        )


def test_virtualization_scanner_discovers_assets_conflicts_and_resolves(
    ipam_svc: IpamService,
) -> None:
    now = DEFAULT_EPOCH
    # Assign 10.10.10.0/24 to alice so unmanaged VM intrusion is caught!
    ipam_svc.create_subnet(
        actor="admin",
        name="Alice Lab Range",
        cidr="10.10.10.0/24",
        tenant="acme",
        site="lab-east",
        platform_id="vpl_000001",
        plane=Plane.LAB_DATA,
        vlan_id=110,
        switch_name="vds-range",
        portgroup_name="pg-alice-110",
        assigned_user="usr_alice",
        tags=("team:red",),
    )

    snap = VSphereMonitorSnapshot(
        platform=MonitorPlatformMetadata(
            endpoint="vc.lab.internal",
            product_version="8.0.2",
            polled_at=now,
            simulated=True,
        ),
        datacenters=("dc-east",),
        hosts=(
            MonitorHost(
                name="esx-01.lab.internal",
                datacenter="dc-east",
                vmknics=(
                    MonitorHostVmkNic(
                        device="vmk0",
                        mac_address="00:50:56:a1:00:01",
                        ip_address="10.20.0.11",
                        prefix_length=24,
                        portgroup="Management Network",
                        switch_name="vSwitch0",
                        vlan_id=10,
                        services=("management",),
                    ),
                ),
            ),
        ),
        switches=(
            MonitorSwitch(
                name="vSwitch0",
                datacenter="dc-east",
                switch_type=SwitchType.STANDARD,
                uplinks=("vmnic0",),
                hosts=("esx-01.lab.internal",),
                portgroup_count=1,
            ),
            MonitorSwitch(
                name="vds-range",
                datacenter="dc-east",
                switch_type=SwitchType.DISTRIBUTED,
                uplinks=("vmnic2", "vmnic3"),
                hosts=("esx-01.lab.internal",),
                portgroup_count=1,
                connected_vms=2,
                vlan_ranges=("100-199",),
            ),
        ),
        portgroups=(
            MonitorPortGroup(
                name="Management Network",
                datacenter="dc-east",
                switch_name="vSwitch0",
                switch_type=SwitchType.STANDARD,
                vlan_id=10,
                vlan_mode=VlanMode.ACCESS,
                subnet_cidr="10.20.0.0/24",
            ),
            MonitorPortGroup(
                name="pg-alice-110",
                datacenter="dc-east",
                switch_name="vds-range",
                switch_type=SwitchType.DISTRIBUTED,
                vlan_id=110,
                vlan_mode=VlanMode.ACCESS,
                subnet_cidr="10.10.10.0/24",
                connected_vms=2,
            ),
        ),
        vms=(
            # Two VMs claiming 10.10.10.20 (duplicate IP + unmanaged VM on alice's range)
            MonitorVm(
                moid="vm-1",
                name="alice-ws-1",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-east/vm/cyber-range/res_000001",
                datacenter="dc-east",
                host="esx-01.lab.internal",
                reservation_id="res_000001",
                nics=(
                    MonitorVmNic(
                        label="Network adapter 1",
                        mac_address="00:50:56:c0:01:01",
                        ip_addresses=("10.10.10.20",),
                        portgroup="pg-alice-110",
                        switch_name="vds-range",
                        vlan_id=110,
                    ),
                ),
            ),
            MonitorVm(
                moid="vm-rogue",
                name="rogue-unmanaged-vm",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-east/vm/unmanaged",
                datacenter="dc-east",
                host="esx-01.lab.internal",
                nics=(
                    MonitorVmNic(
                        label="Network adapter 1",
                        mac_address="00:50:56:de:ad:01",
                        ip_addresses=("10.10.10.20",),
                        portgroup="pg-alice-110",
                        switch_name="vds-range",
                        vlan_id=110,
                    ),
                ),
            ),
        ),
    )

    ipam_svc.attach_virtualization(
        _StubVirtSource(
            [
                MonitoredPlatformView(
                    platform_id="vpl_000001",
                    platform_name="Lab East vCenter",
                    simulated=True,
                    linked_site="lab-east",
                    snapshot=snap,
                )
            ]
        )
    )

    run = ipam_svc.scan_virtualization(actor="admin")
    assert run.platforms_scanned == 1
    assert run.subnets_discovered == 1  # auto-discovered 10.20.0.0/24 Management Network
    assert run.ips_scanned == 2  # 10.20.0.11 + 10.10.10.20
    assert run.conflicts_detected >= 2  # duplicate_ip + unmanaged_on_reserved

    # Virtual network inventory aggregates vSwitch, dSwitch, PortGroups, VLANs
    vnets = ipam_svc.list_virtual_networks()
    assert vnets.standard_switch_count == 1
    assert vnets.distributed_switch_count == 1
    assert vnets.portgroup_count == 2
    assert {v.vlan_id for v in vnets.vlans} == {10, 110}

    # Find IP Address works by IP, MAC, asset name, VLAN, and tag
    found_host = ipam_svc.search_addresses(q="10.20.0.11")
    assert len(found_host) == 1 and found_host[0].asset_kind == "host_vmk"
    found_by_tag = ipam_svc.search_addresses(tag="team:red")
    assert len(found_by_tag) == 1 and found_by_tag[0].ip == "10.10.10.20"
    assert found_by_tag[0].status is IpAddressStatus.CONFLICT

    # Resolve open conflicts
    open_conflicts = ipam_svc.list_conflicts(status=ConflictStatus.OPEN)
    kinds = {c.kind for c in open_conflicts}
    assert {ConflictKind.DUPLICATE_IP, ConflictKind.UNMANAGED_ON_RESERVED} <= kinds
    for c in open_conflicts:
        res = ipam_svc.resolve_conflict(
            c.id,
            actor="admin",
            action=ConflictResolutionAction.KEEP_PRIMARY,
            note="Isolated rogue VM",
        )
        assert res.status is ConflictStatus.RESOLVED


def test_strict_user_ip_range_resolution_fails_closed_when_unassigned_or_exhausted(
    ipam_svc: IpamService,
) -> None:
    pool_nets = [ipaddress.ip_network("10.10.0.0/16")]

    # Unassigned user fails closed with user_ip_range_required
    with pytest.raises(PolicyDeniedError) as req_exc:
        ipam_svc.resolve_subnet_for_user(
            tenant="acme",
            user="usr_unassigned",
            site="mock-1",
            plane=Plane.LAB_DATA,
            prefix_length=24,
            used_subnets=(),
            pool_networks=pool_nets,
        )
    assert req_exc.value.code == "user_ip_range_required"

    # Assign a tight /28 range to usr_carol
    ipam_svc.create_subnet(
        actor="admin",
        name="Carol Tight Range",
        cidr="10.10.99.0/28",
        tenant="acme",
        site="mock-1",
        plane=Plane.LAB_DATA,
        assigned_user="usr_carol",
        tags=("cohort:alpha",),
    )

    first = ipam_svc.resolve_subnet_for_user(
        tenant="acme",
        user="usr_carol",
        site="mock-1",
        plane=Plane.LAB_DATA,
        prefix_length=28,
        used_subnets=(),
        pool_networks=pool_nets,
        max_prefix_length=28,
    )
    assert str(first.subnet) == "10.10.99.0/28"
    assert "cohort:alpha" in first.user_range.tags

    # Second allocation from the exact same /28 fails closed with user_ip_range_exhausted
    with pytest.raises(ConflictError) as exh_exc:
        ipam_svc.resolve_subnet_for_user(
            tenant="acme",
            user="usr_carol",
            site="mock-1",
            plane=Plane.LAB_DATA,
            prefix_length=28,
            used_subnets=[first.subnet],
            pool_networks=pool_nets,
            max_prefix_length=28,
        )
    assert exh_exc.value.code == "user_ip_range_exhausted"
