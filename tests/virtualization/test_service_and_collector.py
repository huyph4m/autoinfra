"""Unit and integration tests for VirtualizationService and VirtualizationCollector (T75 c1-c9)."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api import Services, Settings, build_services
from cyberrange.connections import ConnectionInUseError, ConnectionScope
from cyberrange.domain import (
    AuditOutcome,
    DomainValidationError,
    FixedClock,
    PlatformRole,
    Principal,
    PrincipalKind,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.instances import LaunchRequest
from cyberrange.inventory import sample_inventory_text
from cyberrange.providers.esxi import (
    MONITOR_AUTH_FAILED,
    MONITOR_PYVMOMI_UNAVAILABLE,
    MONITOR_TLS_FAILED,
    MONITOR_UNREACHABLE,
    AboutInfo,
    EventLevel,
    FakeVSphereMonitorReader,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorPlatformMetadata,
    MonitorVm,
    VmPowerState,
    VSphereMonitorError,
    VSphereMonitorSnapshot,
)
from cyberrange.rbac import RbacRoleSource, RbacService
from cyberrange.scenarios import Audience, Caller, Right, Sharing
from cyberrange.virtualization import (
    InventoryPlatformUndeletableError,
    PlatformKind,
    PlatformNotFoundError,
    PlatformProbeFailedError,
    PlatformSource,
    PlatformStatus,
    PlatformVisibility,
    PollCompletedEvent,
    PollInProgressError,
    RealVCenterOptInRequiredError,
    UnsupportedPlatformKindError,
    VirtualizationPermissionError,
    VirtualizationScopeError,
)

QUOTA = {
    "vcpu": 500,
    "memory_mb": 1_000_000,
    "storage_gb": 100_000,
    "physical_duts": 10,
    "generator_ports": 10,
    "licenses": 10,
    "access_grants": 10,
}

MARKER_SECRET = "MARKER-VC-SECRET-T75-99182-DO-NOT-LEAK"


def _platform_admin(tenant: str = "acme") -> Principal:
    return Principal(
        id="usr_admin01",
        tenant=tenant,
        kind=PrincipalKind.USER,
        roles=(PlatformRole.PLATFORM_ADMIN.value,),
        display_name="Platform Admin",
    )


def _tenant_operator(tenant: str = "acme", user_id: str = "usr_op01") -> Principal:
    return Principal(
        id=user_id,
        tenant=tenant,
        kind=PrincipalKind.USER,
        roles=(Role.RANGE_OPERATOR.value, Role.TRAINER.value, Role.TEMPLATE_OWNER.value),
        display_name=f"Operator {tenant}",
    )


def _tenant_admin(tenant: str = "acme", user_id: str = "usr_tadmin01") -> Principal:
    return Principal(
        id=user_id,
        tenant=tenant,
        kind=PrincipalKind.USER,
        roles=(Role.TENANT_ADMIN.value,),
        display_name=f"Tenant Admin {tenant}",
    )


def _trainee(tenant: str = "acme") -> Principal:
    return Principal(
        id="usr_trainee01",
        tenant=tenant,
        kind=PrincipalKind.USER,
        roles=(Role.TRAINEE.value,),
        display_name="Trainee",
    )


def _build_env(
    *,
    tmp_path: Path | None = None,
    inventory_file: Path | None = None,
    extra_env: dict[str, str] | None = None,
    sqlite: bool = False,
) -> tuple[Services, FixedClock]:
    clock = FixedClock()
    ids = SequentialIdFactory()
    environ = {
        "CR_SECRET_VCENTER_LAB_EAST_USERNAME": "svc-monitor@vsphere.local",
        "CR_SECRET_VCENTER_LAB_EAST_PASSWORD": MARKER_SECRET,
        "CR_SECRET_VCENTER_LAB_WEST_USERNAME": "svc-west@vsphere.local",
        "CR_SECRET_VCENTER_LAB_WEST_PASSWORD": "west-password-marker-771",
        **(extra_env or {}),
    }
    settings = Settings(
        storage="sqlite" if sqlite else "memory",
        data_dir=tmp_path if sqlite else None,
        inventory_file=inventory_file,
        tenant_quotas={"acme": QUOTA, "globex": QUOTA, "initech": QUOTA},
        job_executor="inline",
    )
    services = build_services(settings, clock=clock, ids=ids, environ=environ)
    return services, clock


def _launch_active_instance(
    services: Services,
    clock: FixedClock,
    operator: Principal,
    *,
    scenario_title: str,
    instance_title: str,
    template_id: str = "single-vm-sandbox",
) -> tuple[str, str, str]:
    """Create an approved scenario from ``template_id``, launch & provision it on mock site."""
    caller = Caller.of(operator)
    scn = services.scenarios.create_from_template(
        caller,
        template_id=template_id,
        title=scenario_title,
        sharing=Sharing(audience=Audience.TENANT, right=Right.USE),
    )
    services.scenarios.submit(caller, scn.id)
    services.scenarios.approve(caller, scn.id)

    now = clock.now()
    if not services.ipam.list_subnets(tenant=operator.tenant, assigned_user=operator.id):
        for inv_site in services.inventory.sites:
            services.ipam.assign_user_ranges_from_site(
                actor="test-bootstrap",
                tenant=operator.tenant,
                user=operator.id,
                site=inv_site,
            )
    ticket = services.instances.launch(
        operator,
        LaunchRequest(
            scenario_id=scn.id,
            window=TimeWindow(start=now, end=now + timedelta(hours=4)),
            title=instance_title,
        ),
    )
    prov = services.instances.run_launch(
        operator.tenant,
        ticket.instance.id,
        actor=operator.id,
    )
    assert prov.state.value == "active"
    return scn.id, ticket.instance.id, ticket.instance.reservation_id


def _create_vcenter_connection(
    services: Services,
    admin: Principal,
    *,
    name: str = "lab-east-conn",
    endpoint: str = "vcenter-east.lab.internal",
    credential: str = "secret://vcenter/lab/east",
    tls_verify: bool = True,
) -> str:
    conn = services.connections.create(
        admin,
        name=name,
        connection_type="vcenter",
        scope=ConnectionScope.PLATFORM,
        endpoint=endpoint,
        settings={"username": "svc-monitor@vsphere.local"},
        credential=credential,
        tls_verify=tls_verify,
    )
    return conn.id


# -- Criterion 1: Default mock site & fake ESXi site surface automatically -------------


def test_default_mock_and_fake_esxi_sites_surface_as_simulated_platforms(tmp_path: Path) -> None:
    # 1. Default deployment (shipped mock site, zero config)
    services, clock = _build_env()
    try:
        admin = _platform_admin()
        op = _tenant_operator("acme")
        platforms = services.virtualization.list_platforms(admin)
        assert len(platforms) == 1
        mock_p = platforms[0]
        assert mock_p.kind is PlatformKind.SIMULATED
        assert mock_p.source is PlatformSource.INVENTORY_SITE
        assert mock_p.simulated is True
        assert mock_p.status is PlatformStatus.NO_DATA
        assert mock_p.linked_site == services.inventory.sites[0].name

        # Launch an instance on the mock provider, then poll and verify hosts, capacity & VMs.
        scn_id, inst_id, res_id = _launch_active_instance(
            services,
            clock,
            op,
            scenario_title="Mock Range Scenario",
            instance_title="Mock Active Instance",
            template_id="trainee-sandbox",
        )
        clock.advance(45)
        event = services.virtualization.poll_platform(admin, mock_p.id)
        assert event.succeeded is True
        assert event.platform.status is PlatformStatus.OK
        assert event.platform.simulated is True
        assert event.snapshot_record is not None
        assert event.snapshot_record.snapshot.simulated is True

        overviews = services.virtualization.list_platform_overviews(admin)
        assert len(overviews) == 1
        ov = overviews[0]
        assert ov.has_data is True
        assert ov.platform.simulated is True
        assert ov.host_count >= 1
        assert ov.physical_cores == services.inventory.sites[0].capacity.vcpu
        assert ov.memory_capacity_mb == services.inventory.sites[0].capacity.memory_mb
        assert ov.running_vms >= 1
        assert ov.reserved_vcpu >= 1

        vms = services.virtualization.list_vms(admin)
        assert len(vms) >= 1
        assert all(v.platform_simulated is True for v in vms)
        owned = [v for v in vms if v.vm.reservation_id == res_id]
        assert len(owned) >= 1
        assert owned[0].managed is True
        assert owned[0].instance_id == inst_id
        assert owned[0].scenario_id == scn_id

        # Advance FixedClock -> next poll deterministically advances running_seconds.
        clock.advance(120)
        services.virtualization.poll_platform(admin, mock_p.id)
        vms_after = [
            v for v in services.virtualization.list_vms(admin) if v.vm.reservation_id == res_id
        ]
        assert vms_after[0].vm.running_seconds is not None
        assert vms_after[0].vm.running_seconds >= 120
    finally:
        services.close()

    # 2. ESXi inventory site backed by in-repo FakeVSphereClient is also labelled simulated.
    esxi_inv = tmp_path / "esxi-inv.yaml"
    esxi_inv.write_text(sample_inventory_text("esxi"), encoding="utf-8")
    esxi_services, _ = _build_env(inventory_file=esxi_inv)
    try:
        admin = _platform_admin()
        esxi_platforms = esxi_services.virtualization.list_platforms(admin)
        assert len(esxi_platforms) == 1
        ep = esxi_platforms[0]
        assert ep.kind is PlatformKind.VCENTER
        assert ep.source is PlatformSource.INVENTORY_SITE
        assert ep.simulated is True

        polled = esxi_services.virtualization.poll_platform(admin, ep.id)
        assert polled.succeeded is True
        assert polled.platform.simulated is True
        assert polled.snapshot_record is not None
        assert polled.snapshot_record.snapshot.simulated is True
        assert len(polled.snapshot_record.snapshot.hosts) >= 1
    finally:
        esxi_services.close()


# -- Criterion 2: Connection type check, probe on create, and enable gate --------------


def test_create_from_connection_validates_type_probes_and_gates_enable() -> None:
    services, _ = _build_env()
    try:
        admin = _platform_admin()

        # Non-vCenter connection is rejected with stable code.
        sim_conn = services.connections.create(
            admin,
            name="sim-conn",
            connection_type="simulated",
            scope=ConnectionScope.PLATFORM,
        )
        with pytest.raises(DomainValidationError) as type_err:
            services.virtualization.create_platform(
                admin,
                name="Wrong Conn Type",
                connection_id=sim_conn.id,
            )
        assert type_err.value.code == "invalid_platform_connection_type"

        # Unsupported platform kind via setup API is rejected (D22).
        vc_conn_ok = _create_vcenter_connection(services, admin)
        with pytest.raises(UnsupportedPlatformKindError) as kind_err:
            services.virtualization.create_platform(
                admin,
                name="Manual Simulated",
                connection_id=vc_conn_ok,
                kind=PlatformKind.SIMULATED,
            )
        assert kind_err.value.code == "unsupported_platform_kind"

        # Failed probe on create (auth failure) leaves platform disabled with stable reason.
        fail_endpoint = "vc-broken.lab.internal"
        broken_reader = FakeVSphereMonitorReader(endpoint=fail_endpoint)
        broken_reader.fail_connect(MONITOR_AUTH_FAILED)
        services.virtualization.readers.register_fake_reader(fail_endpoint, broken_reader)
        vc_conn_fail = _create_vcenter_connection(
            services,
            admin,
            name="broken-vc-conn",
            endpoint=fail_endpoint,
        )

        created_broken = services.virtualization.create_platform(
            admin,
            name="Broken vCenter",
            connection_id=vc_conn_fail,
        )
        assert created_broken.enabled is False
        assert created_broken.status is PlatformStatus.DISABLED
        assert created_broken.last_error_code == MONITOR_AUTH_FAILED
        assert created_broken.last_probe is not None and created_broken.last_probe.ok is False

        # Enabling while probe still fails is refused with PlatformProbeFailedError.
        with pytest.raises(PlatformProbeFailedError) as enable_err:
            services.virtualization.enable_platform(admin, created_broken.id)
        assert enable_err.value.code == "platform_probe_failed"
        assert enable_err.value.details["reason"] == MONITOR_AUTH_FAILED
        assert services.virtualization.get_platform(admin, created_broken.id).enabled is False

        # Fix connection reader, run test_platform, then enable_platform succeeds.
        broken_reader.fail_connect(None)
        probe_res = services.virtualization.test_platform(admin, created_broken.id)
        assert probe_res.ok is True and probe_res.reason == "ok"

        enabled = services.virtualization.enable_platform(admin, created_broken.id)
        assert enabled.enabled is True
        assert enabled.status is PlatformStatus.NO_DATA
        assert enabled.last_error_code is None

        # Connection referenced by a virtualization platform cannot be deleted.
        with pytest.raises(ConnectionInUseError) as in_use_err:
            services.connections.delete(admin, vc_conn_fail)
        assert any(
            u["kind"] == "virtualization_platform" and u["id"] == created_broken.id
            for u in in_use_err.value.details["used_by"]
        )
    finally:
        services.close()


# -- Criterion 3: Snapshot retention, stale after 2 missed polls, no real->fake fallback


class _StubRealMonitorReader:
    """Deterministic non-simulated reader standing in for PyVmomiMonitorReader (simulated=False)."""

    def __init__(self, *, clock: FixedClock, endpoint: str, fail_code: str | None = None) -> None:
        self._clock = clock
        self._endpoint = endpoint
        self.fail_code = fail_code
        self.calls: list[str] = []

    def connect(self) -> AboutInfo:
        self.calls.append("SmartConnect")
        if self.fail_code is not None:
            raise VSphereMonitorError("vCenter failure", code=self.fail_code)
        return AboutInfo(api_type="VirtualCenter", version="8.0.3", instance_uuid="real-vc-uuid")

    def disconnect(self) -> None:
        self.calls.append("Disconnect")

    def snapshot(self, *, timeout_seconds: float | None = None) -> VSphereMonitorSnapshot:
        del timeout_seconds
        self.calls.append("PropertyCollector.RetrievePropertiesEx")
        if self.fail_code is not None:
            raise VSphereMonitorError("vCenter snapshot failure", code=self.fail_code)
        now = self._clock.now()
        return VSphereMonitorSnapshot(
            platform=MonitorPlatformMetadata(
                endpoint=self._endpoint,
                api_type="VirtualCenter",
                product_version="8.0.3",
                product_name="VMware vCenter Server",
                instance_uuid="real-vc-uuid",
                polled_at=now,
                simulated=False,
            ),
            datacenters=("dc-prod",),
            clusters=(
                MonitorCluster(
                    name="prod-cluster",
                    datacenter="dc-prod",
                    host_count=1,
                    physical_cores=32,
                    cpu_capacity_mhz=76_800,
                    cpu_used_mhz=19_200,
                    cpu_usage_percent=25.0,
                    memory_capacity_mb=131_072,
                    memory_used_mb=32_768,
                    memory_usage_percent=25.0,
                ),
            ),
            hosts=(
                MonitorHost(
                    name="esx-prod-01.internal",
                    datacenter="dc-prod",
                    cluster="prod-cluster",
                    physical_cores=32,
                    logical_threads=64,
                    cpu_capacity_mhz=76_800,
                    cpu_used_mhz=19_200,
                    cpu_usage_percent=25.0,
                    memory_total_mb=131_072,
                    memory_used_mb=32_768,
                    memory_usage_percent=25.0,
                ),
            ),
        )


def test_poll_stores_snapshot_retains_on_failure_marks_stale_and_never_falls_back() -> None:
    services, clock = _build_env()
    try:
        admin = _platform_admin()
        endpoint = "vcenter-east.lab.internal"
        reader = FakeVSphereMonitorReader(
            endpoint=endpoint,
            clock=clock,
            datacenters=("dc-east",),
            hosts=(
                MonitorHost(
                    name="esx-01.lab.internal",
                    datacenter="dc-east",
                    physical_cores=16,
                    logical_threads=32,
                    cpu_capacity_mhz=38_400,
                    memory_total_mb=65_536,
                ),
            ),
            datastores=(
                MonitorDatastore(
                    name="ds-01",
                    datacenter="dc-east",
                    datastore_type="VMFS",
                    capacity_bytes=1024**4,
                    free_bytes=512 * 1024**3,
                    used_bytes=512 * 1024**3,
                    used_percent=50.0,
                ),
            ),
        )
        services.virtualization.readers.register_fake_reader(endpoint, reader)
        conn_id = _create_vcenter_connection(services, admin, endpoint=endpoint)
        platform = services.virtualization.create_platform(
            admin,
            name="East vCenter",
            connection_id=conn_id,
        )

        # Poll 1 succeeds -> stores snapshot, status == OK.
        t1 = clock.now()
        ev1 = services.virtualization.poll_platform(admin, platform.id)
        assert ev1.succeeded is True
        assert ev1.platform.status is PlatformStatus.OK
        assert ev1.platform.last_poll_at == t1
        assert ev1.platform.last_good_poll_at == t1
        assert ev1.platform.missed_polls == 0
        snap1 = services.virtualization.latest_snapshot(admin, platform.id)
        assert snap1 is not None and snap1.polled_at == t1

        # Poll 2 fails (1st missed poll) -> previous snapshot kept, status == UNREACHABLE.
        clock.advance(300)
        reader.fail_snapshot(MONITOR_UNREACHABLE)
        ev2 = services.virtualization.poll_platform(admin, platform.id)
        assert ev2.succeeded is False
        assert ev2.platform.missed_polls == 1
        assert ev2.platform.status is PlatformStatus.UNREACHABLE
        assert ev2.platform.last_error_code == MONITOR_UNREACHABLE
        assert ev2.platform.last_good_poll_at == t1
        assert services.virtualization.latest_snapshot(admin, platform.id) == snap1

        # Poll 3 fails (2nd missed poll in a row) -> status turns STALE, snapshot still kept!
        clock.advance(300)
        ev3 = services.virtualization.poll_platform(admin, platform.id)
        assert ev3.succeeded is False
        assert ev3.platform.missed_polls == 2
        assert ev3.platform.status is PlatformStatus.STALE
        assert ev3.platform.last_error_code == MONITOR_UNREACHABLE
        assert ev3.platform.last_good_poll_at == t1
        assert services.virtualization.latest_snapshot(admin, platform.id) == snap1

        # Poll 4 recovers -> status returns to OK, missed_polls reset to 0.
        clock.advance(300)
        reader.fail_snapshot(None)
        ev4 = services.virtualization.poll_platform(admin, platform.id)
        assert ev4.succeeded is True
        assert ev4.platform.status is PlatformStatus.OK
        assert ev4.platform.missed_polls == 0
        assert ev4.platform.last_error_code is None
        snap4 = services.virtualization.latest_snapshot(admin, platform.id)
        assert snap4 is not None and snap4.polled_at == clock.now()

        # Invariant 2: A platform configured for a real vCenter (simulated=False) NEVER falls back
        # to fake or simulated data even if a FakeVSphereMonitorReader is registered for its host!
        real_ep = "vcenter-real.corp.internal"
        services.virtualization.readers.register_fake_reader(
            real_ep, FakeVSphereMonitorReader(endpoint=real_ep, clock=clock)
        )
        real_conn_id = _create_vcenter_connection(
            services,
            admin,
            name="real-vc-conn",
            endpoint=real_ep,
            credential="secret://vcenter/lab/west",
        )
        real_platform = services.virtualization.create_platform(
            admin,
            name="Real Corp vCenter",
            connection_id=real_conn_id,
            real_vcenter_opted_in=True,
            confirm_endpoint=real_ep,
            simulated=False,
        )
        assert real_platform.simulated is False
        # Without pyVmomi or a reachable real vCenter, probe failed (no silent fake fallback!):
        assert real_platform.enabled is False
        assert real_platform.status is PlatformStatus.DISABLED
        assert real_platform.last_error_code in {
            MONITOR_PYVMOMI_UNAVAILABLE,
            MONITOR_UNREACHABLE,
            MONITOR_TLS_FAILED,
        }
        assert services.virtualization.latest_snapshot(admin, real_platform.id) is None
    finally:
        services.close()


# -- Criteria 4 & 5: Multi-tenant VM ownership mapping, visibility & O(1) store budget -


def test_multi_tenant_vm_ownership_mapping_visibility_and_store_budget() -> None:
    services, clock = _build_env()
    try:
        admin = _platform_admin("acme")
        op_acme = _tenant_operator("acme", "usr_op_acme")
        op_globex = _tenant_operator("globex", "usr_op_globex")
        tadmin_acme = _tenant_admin("acme")
        trainee_acme = _trainee("acme")

        # Launch one active instance in acme and one in globex.
        scn_acme, inst_acme, res_acme = _launch_active_instance(
            services,
            clock,
            op_acme,
            scenario_title="ACME WAF Scenario",
            instance_title="ACME WAF Instance",
        )
        _scn_globex, inst_globex, res_globex = _launch_active_instance(
            services,
            clock,
            op_globex,
            scenario_title="Globex SOC Scenario",
            instance_title="Globex SOC Instance",
        )

        # Register two vCenter platforms:
        # 1) shared_vc shared with acme ONLY (globex is not in shared_with)
        # 2) admin_only_vc restricted to platform_admins only
        shared_ep = "vc-shared.lab.internal"
        admin_ep = "vc-private.lab.internal"
        shared_reader = FakeVSphereMonitorReader(
            endpoint=shared_ep,
            clock=clock,
            datacenters=("dc-shared",),
            vms=(
                MonitorVm(
                    moid="vm-acme-1",
                    name="acme-waf-01",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-shared/vm/cyber-range/{res_acme}",
                    datacenter="dc-shared",
                    vcpu=4,
                    memory_mb=8192,
                    storage_provisioned_bytes=40 * 1024**3,
                    storage_used_bytes=20 * 1024**3,
                    powered_on_since=clock.now() - timedelta(minutes=30),
                    running_seconds=1800,
                    reservation_id=res_acme,
                ),
                MonitorVm(
                    moid="vm-globex-1",
                    name="globex-soc-01",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-shared/vm/cyber-range/{res_globex}",
                    datacenter="dc-shared",
                    vcpu=8,
                    memory_mb=16384,
                    storage_provisioned_bytes=80 * 1024**3,
                    storage_used_bytes=40 * 1024**3,
                    powered_on_since=clock.now() - timedelta(minutes=10),
                    running_seconds=600,
                    reservation_id=res_globex,
                ),
                MonitorVm(
                    moid="vm-unknown-res",
                    name="stale-tag-vm",
                    power_state=VmPowerState.POWERED_OFF,
                    folder_path="/dc-shared/vm/legacy",
                    datacenter="dc-shared",
                    vcpu=2,
                    memory_mb=4096,
                    reservation_id="res_999999",
                ),
                MonitorVm(
                    moid="vm-unmanaged-1",
                    name="infra-dns-01",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path="/dc-shared/vm/infrastructure",
                    datacenter="dc-shared",
                    vcpu=2,
                    memory_mb=4096,
                    reservation_id=None,
                ),
            ),
        )
        admin_reader = FakeVSphereMonitorReader(
            endpoint=admin_ep,
            clock=clock,
            datacenters=("dc-admin",),
            vms=(
                MonitorVm(
                    moid="vm-acme-private-vc",
                    name="acme-hidden-on-admin-vc",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-admin/vm/cyber-range/{res_acme}",
                    datacenter="dc-admin",
                    vcpu=2,
                    memory_mb=4096,
                    running_seconds=900,
                    reservation_id=res_acme,
                ),
            ),
        )
        services.virtualization.readers.register_fake_reader(shared_ep, shared_reader)
        services.virtualization.readers.register_fake_reader(admin_ep, admin_reader)

        c_shared = _create_vcenter_connection(
            services, admin, name="shared-conn", endpoint=shared_ep
        )
        c_admin = _create_vcenter_connection(
            services,
            admin,
            name="admin-conn",
            endpoint=admin_ep,
            credential="secret://vcenter/lab/west",
        )
        p_shared = services.virtualization.create_platform(
            admin,
            name="Shared vCenter",
            connection_id=c_shared,
            visibility=PlatformVisibility.SHARED,
            shared_with=("acme",),
        )
        p_admin = services.virtualization.create_platform(
            admin,
            name="Admin Only vCenter",
            connection_id=c_admin,
            visibility=PlatformVisibility.PLATFORM_ADMINS,
        )
        services.virtualization.poll_platform(admin, p_shared.id)
        services.virtualization.poll_platform(admin, p_admin.id)

        # Criterion 4: Platform administrator sees all VMs with exact ownership mapping.
        admin_shared_vms = {
            v.vm.moid: v for v in services.virtualization.list_vms(admin, platform_id=p_shared.id)
        }
        assert set(admin_shared_vms) == {
            "vm-acme-1",
            "vm-globex-1",
            "vm-unknown-res",
            "vm-unmanaged-1",
        }
        acme_vm = admin_shared_vms["vm-acme-1"]
        assert acme_vm.managed is True
        assert acme_vm.instance_id == inst_acme
        assert acme_vm.instance_title == "ACME WAF Instance"
        assert acme_vm.tenant == "acme"
        assert acme_vm.owner == op_acme.id
        assert acme_vm.scenario_id == scn_acme
        assert acme_vm.scenario_title == "ACME WAF Scenario"

        globex_vm = admin_shared_vms["vm-globex-1"]
        assert globex_vm.managed is True
        assert globex_vm.instance_id == inst_globex
        assert globex_vm.tenant == "globex"

        assert admin_shared_vms["vm-unknown-res"].managed is False
        assert admin_shared_vms["vm-unknown-res"].instance_id is None
        assert admin_shared_vms["vm-unmanaged-1"].managed is False
        assert admin_shared_vms["vm-unmanaged-1"].tenant is None

        # Platform administrator tenant filter scopes strictly to that tenant's provisioned VMs.
        admin_globex_only = services.virtualization.list_vms(admin, tenant="globex")
        assert all(v.managed and v.tenant == "globex" for v in admin_globex_only)
        assert "vm-globex-1" in {v.vm.moid for v in admin_globex_only}

        # Criterion 5: Caller without virtualization.view (trainee) is denied and audited.
        with pytest.raises(VirtualizationPermissionError):
            services.virtualization.list_vms(trainee_acme)

        # Custom role holding ONLY virtualization.view (no range.view or topology.view!) works too.
        assert isinstance(services.role_source, RbacRoleSource)
        rbac = RbacService(
            source=services.role_source,
            identity=services.identity,
            bundle=services.policy.bundle,
            clock=clock,
            ids=services.ids,
            audit=services.audit,
        )
        rbac.create_role(
            admin,
            role="acme.virt_viewer",
            description="Custom virtualization viewer",
            permissions=["virtualization.view"],
            platform=False,
        )
        custom_viewer = Principal(
            id="usr_custom_virt",
            tenant="acme",
            kind=PrincipalKind.USER,
            roles=("acme.virt_viewer",),
        )

        for tenant_caller in (op_acme, tadmin_acme, custom_viewer):
            # Zero platform, snapshot, or host/datastore/capacity figures!
            assert services.virtualization.list_platforms(tenant_caller) == ()
            assert services.virtualization.list_snapshots(tenant_caller) == {}
            assert services.virtualization.list_platform_overviews(tenant_caller) == ()
            with pytest.raises(PlatformNotFoundError):
                services.virtualization.get_platform(tenant_caller, p_shared.id)
            with pytest.raises(PlatformNotFoundError):
                services.virtualization.latest_snapshot(tenant_caller, p_shared.id)

            # Sees ONLY acme's provisioned VM on platforms shared with acme (never globex's VM,
            # never unmanaged VMs, and never VMs on p_admin which is platform_admins only!).
            caller_vms = services.virtualization.list_vms(tenant_caller, include_unmanaged=True)
            assert [v.vm.moid for v in caller_vms] == ["vm-acme-1"]
            assert all(v.managed and v.tenant == "acme" for v in caller_vms)

            summary = services.virtualization.provisioned_vms_summary(tenant_caller)
            assert summary.running_count == 1
            assert [v.vm.moid for v in summary.vms] == ["vm-acme-1"]

            # Passing another tenant's filter is rejected with 403 tenant_scope_violation.
            with pytest.raises(VirtualizationScopeError) as scope_err:
                services.virtualization.list_vms(tenant_caller, tenant="globex")
            assert scope_err.value.code == "tenant_scope_violation"

        # Globex operator sees zero VMs from p_shared because p_shared is shared only with acme.
        assert services.virtualization.list_vms(op_globex, platform_id=p_shared.id) == ()

        # Verify O(1) store-call budget even with 500 VMs planted in the snapshot!
        for i in range(500):
            shared_reader.plant_vm(
                MonitorVm(
                    moid=f"vm-bulk-{i:04d}",
                    name=f"bulk-vm-{i:04d}",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-shared/vm/cyber-range/{res_acme}",
                    datacenter="dc-shared",
                    vcpu=2,
                    memory_mb=2048,
                    running_seconds=i,
                    reservation_id=res_acme if i % 2 == 0 else None,
                )
            )
        services.virtualization.poll_platform(admin, p_shared.id)

        store_calls = 0
        orig_list_platforms = services.virtualization.store.list_all
        orig_list_snaps = services.virtualization.snapshots.list_all

        def counted_platforms() -> Any:
            nonlocal store_calls
            store_calls += 1
            return orig_list_platforms()

        def counted_snaps() -> Any:
            nonlocal store_calls
            store_calls += 1
            return orig_list_snaps()

        services.virtualization.store.list_all = counted_platforms  # type: ignore[method-assign]
        services.virtualization.snapshots.list_all = counted_snaps  # type: ignore[method-assign]

        bulk_vms = services.virtualization.list_vms(admin, platform_id=p_shared.id)
        assert len(bulk_vms) == 504
        assert store_calls == 2
    finally:
        services.close()


# -- Criterion 6: Real vCenter explicit platform-administrator opt-in ------------------


def test_real_vcenter_requires_explicit_platform_admin_opt_in() -> None:
    services, clock = _build_env()
    try:
        admin = _platform_admin()
        real_ep = "vc-real-optin.corp.internal"
        stub = _StubRealMonitorReader(clock=clock, endpoint=real_ep)
        services.virtualization.readers._real_reader_factory = lambda **_: stub

        conn_id = _create_vcenter_connection(services, admin, name="optin-conn", endpoint=real_ep)

        # Created without opt-in -> status == NOT_OPTED_IN, enabled == False, 0 reader calls!
        platform = services.virtualization.create_platform(
            admin,
            name="Opt-In Guarded vCenter",
            connection_id=conn_id,
            real_vcenter_opted_in=False,
            simulated=False,
        )
        assert platform.simulated is False
        assert platform.real_vcenter_opted_in is False
        assert platform.enabled is False
        assert platform.status is PlatformStatus.NOT_OPTED_IN
        assert stub.calls == []

        # Collector skips it; test, enable, and poll all refuse with real_vcenter_not_opted_in.
        services.platform_settings.set_setting(admin, "virtualization_monitor", True)
        report = services.virtualization_collector.tick()
        assert platform.id not in report.polled and platform.id not in report.failed
        assert stub.calls == []

        for op_fn in (
            lambda: services.virtualization.test_platform(admin, platform.id),
            lambda: services.virtualization.enable_platform(admin, platform.id),
            lambda: services.virtualization.poll_platform(admin, platform.id),
        ):
            with pytest.raises(RealVCenterOptInRequiredError) as err:
                op_fn()
            assert err.value.code == "real_vcenter_not_opted_in"
        assert stub.calls == []

        # Wrong confirmation endpoint is refused.
        with pytest.raises(DomainValidationError) as confirm_err:
            services.virtualization.update_platform(
                admin,
                platform.id,
                real_vcenter_opted_in=True,
                confirm_endpoint="wrong-host.corp.internal",
            )
        assert confirm_err.value.code == "endpoint_confirmation_mismatch"

        # Explicit opt-in by platform administrator enables probing and read-only polling.
        opted = services.virtualization.update_platform(
            admin,
            platform.id,
            real_vcenter_opted_in=True,
            confirm_endpoint=real_ep,
        )
        assert opted.real_vcenter_opted_in is True
        assert opted.status is PlatformStatus.DISABLED

        enabled = services.virtualization.enable_platform(admin, platform.id)
        assert enabled.enabled is True

        polled = services.virtualization.poll_platform(admin, platform.id)
        assert polled.succeeded is True
        assert polled.platform.status is PlatformStatus.OK
        assert polled.platform.simulated is False
        assert polled.snapshot_record is not None
        assert polled.snapshot_record.snapshot.simulated is False
    finally:
        services.close()


# -- Criterion 7: Read-only monitoring, clean delete, and complete audit trail ---------


def test_read_only_monitoring_clean_deletion_and_audit_events() -> None:
    from cyberrange.providers.esxi import READ_ONLY_VSPHERE_CALLS

    services, clock = _build_env()
    try:
        admin = _platform_admin()
        ep = "vc-audit.lab.internal"
        stub = _StubRealMonitorReader(clock=clock, endpoint=ep)
        services.virtualization.readers._real_reader_factory = lambda **_: stub

        conn_id = _create_vcenter_connection(services, admin, name="audit-conn", endpoint=ep)
        deleted_history_ids: list[str] = []
        unsub_del = services.virtualization.subscribe_delete(deleted_history_ids.append)

        platform = services.virtualization.create_platform(
            admin,
            name="Audited vCenter",
            connection_id=conn_id,
            real_vcenter_opted_in=True,
            confirm_endpoint=ep,
            simulated=False,
        )
        services.virtualization.update_platform(admin, platform.id, polling_interval_seconds=120)
        services.virtualization.poll_platform(admin, platform.id)
        services.virtualization.disable_platform(admin, platform.id)
        services.virtualization.enable_platform(admin, platform.id)

        calls_before_delete = list(stub.calls)
        assert set(calls_before_delete) <= READ_ONLY_VSPHERE_CALLS

        # Inventory-site platforms cannot be deleted (only disabled).
        inv_platform = next(
            p
            for p in services.virtualization.list_platforms(admin)
            if p.source is PlatformSource.INVENTORY_SITE
        )
        with pytest.raises(InventoryPlatformUndeletableError):
            services.virtualization.delete_platform(admin, inv_platform.id)

        # Deleting a monitor-only platform removes record, snapshot & invokes history purge hook
        # without making any call to vCenter!
        assert services.virtualization.snapshots.get(platform.id) is not None
        services.virtualization.delete_platform(admin, platform.id)
        assert stub.calls == calls_before_delete
        assert services.virtualization.store.find(platform.id) is None
        assert services.virtualization.snapshots.get(platform.id) is None
        assert deleted_history_ids == [platform.id]
        unsub_del()

        # Verify every lifecycle action emitted a success AuditEvent.
        actions = [
            rec.event.action
            for rec in services.audit.query(tenant="acme", actor=admin.id)
            if rec.event.subject_id == platform.id and rec.event.outcome is AuditOutcome.SUCCESS
        ]
        assert actions == [
            "virtualization.platform.create",
            "virtualization.platform.update",
            "virtualization.platform.poll",
            "virtualization.platform.disable",
            "virtualization.platform.enable",
            "virtualization.platform.delete",
        ]
    finally:
        services.close()


# -- Criterion 8: Live settings switch & interval, failure isolation, per-platform lock


def test_collector_follows_live_settings_isolates_failures_and_prevents_double_poll() -> None:
    services, clock = _build_env()
    try:
        admin = _platform_admin()
        poll_events: list[PollCompletedEvent] = []
        unsub = services.virtualization.subscribe_polls(poll_events.append)

        # 1. Monitoring switch defaults to False -> collector.tick() polls nothing.
        assert services.virtualization.monitoring_enabled() is False
        assert services.virtualization_collector.tick().polled == ()
        assert poll_events == []

        # 2. Switch virtualization_monitor on live via PlatformSettingsService -> polls platforms.
        services.platform_settings.set_setting(admin, "virtualization_monitor", True)
        assert services.virtualization.monitoring_enabled() is True

        r1 = services.virtualization_collector.tick()
        assert len(r1.polled) == 1
        assert len(poll_events) == 1

        # Advance 60s while default interval is still 300s -> not due yet!
        clock.advance(60)
        assert services.virtualization_collector.tick().polled == ()

        # Change virtualization_poll_seconds live from 300 -> 60 without restart -> immediately due!
        services.platform_settings.set_setting(admin, "virtualization_poll_seconds", 60)
        r2 = services.virtualization_collector.tick()
        assert len(r2.polled) == 1

        # Switch virtualization_monitor off live -> ticks stop polling immediately.
        services.platform_settings.set_setting(admin, "virtualization_monitor", False)
        clock.advance(600)
        assert services.virtualization_collector.tick().polled == ()
        services.platform_settings.set_setting(admin, "virtualization_monitor", True)

        # 3. Failing / blocked platform does NOT delay other platforms, and per-platform lock
        #    prevents concurrent double-polling of the same platform!
        ep_slow = "vc-slow.lab.internal"
        ep_fast = "vc-fast.lab.internal"
        slow_entered = threading.Event()
        fast_completed = threading.Event()
        release_slow = threading.Event()
        concurrent_poll_errors: list[str] = []

        class _BlockingFakeReader(FakeVSphereMonitorReader):
            def snapshot(self, *, timeout_seconds: float | None = None) -> VSphereMonitorSnapshot:
                slow_entered.set()
                # Block until the fast peer platform has ALREADY completed its poll!
                assert release_slow.wait(timeout=5.0), "fast platform was delayed by slow platform"
                raise VSphereMonitorError("slow host failed", code=MONITOR_UNREACHABLE)

        slow_reader = _BlockingFakeReader(endpoint=ep_slow, clock=clock)
        fast_reader = FakeVSphereMonitorReader(endpoint=ep_fast, clock=clock)
        services.virtualization.readers.register_fake_reader(ep_slow, slow_reader)
        services.virtualization.readers.register_fake_reader(ep_fast, fast_reader)

        c_slow = _create_vcenter_connection(services, admin, name="slow-c", endpoint=ep_slow)
        c_fast = _create_vcenter_connection(
            services,
            admin,
            name="fast-c",
            endpoint=ep_fast,
            credential="secret://vcenter/lab/west",
        )
        p_slow = services.virtualization.create_platform(
            admin, name="Slow Failing vCenter", connection_id=c_slow
        )
        p_fast = services.virtualization.create_platform(
            admin, name="Fast Healthy vCenter", connection_id=c_fast
        )

        def on_fast_done(ev: PollCompletedEvent) -> None:
            if ev.platform.id == p_fast.id and ev.succeeded:
                fast_completed.set()
                # While p_slow is still inside snapshot(), attempting a second concurrent poll
                # on p_slow is rejected immediately by its per-platform lock!
                if slow_entered.wait(timeout=2.0):
                    try:
                        services.virtualization.execute_poll(p_slow.id)
                    except PollInProgressError as exc:
                        concurrent_poll_errors.append(exc.code)
                    release_slow.set()

        unsub_fast = services.virtualization.subscribe_polls(on_fast_done)
        clock.advance(600)
        tick_report = services.virtualization_collector.tick()
        unsub_fast()
        unsub()

        assert fast_completed.is_set()
        assert p_fast.id in tick_report.polled
        assert p_slow.id in tick_report.failed
        assert concurrent_poll_errors == ["poll_in_progress"]
    finally:
        services.close()


# -- Criterion 9: Marker credential never leaks anywhere -------------------------------


def test_marker_credential_never_leaks_to_models_snapshots_logs_or_audit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    event_secret = "EVENT-LEAK-MARKER-88271"
    services, clock = _build_env()
    try:
        admin = _platform_admin()
        ep = "vc-secret-check.lab.internal"
        reader = FakeVSphereMonitorReader(endpoint=ep, clock=clock)
        reader.plant_event(
            occurred_at=clock.now(),
            level=EventLevel.WARNING,
            entity_kind="host",
            entity_name="esx-01.lab.internal",
            event_id="evt-sec-1",
            message=f"Login retry password={event_secret} from secret://vcenter/lab/east",
        )
        services.virtualization.readers.register_fake_reader(ep, reader)

        # Exercise stateless probe, create, test, poll, auth-failure poll, update, disable, delete.
        probe_cand = services.virtualization.probe_candidate(
            admin,
            endpoint=ep,
            credential_ref="secret://vcenter/lab/east",
            username="svc-monitor@vsphere.local",
        )
        conn_id = _create_vcenter_connection(services, admin, name="sec-conn", endpoint=ep)
        platform = services.virtualization.create_platform(
            admin, name="Secret Audit vCenter", connection_id=conn_id
        )
        test_res = services.virtualization.test_platform(admin, platform.id)
        poll_ok = services.virtualization.poll_platform(admin, platform.id)
        snap = services.virtualization.latest_snapshot(admin, platform.id)
        assert snap is not None

        reader.fail_snapshot(MONITOR_AUTH_FAILED)
        poll_fail = services.virtualization.poll_platform(admin, platform.id)
        overviews = services.virtualization.list_platform_overviews(admin)

        blobs = [
            probe_cand.model_dump_json(),
            platform.model_dump_json(),
            test_res.model_dump_json(),
            poll_ok.model_dump_json(),
            poll_fail.model_dump_json(),
            snap.model_dump_json(),
            *(o.model_dump_json() for o in overviews),
            *(r.model_dump_json() for r in services.audit.records()),
            caplog.text,
        ]
        combined = "\n".join(blobs)
        assert MARKER_SECRET not in combined
        assert event_secret not in combined
    finally:
        services.close()
