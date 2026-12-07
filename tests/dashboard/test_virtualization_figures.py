"""Dashboard virtualization capacity and provisioned VMs figures, SSE stream, and contracts (T77).

Covers acceptance criteria 1-6, amendment A4.5, decision D21, and safety invariants 1, 8, 13, 16:
1. Seeded multi-platform / multi-tenant figures equal ``VirtualizationService`` query results.
2. Tenant user receives ``virtualization_capacity=None`` and ``provisioned_vms`` strictly scoped to
   their own tenant; platform administrator sees all and ``tenant=<name>`` scopes both figures.
3. Completed poll (manual and collector), instance launch, and instance teardown each update the
   figures immediately on the next read (even within cache TTL) and push one stream update.
4. O(1) store-call budget (also verified in ``test_dashboard_service.py``).
5. Contract test proving every pre-existing field of ``DashboardSummary`` and ``DashboardEvent``
   has identical name, type, and semantics.
6. Explicit no-data / monitoring-off / no-platforms / stale statuses; zeros are never presented as
   measurements before the first poll or when no platform exists.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.access.testing import sample_scope
from cyberrange.access_gateway import SimulatedGateway
from cyberrange.api import Services, Settings, create_app
from cyberrange.api.roles import StaticRoleSource
from cyberrange.api.routers.dashboard import (
    ActiveUsersSummaryView,
    CapacityQuotaSummaryView,
    DashboardEventView,
    DashboardSummaryView,
    InstancesSummaryView,
    IntegrationsSummaryView,
    OrphanedResourcesSummaryView,
    RecentActivitySummaryView,
    ScenariosSummaryView,
    ScopeView,
    VpnSummaryView,
)
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.connections import ConnectionScope
from cyberrange.dashboard import (
    ActiveUsersFigures,
    CapacityQuotaRollup,
    DashboardConfig,
    DashboardEvent,
    DashboardScope,
    DashboardService,
    DashboardSummary,
    InMemoryDashboardStore,
    InstanceFigures,
    IntegrationHealthRollup,
    OrphanedResourcesFigures,
    RecentActivityFigures,
    ScenarioFigures,
    VirtualizationWidgetStatus,
    VpnFigures,
)
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    HealthStatus,
    PlatformRole,
    Principal,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.instances import LaunchRequest
from cyberrange.integrations.models import Observation
from cyberrange.inventory import sample_inventory
from cyberrange.providers.esxi import (
    MONITOR_UNREACHABLE,
    FakeVSphereMonitorReader,
    HostConnectionState,
    HostPowerState,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorVm,
    VmPowerState,
    VmToolsStatus,
)
from cyberrange.scenarios import Audience, Caller, Right, Sharing
from cyberrange.virtualization import PlatformStatus, PlatformVisibility
from cyberrange.workflow import ReconcileFinding, ReconciliationReport

ACME = "acme"
GLOBEX = "globex"
INITECH = "initech"
ROOT_LOGIN = "root"
ROOT_PASS = "Correct-Horse-9-Battery"
BOOT_REF = "secret://bootstrap/platform-admin"
VC_MARKER_SECRET = "MARKER-T77-VCENTER-CREDENTIAL-99281-DO-NOT-LEAK"

QUOTA = {
    "vcpu": 5000,
    "memory_mb": 20_000_000,
    "storage_gb": 5_000_000,
    "physical_duts": 200,
    "generator_ports": 200,
    "licenses": 200,
    "access_grants": 500,
}


def _principal(login: str, *roles: Role | PlatformRole | str, tenant: str = ACME) -> Principal:
    return Principal(
        id=login,
        tenant=tenant,
        roles=tuple(r.value if hasattr(r, "value") else str(r) for r in roles),
    )


PLATFORM_ADMIN = _principal(
    "usr_000001", PlatformRole.PLATFORM_ADMIN, Role.TENANT_ADMIN, tenant=ACME
)
ACME_ADMIN = _principal(
    "usr_000002", Role.TENANT_ADMIN, Role.RANGE_OPERATOR, Role.AUDITOR, tenant=ACME
)
ACME_OPERATOR = _principal(
    "usr_000003", Role.RANGE_OPERATOR, Role.TEMPLATE_OWNER, Role.TRAINER, tenant=ACME
)
ACME_VIEWER = _principal("usr_viewer", PlatformRole.VIEWER, tenant=ACME)
ACME_AUDITOR_ONLY = _principal("usr_auditor", Role.AUDITOR, tenant=ACME)
GLOBEX_ADMIN = _principal(
    "usr_000004", Role.TENANT_ADMIN, Role.RANGE_OPERATOR, Role.TEMPLATE_OWNER, tenant=GLOBEX
)
INITECH_ADMIN = _principal("usr_000005", Role.TENANT_ADMIN, Role.RANGE_OPERATOR, tenant=INITECH)


@dataclass
class VirtDashHarness:
    services: Services
    clock: FixedClock

    @property
    def dashboard(self) -> DashboardService:
        return self.services.dashboard

    def create_vcenter_connection(
        self,
        *,
        name: str,
        endpoint: str,
        credential: str = "secret://vcenter/lab/east",
    ) -> str:
        conn = self.services.connections.create(
            PLATFORM_ADMIN,
            name=name,
            connection_type="vcenter",
            scope=ConnectionScope.PLATFORM,
            endpoint=endpoint,
            settings={"username": "svc-monitor@vsphere.local"},
            credential=credential,
            tls_verify=True,
        )
        return conn.id

    def launch_active_instance(
        self,
        actor: Principal,
        *,
        title: str,
        start_offset_hours: int = 0,
        template_id: str = "trainee-sandbox",
    ) -> tuple[str, str]:
        caller = Caller.of(actor)
        scn = self.services.scenarios.create_from_template(
            caller,
            template_id=template_id,
            title=f"{title} Scenario",
            sharing=Sharing(audience=Audience.TENANT, right=Right.USE),
        )
        self.services.scenarios.submit(caller, scn.id)
        self.services.scenarios.approve(caller, scn.id)
        start = self.clock.now() + timedelta(hours=start_offset_hours)
        ticket = self.services.instances.launch(
            actor,
            LaunchRequest(
                scenario_id=scn.id,
                window=TimeWindow(start=start, end=start + timedelta(hours=4)),
                title=title,
            ),
        )
        prov = self.services.instances.run_launch(actor.tenant, ticket.instance.id, actor=actor.id)
        assert prov.state.value == "active"
        return ticket.instance.id, ticket.instance.reservation_id


VirtHarnessFactory = Callable[..., VirtDashHarness]


@pytest.fixture
def make_virt_harness(tmp_path: Path) -> Iterator[VirtHarnessFactory]:
    created: list[Services] = []

    inv_data = sample_inventory("mock").to_data()
    site0 = inv_data["sites"][0]
    site0["mock"]["capacity"] = {"vcpu": 512, "memory_mb": 1_048_576, "storage_gb": 50_000}
    site0["mock"]["range_vlans"] = [{"first": 100, "last": 3999}]
    site0["network"]["vrf_limit"] = 512
    site0["network"]["ip_pools"] = [
        {
            "name": "evidence",
            "prefix": "10.30.0.0/16",
            "plane": "evidence",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 28,
        },
        {
            "name": "lab",
            "prefix": "10.10.0.0/16",
            "plane": "lab_data",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 30,
        },
        {
            "name": "mgmt",
            "prefix": "10.20.0.0/16",
            "plane": "management",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 28,
        },
        {
            "name": "access",
            "prefix": "10.82.0.0/16",
            "plane": "access",
            "tenants": [],
            "shared": True,
            "min_prefix_length": 24,
            "max_prefix_length": 29,
        },
    ]
    inv_file = tmp_path / "virt_dash_inventory.json"
    inv_file.write_text(json.dumps(inv_data), encoding="utf-8")

    def factory(
        *,
        storage: str = "memory",
        virtualization_monitor: bool = False,
        dashboard_config: DashboardConfig | None = None,
    ) -> VirtDashHarness:
        clock = FixedClock(DEFAULT_EPOCH)
        roles = StaticRoleSource()
        sub_dir = tmp_path / f"vdb-{len(created)}"
        settings = Settings(
            storage="sqlite" if storage == "sqlite" else "memory",
            data_dir=sub_dir if storage == "sqlite" else None,
            inventory_file=inv_file,
            virtualization_monitor=virtualization_monitor,
            identity_config=IdentityConfig(
                scrypt=ScryptParams(n=16, r=1, p=1),
                activity_interval_seconds=60,
            ),
            bootstrap_admin=BootstrapAdminSettings(
                login=ROOT_LOGIN, tenant=ACME, password_ref=BOOT_REF
            ),
            tenant_quotas={ACME: QUOTA, GLOBEX: QUOTA, INITECH: QUOTA},
            job_executor="inline",
        )
        environ = {
            "CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": ROOT_PASS,
            "CR_SECRET_VCENTER_LAB_EAST_USERNAME": "svc-monitor@vsphere.local",
            "CR_SECRET_VCENTER_LAB_EAST_PASSWORD": VC_MARKER_SECRET,
            "CR_SECRET_VCENTER_LAB_WEST_USERNAME": "svc-west@vsphere.local",
            "CR_SECRET_VCENTER_LAB_WEST_PASSWORD": "west-secret-marker-8891",
        }
        app = create_app(
            settings,
            clock=clock,
            ids=SequentialIdFactory(),
            role_source=roles,
            environ=environ,
        )
        services: Services = app.state.services
        if dashboard_config is not None:
            services.dashboard._config = dashboard_config
        created.append(services)
        return VirtDashHarness(services=services, clock=clock)

    yield factory
    for svc in created:
        svc.close()


# ======================================================================== Criterion 1


@pytest.mark.parametrize("storage", ["memory", "sqlite"])
def test_seeded_virtualization_figures_equal_virtualization_service_queries(
    make_virt_harness: VirtHarnessFactory,
    storage: str,
) -> None:
    h = make_virt_harness(storage=storage, virtualization_monitor=True)

    # Launch active instances in ACME and GLOBEX.
    inst_acme, res_acme = h.launch_active_instance(
        ACME_OPERATOR, title="ACME Segmented WAF", start_offset_hours=0
    )
    inst_globex, res_globex = h.launch_active_instance(
        GLOBEX_ADMIN, title="Globex Sensor Lab", start_offset_hours=6
    )

    now = h.clock.now()
    east_ep = "vcenter-east.lab.internal"
    east_reader = FakeVSphereMonitorReader(
        endpoint=east_ep,
        clock=h.clock,
        product_version="8.0.2",
        datacenters=("dc-east",),
        clusters=(
            MonitorCluster(
                name="range-cluster-a",
                datacenter="dc-east",
                host_count=2,
                physical_cores=64,
                cpu_capacity_mhz=153_600,
                cpu_used_mhz=61_440,
                cpu_usage_percent=40.0,
                memory_capacity_mb=524_288,
                memory_used_mb=262_144,
                memory_usage_percent=50.0,
            ),
        ),
        hosts=(
            MonitorHost(
                name="esx-01.lab.internal",
                datacenter="dc-east",
                cluster="range-cluster-a",
                connection_state=HostConnectionState.CONNECTED,
                power_state=HostPowerState.POWERED_ON,
                maintenance_mode=False,
                physical_cores=32,
                cpu_capacity_mhz=76_800,
                cpu_used_mhz=31_488,
                cpu_usage_percent=41.0,
                memory_total_mb=262_144,
                memory_used_mb=152_043,
                memory_usage_percent=58.0,
                uptime_seconds=5_270_400,
                running_vms=3,
                total_vms=4,
            ),
            MonitorHost(
                name="esx-02.lab.internal",
                datacenter="dc-east",
                cluster="range-cluster-a",
                connection_state=HostConnectionState.CONNECTED,
                power_state=HostPowerState.POWERED_ON,
                maintenance_mode=True,
                physical_cores=32,
                cpu_capacity_mhz=76_800,
                cpu_used_mhz=0,
                cpu_usage_percent=0.0,
                memory_total_mb=262_144,
                memory_used_mb=7_864,
                memory_usage_percent=3.0,
                uptime_seconds=5_270_400,
                running_vms=0,
                total_vms=1,
            ),
        ),
        datastores=(
            MonitorDatastore(
                name="vsan-east-01",
                datacenter="dc-east",
                datastore_type="vsan",
                capacity_bytes=10 * 1024**4,
                free_bytes=6 * 1024**4,
                used_bytes=4 * 1024**4,
                used_percent=40.0,
                accessible=True,
                clusters=("range-cluster-a",),
            ),
        ),
        vms=(
            MonitorVm(
                moid="vm-acme-long",
                name="acme-fw-primary",
                power_state=VmPowerState.POWERED_ON,
                folder_path=f"/dc-east/vm/cyber-range/{res_acme}",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-01.lab.internal",
                vcpu=8,
                memory_mb=16_384,
                storage_provisioned_bytes=120 * 1024**3,
                storage_used_bytes=55 * 1024**3,
                powered_on_since=now - timedelta(hours=5),
                running_seconds=18_000,
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=res_acme,
            ),
            MonitorVm(
                moid="vm-globex-mid",
                name="globex-ids-01",
                power_state=VmPowerState.POWERED_ON,
                folder_path=f"/dc-east/vm/cyber-range/{res_globex}",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-01.lab.internal",
                vcpu=4,
                memory_mb=8_192,
                storage_provisioned_bytes=80 * 1024**3,
                storage_used_bytes=30 * 1024**3,
                powered_on_since=now - timedelta(hours=2),
                running_seconds=7_200,
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=res_globex,
            ),
            MonitorVm(
                moid="vm-acme-off",
                name="acme-backup-target",
                power_state=VmPowerState.POWERED_OFF,
                folder_path=f"/dc-east/vm/cyber-range/{res_acme}",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-02.lab.internal",
                vcpu=2,
                memory_mb=4_096,
                storage_provisioned_bytes=40 * 1024**3,
                storage_used_bytes=12 * 1024**3,
                powered_on_since=None,
                running_seconds=None,
                tools_status=VmToolsStatus.NOT_RUNNING,
                reservation_id=res_acme,
            ),
            MonitorVm(
                moid="vm-acme-susp",
                name="acme-forensics-box",
                power_state=VmPowerState.SUSPENDED,
                folder_path=f"/dc-east/vm/cyber-range/{res_acme}",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-02.lab.internal",
                vcpu=4,
                memory_mb=8_192,
                storage_provisioned_bytes=60 * 1024**3,
                storage_used_bytes=25 * 1024**3,
                powered_on_since=None,
                running_seconds=None,
                tools_status=VmToolsStatus.NOT_RUNNING,
                reservation_id=res_acme,
            ),
            MonitorVm(
                moid="vm-unmanaged-vc",
                name="vcenter-appliance",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-east/vm/infrastructure",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-01.lab.internal",
                vcpu=8,
                memory_mb=24_576,
                storage_provisioned_bytes=500 * 1024**3,
                storage_used_bytes=200 * 1024**3,
                powered_on_since=now - timedelta(days=30),
                running_seconds=30 * 86_400,
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=None,
            ),
        ),
    )
    h.services.virtualization.readers.register_fake_reader(east_ep, east_reader)
    conn_id = h.create_vcenter_connection(name="lab-east-conn", endpoint=east_ep)
    site_name = h.services.inventory.sites[0].name
    east_platform = h.services.virtualization.create_platform(
        PLATFORM_ADMIN,
        name="lab-east vCenter",
        connection_id=conn_id,
        linked_site=site_name,
        visibility=PlatformVisibility.ALL_TENANTS,
    )

    h.clock.advance(120)
    for p in h.services.virtualization.list_platforms(PLATFORM_ADMIN):
        h.services.virtualization.poll_platform(PLATFORM_ADMIN, p.id)

    expected_overviews = h.services.virtualization.list_platform_overviews(PLATFORM_ADMIN)
    expected_pv = h.services.virtualization.provisioned_vms_summary(PLATFORM_ADMIN)

    summary = h.dashboard.summary(PLATFORM_ADMIN)
    vc = summary.virtualization_capacity
    assert vc is not None
    assert vc.status is VirtualizationWidgetStatus.OK
    assert vc.monitoring_enabled is True
    assert vc.has_platforms is True
    assert vc.has_data is True
    assert len(vc.platforms) == len(expected_overviews) == 2

    for fig_p, ov in zip(vc.platforms, expected_overviews, strict=True):
        assert fig_p.platform_id == ov.platform.id
        assert fig_p.name == ov.platform.name
        assert fig_p.kind == ov.platform.kind.value
        assert fig_p.simulated == ov.platform.simulated
        assert fig_p.status == ov.platform.status.value
        assert fig_p.last_poll_at == ov.platform.last_poll_at
        assert fig_p.hosts_connected == ov.connected_host_count
        assert fig_p.hosts_total == ov.host_count
        assert fig_p.physical_cores == ov.physical_cores
        assert fig_p.vms_running == ov.running_vms
        assert fig_p.vms_total == ov.total_vms
        assert fig_p.cpu_used_mhz == ov.cpu_used_mhz
        assert fig_p.cpu_capacity_mhz == ov.cpu_capacity_mhz
        assert fig_p.cpu_usage_percent == ov.cpu_usage_percent
        assert fig_p.memory_used_mb == ov.memory_used_mb
        assert fig_p.memory_capacity_mb == ov.memory_capacity_mb
        assert fig_p.memory_usage_percent == ov.memory_usage_percent
        assert fig_p.storage_used_bytes == ov.storage_used_bytes
        assert fig_p.storage_capacity_bytes == ov.storage_capacity_bytes
        assert fig_p.storage_free_bytes == ov.storage_free_bytes
        assert fig_p.storage_used_percent == ov.storage_used_percent
        assert fig_p.reserved_vcpu == ov.reserved_vcpu
        assert fig_p.reserved_memory_mb == ov.reserved_memory_mb
        assert fig_p.reserved_storage_gb == ov.reserved_storage_gb
        assert fig_p.reserved_storage_bytes == ov.reserved_storage_gb * (1024**3)
        assert ov.snapshot_record is not None
        assert len(fig_p.hosts) == len(ov.snapshot_record.snapshot.hosts)

    east_entry = next(p for p in vc.platforms if p.platform_id == east_platform.id)
    assert [host.name for host in east_entry.hosts] == [
        "esx-01.lab.internal",
        "esx-02.lab.internal",
    ]
    assert east_entry.hosts[0].state == "connected"
    assert east_entry.hosts[0].maintenance_mode is False
    assert east_entry.hosts[0].physical_cores == 32
    assert east_entry.hosts[0].cpu_usage_percent == 41.0
    assert east_entry.hosts[0].memory_usage_percent == 58.0
    assert east_entry.hosts[0].running_vms == 3
    assert east_entry.hosts[0].uptime_seconds == 5_270_400
    assert east_entry.hosts[1].state == "maintenance"
    assert east_entry.hosts[1].maintenance_mode is True

    # Verify Widget 2 (provisioned_vms) matches VirtualizationService.provisioned_vms_summary
    pv = summary.provisioned_vms
    assert pv.may_view is True
    assert pv.status is VirtualizationWidgetStatus.OK
    assert pv.has_platforms is True
    assert pv.has_data is True
    assert pv.running == expected_pv.running_count
    assert pv.powered_off == expected_pv.counts_by_power_state["powered_off"] == 1
    assert pv.suspended == expected_pv.counts_by_power_state["suspended"] == 1
    assert pv.total == len(expected_pv.vms)
    assert dict(pv.counts_by_power_state or {}) == dict(expected_pv.counts_by_power_state)
    assert pv.running_vcpu == expected_pv.running_vcpu
    assert pv.running_memory_mb == expected_pv.running_memory_mb
    assert pv.running_storage_used_bytes == expected_pv.running_storage_used_bytes
    assert pv.running_storage_provisioned_bytes == expected_pv.running_storage_provisioned_bytes

    # Unmanaged VM is excluded from provisioned_vms; rows are sorted by running_seconds desc
    assert "vm-unmanaged-vc" not in {v.moid for v in pv.items}
    assert [v.moid for v in pv.items] == [v.vm.moid for v in expected_pv.vms]
    running_rows = [v for v in pv.items if v.power_state == "powered_on"]
    running_times = [v.running_seconds or 0 for v in running_rows]
    assert running_times == sorted(running_times, reverse=True)

    first_vm = pv.items[0]
    assert first_vm.moid == "vm-acme-long"
    assert first_vm.name == "acme-fw-primary"
    assert first_vm.power_state == "powered_on"
    assert first_vm.instance_id == inst_acme
    assert first_vm.instance_title == "ACME Segmented WAF"
    assert first_vm.tenant == ACME
    assert first_vm.platform_id == east_platform.id
    assert first_vm.platform_name == "lab-east vCenter"
    assert first_vm.folder_path == f"/dc-east/vm/cyber-range/{res_acme}"
    assert first_vm.vcpu == 8
    assert first_vm.memory_mb == 16_384
    assert first_vm.storage_used_bytes == 55 * 1024**3
    assert first_vm.storage_provisioned_bytes == 120 * 1024**3
    assert first_vm.running_seconds == 18_000
    assert first_vm.powered_on_since is not None
    assert first_vm.simulated is True
    assert inst_globex in {v.instance_id for v in pv.items}

    # Toggle include_inactive_vms=False returns only powered_on rows while keeping state breakdown
    running_only = h.dashboard.summary(PLATFORM_ADMIN, include_inactive_vms=False).provisioned_vms
    assert all(v.power_state == "powered_on" for v in running_only.items)
    assert running_only.powered_off == 1 and running_only.suspended == 1


# ======================================================================== Criterion 2


def test_tenant_visibility_rbac_and_platform_admin_tenant_filter(
    make_virt_harness: VirtHarnessFactory,
) -> None:
    h = make_virt_harness(virtualization_monitor=True)

    inst_acme, res_acme = h.launch_active_instance(
        ACME_OPERATOR, title="ACME Range", start_offset_hours=0
    )
    _, res_globex = h.launch_active_instance(
        GLOBEX_ADMIN, title="Globex Range", start_offset_hours=0
    )

    # Create one platform shared ONLY with globex, and one platform restricted to platform_admins.
    globex_ep = "vc-globex.lab.internal"
    admin_ep = "vc-admin.lab.internal"
    h.services.virtualization.readers.register_fake_reader(
        globex_ep,
        FakeVSphereMonitorReader(
            endpoint=globex_ep,
            clock=h.clock,
            datacenters=("dc-g",),
            vms=(
                MonitorVm(
                    moid="vm-globex-private",
                    name="globex-secret-vm",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-g/vm/cyber-range/{res_globex}",
                    datacenter="dc-g",
                    vcpu=16,
                    memory_mb=32_768,
                    running_seconds=4_000,
                    reservation_id=res_globex,
                ),
            ),
        ),
    )
    h.services.virtualization.readers.register_fake_reader(
        admin_ep,
        FakeVSphereMonitorReader(
            endpoint=admin_ep,
            clock=h.clock,
            datacenters=("dc-adm",),
            vms=(
                MonitorVm(
                    moid="vm-acme-on-admin-only",
                    name="acme-hidden-admin-vc-vm",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-adm/vm/cyber-range/{res_acme}",
                    datacenter="dc-adm",
                    vcpu=4,
                    memory_mb=8_192,
                    running_seconds=9_000,
                    reservation_id=res_acme,
                ),
            ),
        ),
    )
    c_globex = h.create_vcenter_connection(name="globex-vc-conn", endpoint=globex_ep)
    c_admin = h.create_vcenter_connection(
        name="admin-vc-conn", endpoint=admin_ep, credential="secret://vcenter/lab/west"
    )
    p_globex = h.services.virtualization.create_platform(
        PLATFORM_ADMIN,
        name="Globex Dedicated vCenter",
        connection_id=c_globex,
        visibility=PlatformVisibility.SHARED,
        shared_with=(GLOBEX,),
    )
    p_admin = h.services.virtualization.create_platform(
        PLATFORM_ADMIN,
        name="Admin Restricted vCenter",
        connection_id=c_admin,
        visibility=PlatformVisibility.PLATFORM_ADMINS,
    )
    for p in h.services.virtualization.list_platforms(PLATFORM_ADMIN):
        h.services.virtualization.poll_platform(PLATFORM_ADMIN, p.id)

    # 1. Tenant user WITH virtualization.view (ACME_ADMIN / ACME_OPERATOR):
    #    virtualization_capacity is None; provisioned_vms holds ONLY ACME's VMs on shared platforms.
    for acme_caller in (ACME_ADMIN, ACME_OPERATOR):
        acme_sum = h.dashboard.summary(acme_caller)
        assert acme_sum.virtualization_capacity is None
        assert acme_sum.provisioned_vms.may_view is True
        assert acme_sum.provisioned_vms.status is VirtualizationWidgetStatus.OK
        assert all(
            v.tenant == ACME and v.instance_id == inst_acme for v in acme_sum.provisioned_vms.items
        )
        acme_moids = {v.moid for v in acme_sum.provisioned_vms.items}
        assert "vm-globex-private" not in acme_moids
        assert "vm-acme-on-admin-only" not in acme_moids
        assert acme_sum.provisioned_vms.total == len(acme_sum.provisioned_vms.items)

    # 2. Tenant user WITHOUT virtualization.view (ACME_VIEWER, ACME_AUDITOR_ONLY):
    #    summary succeeds with 0 virtualization.access_denied audits, capacity=None, may_view=False.
    denied_before = len(h.services.audit.query(tenant=ACME, action="virtualization.access_denied"))
    for non_virt_caller in (ACME_VIEWER, ACME_AUDITOR_ONLY):
        nv_sum = h.dashboard.summary(non_virt_caller)
        assert nv_sum.virtualization_capacity is None
        assert nv_sum.provisioned_vms.may_view is False
        assert nv_sum.provisioned_vms.has_data is False
        assert nv_sum.provisioned_vms.running is None
        assert nv_sum.provisioned_vms.total is None
        assert nv_sum.provisioned_vms.items == ()
    assert (
        len(h.services.audit.query(tenant=ACME, action="virtualization.access_denied"))
        == denied_before
    )

    # 3. Foreign-tenant mutation causes ZERO change in ACME's dashboard figures (invariant 16).
    before_acme_pv = h.dashboard.summary(ACME_ADMIN).provisioned_vms.model_dump()
    h.launch_active_instance(GLOBEX_ADMIN, title="Globex Extra Lab", start_offset_hours=12)
    h.services.virtualization.poll_platform(PLATFORM_ADMIN, p_globex.id)
    h.services.virtualization.poll_platform(PLATFORM_ADMIN, p_admin.id)
    after_acme_pv = h.dashboard.summary(ACME_ADMIN).provisioned_vms.model_dump()
    assert after_acme_pv == before_acme_pv

    # 4. Platform administrator unfiltered vs tenant-filtered: tenant filter scopes BOTH widgets!
    unfiltered = h.dashboard.summary(PLATFORM_ADMIN)
    assert unfiltered.virtualization_capacity is not None
    mock_unfiltered = next(
        p for p in unfiltered.virtualization_capacity.platforms if p.kind == "simulated"
    )

    acme_filtered = h.dashboard.summary(PLATFORM_ADMIN, tenant=ACME)
    assert acme_filtered.virtualization_capacity is not None
    mock_acme = next(
        p for p in acme_filtered.virtualization_capacity.platforms if p.kind == "simulated"
    )
    expected_acme_ov = next(
        ov
        for ov in h.services.virtualization.list_platform_overviews(PLATFORM_ADMIN, tenant=ACME)
        if ov.platform.kind.value == "simulated"
    )
    assert mock_acme.reserved_vcpu == expected_acme_ov.reserved_vcpu
    assert mock_unfiltered.reserved_vcpu is not None and mock_acme.reserved_vcpu is not None
    # Unfiltered peak reservation across simultaneous ACME + GLOBEX instances exceeds ACME alone.
    assert mock_unfiltered.reserved_vcpu > mock_acme.reserved_vcpu
    assert all(v.tenant == ACME for v in acme_filtered.provisioned_vms.items)
    assert "vm-acme-on-admin-only" in {v.moid for v in acme_filtered.provisioned_vms.items}

    initech_filtered = h.dashboard.summary(PLATFORM_ADMIN, tenant=INITECH)
    assert initech_filtered.virtualization_capacity is not None
    mock_initech = next(
        p for p in initech_filtered.virtualization_capacity.platforms if p.kind == "simulated"
    )
    assert mock_initech.reserved_vcpu == 0
    assert initech_filtered.provisioned_vms.total == 0
    assert initech_filtered.provisioned_vms.items == ()


# ======================================================================== Criterion 3


def test_poll_launch_and_teardown_each_invalidate_cache_and_push_one_stream_event(
    make_virt_harness: VirtHarnessFactory,
) -> None:
    # Long cache_ttl_seconds proves updates happen via immediate event invalidation, not TTL expiry.
    h = make_virt_harness(
        virtualization_monitor=True,
        dashboard_config=DashboardConfig(cache_ttl_seconds=120.0),
    )
    mock_platform = h.services.virtualization.list_platforms(PLATFORM_ADMIN)[0]

    init_admin = h.dashboard.summary(PLATFORM_ADMIN)
    init_acme = h.dashboard.summary(ACME_ADMIN)
    assert init_admin.virtualization_capacity is not None
    assert init_admin.virtualization_capacity.status is VirtualizationWidgetStatus.NO_DATA
    assert init_acme.provisioned_vms.status is VirtualizationWidgetStatus.NO_DATA
    cursor = init_admin.last_seq

    # 1. Completed collector poll -> transitions to OK immediately & pushes 1 virtualization event.
    report = h.services.virtualization_collector.tick(respect_switch=True)
    assert report.polled == (mock_platform.id,)

    after_poll_admin = h.dashboard.summary(PLATFORM_ADMIN)
    after_poll_acme = h.dashboard.summary(ACME_ADMIN)
    assert after_poll_admin.virtualization_capacity is not None
    assert after_poll_admin.virtualization_capacity.status is VirtualizationWidgetStatus.OK
    assert after_poll_admin.virtualization_capacity.platforms[0].vms_running == 0
    assert after_poll_acme.provisioned_vms.status is VirtualizationWidgetStatus.OK
    assert after_poll_acme.provisioned_vms.running == 0

    poll_events_admin = h.dashboard.events(PLATFORM_ADMIN, after=cursor)
    assert len(poll_events_admin) == 1
    assert poll_events_admin[0].kind == "virtualization"
    assert poll_events_admin[0].action == "virtualization.poll"
    assert poll_events_admin[0].subject_id == mock_platform.id
    # Shared mock platform poll is visible to ACME_ADMIN (virtualization.view), NOT ACME_VIEWER.
    assert len(h.dashboard.events(ACME_ADMIN, after=cursor)) == 1
    assert h.dashboard.events(ACME_VIEWER, after=cursor) == ()
    cursor = poll_events_admin[0].seq

    # Manual poll_platform (which ALSO emits an audit event) still pushes only 1 stream event!
    h.clock.advance(60)
    h.services.virtualization.poll_platform(PLATFORM_ADMIN, mock_platform.id)
    manual_poll_events = h.dashboard.events(PLATFORM_ADMIN, after=cursor)
    assert len(manual_poll_events) == 1
    assert manual_poll_events[0].kind == "virtualization"
    cursor = manual_poll_events[0].seq

    # 2. Instance launch -> updates both figures on the very next read & pushes 1 stream event.
    caller = Caller.of(ACME_OPERATOR)
    scn = h.services.scenarios.create_from_template(
        caller,
        template_id="trainee-sandbox",
        title="Live Stream Scenario",
        sharing=Sharing(audience=Audience.TENANT, right=Right.USE),
    )
    h.services.scenarios.submit(caller, scn.id)
    h.services.scenarios.approve(caller, scn.id)
    # Prime cache and move cursor past scenario authoring events.
    _ = h.dashboard.summary(PLATFORM_ADMIN)
    _ = h.dashboard.summary(ACME_ADMIN)
    cursor = h.dashboard.store.last_seq()

    now = h.clock.now()
    ticket = h.services.instances.launch(
        ACME_OPERATOR,
        LaunchRequest(
            scenario_id=scn.id,
            window=TimeWindow(start=now, end=now + timedelta(hours=4)),
            title="Live Launched Instance",
        ),
    )
    iid = ticket.instance.id
    h.services.instances.run_launch(ACME, iid, actor=ACME_OPERATOR.id)

    after_launch_admin = h.dashboard.summary(PLATFORM_ADMIN)
    after_launch_acme = h.dashboard.summary(ACME_ADMIN)
    assert after_launch_admin.virtualization_capacity is not None
    plat_entry = after_launch_admin.virtualization_capacity.platforms[0]
    assert (plat_entry.vms_running or 0) >= 1
    assert (plat_entry.reserved_vcpu or 0) >= 1
    assert (after_launch_acme.provisioned_vms.running or 0) >= 1
    assert any(v.instance_id == iid for v in after_launch_acme.provisioned_vms.items)

    launch_events = h.dashboard.events(ACME_ADMIN, after=cursor)
    assert len(launch_events) == 1
    assert launch_events[0].kind == "instance"
    assert launch_events[0].action == "instance.provision"
    assert launch_events[0].subject_id == iid
    assert h.dashboard.events(GLOBEX_ADMIN, after=cursor) == ()
    cursor = launch_events[0].seq

    # 3. Instance teardown -> clears VMs and reservation markers immediately & pushes 1 event.
    h.services.instances.teardown(ACME, iid, actor=ACME_OPERATOR.id)

    after_td_admin = h.dashboard.summary(PLATFORM_ADMIN)
    after_td_acme = h.dashboard.summary(ACME_ADMIN)
    assert after_td_admin.virtualization_capacity is not None
    plat_after_td = after_td_admin.virtualization_capacity.platforms[0]
    assert plat_after_td.vms_running == 0
    assert plat_after_td.reserved_vcpu == 0
    assert after_td_acme.provisioned_vms.running == 0
    assert after_td_acme.provisioned_vms.items == ()

    td_events = h.dashboard.events(ACME_ADMIN, after=cursor)
    assert len(td_events) == 1
    assert td_events[0].kind == "instance"
    assert td_events[0].action == "instance.teardown"
    assert td_events[0].subject_id == iid

    # 4. Poll of an admin-only platform never leaks a stream event to tenant users (invariant 16).
    admin_ep = "vc-private-poll.lab.internal"
    h.services.virtualization.readers.register_fake_reader(
        admin_ep, FakeVSphereMonitorReader(endpoint=admin_ep, clock=h.clock)
    )
    c_priv = h.create_vcenter_connection(name="priv-poll-conn", endpoint=admin_ep)
    p_priv = h.services.virtualization.create_platform(
        PLATFORM_ADMIN,
        name="Private Poll vCenter",
        connection_id=c_priv,
        visibility=PlatformVisibility.PLATFORM_ADMINS,
    )
    cursor = h.dashboard.store.last_seq()
    h.services.virtualization.poll_platform(PLATFORM_ADMIN, p_priv.id)
    assert len(h.dashboard.events(PLATFORM_ADMIN, after=cursor)) == 1
    assert h.dashboard.events(ACME_ADMIN, after=cursor) == ()
    assert h.dashboard.events(GLOBEX_ADMIN, after=cursor) == ()


# ======================================================================== Criterion 5


def test_existing_dashboard_summary_contract_unchanged(
    make_virt_harness: VirtHarnessFactory,
) -> None:
    # 1. Structural contract: every T59 field & sub-model field has identical name and type.
    pre_existing_summary_fields = (
        "generated_at",
        "last_seq",
        "scope",
        "scenarios",
        "instances",
        "vpn",
        "active_users",
        "integrations",
        "capacity_and_quota",
        "recent_activity",
        "orphaned_resources",
    )
    expected_new_fields = ("virtualization_capacity", "provisioned_vms")
    assert tuple(DashboardSummary.model_fields) == pre_existing_summary_fields + expected_new_fields
    assert (
        tuple(DashboardSummaryView.model_fields)
        == pre_existing_summary_fields + expected_new_fields
    )

    assert tuple(DashboardScope.model_fields) == ("mode", "tenant", "available_tenants")
    assert tuple(ScopeView.model_fields) == ("mode", "tenant", "available_tenants")
    assert tuple(ScenarioFigures.model_fields) == (
        "total",
        "by_status",
        "recently_changed_count",
        "recently_changed",
    )
    assert tuple(ScenariosSummaryView.model_fields) == tuple(ScenarioFigures.model_fields)
    assert tuple(InstanceFigures.model_fields) == (
        "total",
        "archived",
        "running",
        "launching",
        "suspended",
        "failed",
        "expiring_within_24h",
        "by_state",
        "by_owner",
    )
    assert tuple(InstancesSummaryView.model_fields) == tuple(InstanceFigures.model_fields)
    assert tuple(VpnFigures.model_fields) == ("total", "connected", "gateway_readable", "items")
    assert tuple(VpnSummaryView.model_fields) == tuple(VpnFigures.model_fields)
    assert tuple(ActiveUsersFigures.model_fields) == ("total", "window_seconds", "items")
    assert tuple(ActiveUsersSummaryView.model_fields) == tuple(ActiveUsersFigures.model_fields)
    assert tuple(IntegrationHealthRollup.model_fields) == (
        "total",
        "healthy",
        "degraded",
        "down",
        "unknown",
        "in_maintenance",
        "by_status",
        "items",
    )
    assert tuple(IntegrationsSummaryView.model_fields) == tuple(
        IntegrationHealthRollup.model_fields
    )
    assert tuple(CapacityQuotaRollup.model_fields) == ("tenants", "sites")
    assert tuple(CapacityQuotaSummaryView.model_fields) == ("tenants", "sites")
    assert tuple(RecentActivityFigures.model_fields) == ("may_view", "total", "items")
    assert tuple(RecentActivitySummaryView.model_fields) == ("may_view", "total", "items")
    assert tuple(OrphanedResourcesFigures.model_fields) == ("total", "last_reconciled_at", "items")
    assert tuple(OrphanedResourcesSummaryView.model_fields) == (
        "total",
        "last_reconciled_at",
        "items",
    )
    assert tuple(DashboardEvent.model_fields) == (
        "seq",
        "at",
        "kind",
        "action",
        "subject_type",
        "subject_id",
        "tenant",
        "actor",
        "correlation_id",
        "reservation_id",
    )
    assert tuple(DashboardEventView.model_fields) == (
        "seq",
        "at",
        "kind",
        "action",
        "subject_type",
        "subject_id",
        "tenant",
        "actor",
    )

    # 2. Semantic contract: on a populated fixture, wiring and polling virtualization does not
    #    alter any of the 11 pre-existing fields compared to a T59-style service without it.
    h = make_virt_harness(virtualization_monitor=True)
    _, res_acme = h.launch_active_instance(ACME_OPERATOR, title="Contract Range")
    gw = h.services.vpn_gateway
    assert isinstance(gw, SimulatedGateway)
    scope = sample_scope(res_acme, tenant=ACME, identities=("alice",)).evolve(
        tenant_prefixes={ACME: ("10.20.0.0/16",)},
        client_pool="10.250.77.0/28",
    )
    grant = h.services.access.issue_grant(scope, scope.requested_grants[0], actor=ROOT_LOGIN)
    gw.handshake(grant.public_key, since=h.clock.now())
    con_sim = h.services.connections.create(
        ACME_ADMIN, name="acme-contract-sim", connection_type="simulated"
    )
    subj = next(s for s in h.services.integration_health.subjects() if s.id == con_sim.id)
    h.services.integration_health._record(
        subj,
        Observation(
            status=HealthStatus.HEALTHY, reason="ok", latency_ms=5, observed_at=h.clock.now()
        ),
        ROOT_LOGIN,
    )
    h.dashboard.record_reconciliation(
        ReconciliationReport(
            site=h.services.inventory.sites[0].name,
            orphans=(
                ReconcileFinding(
                    resource_id="vm-contract-orphan",
                    kind="vm",
                    name="vm-contract-orphan",
                    reservation_id=res_acme,
                    status="orphan",
                ),
            ),
        )
    )
    h.services.virtualization_collector.tick(respect_switch=True)

    baseline_no_virt = DashboardService(
        store=InMemoryDashboardStore(),
        scenarios=h.services.scenarios,
        instances=h.services.instances,
        vpn_sessions=h.services.vpn_sessions,
        identity=h.services.identity,
        integrations=h.services.integration_health,
        inventory=h.services.inventory,
        reservations=h.services.reservations,
        quotas=h.services.reservations._quotas,
        policy=h.services.policy,
        audit=h.services.audit,
        clock=h.clock,
        ids=h.services.ids,
        virtualization=None,
        known_tenants=(ACME, GLOBEX, INITECH),
    )
    baseline_no_virt.record_reconciliation(
        ReconciliationReport(
            site=h.services.inventory.sites[0].name,
            orphans=(
                ReconcileFinding(
                    resource_id="vm-contract-orphan",
                    kind="vm",
                    name="vm-contract-orphan",
                    reservation_id=res_acme,
                    status="orphan",
                ),
            ),
        )
    )

    for caller in (PLATFORM_ADMIN, ACME_ADMIN):
        with_virt = h.dashboard.summary(caller).model_dump(
            exclude={"last_seq", "virtualization_capacity", "provisioned_vms"}
        )
        without_virt = baseline_no_virt.summary(caller).model_dump(
            exclude={"last_seq", "virtualization_capacity", "provisioned_vms"}
        )
        assert with_virt == without_virt


# ======================================================================== Criterion 6 & Safety


def test_no_platforms_monitoring_off_no_data_and_stale_states_never_present_zeros_as_measurements(
    make_virt_harness: VirtHarnessFactory,
) -> None:
    # 1. No platforms visible / configured -> status == "no_platforms", all measurements None.
    h_empty = make_virt_harness(virtualization_monitor=True)
    only_p = h_empty.services.virtualization.list_platforms(PLATFORM_ADMIN)[0]
    # Restricting the sole platform to platform_admins gives tenant users 0 visible platforms.
    h_empty.services.virtualization.update_platform(
        PLATFORM_ADMIN, only_p.id, visibility=PlatformVisibility.PLATFORM_ADMINS
    )
    empty_tenant_pv = h_empty.dashboard.summary(ACME_ADMIN).provisioned_vms
    assert empty_tenant_pv.status is VirtualizationWidgetStatus.NO_PLATFORMS
    assert empty_tenant_pv.has_platforms is False
    assert empty_tenant_pv.has_data is False
    for measurement_field in (
        "running",
        "powered_off",
        "suspended",
        "total",
        "counts_by_power_state",
        "running_vcpu",
        "running_memory_mb",
        "running_storage_used_bytes",
        "running_storage_provisioned_bytes",
    ):
        assert getattr(empty_tenant_pv, measurement_field) is None, measurement_field
    assert empty_tenant_pv.items == ()

    # Removing the platform entry yields 0 platforms for platform administrators too.
    h_empty.services.virtualization.store.delete(only_p.id)
    h_empty.dashboard.invalidate()
    empty_admin = h_empty.dashboard.summary(PLATFORM_ADMIN)
    assert empty_admin.virtualization_capacity is not None
    assert empty_admin.virtualization_capacity.status is VirtualizationWidgetStatus.NO_PLATFORMS
    assert empty_admin.virtualization_capacity.has_platforms is False
    assert empty_admin.virtualization_capacity.has_data is False
    assert empty_admin.virtualization_capacity.platforms == ()
    assert empty_admin.provisioned_vms.status is VirtualizationWidgetStatus.NO_PLATFORMS
    assert empty_admin.provisioned_vms.running is None
    assert empty_admin.provisioned_vms.total is None

    # 2. Monitoring switched off before first poll (default deployment) -> "monitoring_off", None.
    h_off = make_virt_harness(virtualization_monitor=False)
    off_admin = h_off.dashboard.summary(PLATFORM_ADMIN)
    assert off_admin.virtualization_capacity is not None
    assert off_admin.virtualization_capacity.status is VirtualizationWidgetStatus.MONITORING_OFF
    assert off_admin.virtualization_capacity.monitoring_enabled is False
    assert off_admin.virtualization_capacity.has_platforms is True
    assert off_admin.virtualization_capacity.has_data is False
    unpolled_p = off_admin.virtualization_capacity.platforms[0]
    assert unpolled_p.status == PlatformStatus.NO_DATA.value
    assert unpolled_p.has_data is False
    for p_field in (
        "hosts_connected",
        "hosts_total",
        "physical_cores",
        "vms_running",
        "vms_total",
        "cpu_used_mhz",
        "cpu_capacity_mhz",
        "cpu_usage_percent",
        "memory_used_mb",
        "memory_capacity_mb",
        "memory_usage_percent",
        "storage_used_bytes",
        "storage_capacity_bytes",
        "storage_free_bytes",
        "storage_used_percent",
        "reserved_vcpu",
        "reserved_cpu_mhz",
        "reserved_memory_mb",
        "reserved_storage_gb",
        "reserved_storage_bytes",
    ):
        assert getattr(unpolled_p, p_field) is None, p_field
    assert unpolled_p.hosts == ()
    assert off_admin.provisioned_vms.status is VirtualizationWidgetStatus.MONITORING_OFF
    assert off_admin.provisioned_vms.running is None
    assert off_admin.provisioned_vms.total is None

    # 3. Monitoring enabled before first poll -> "no_data", all measurements None (never 0).
    h_nodata = make_virt_harness(virtualization_monitor=True)
    nd_admin = h_nodata.dashboard.summary(PLATFORM_ADMIN)
    nd_acme = h_nodata.dashboard.summary(ACME_ADMIN)
    assert nd_admin.virtualization_capacity is not None
    assert nd_admin.virtualization_capacity.status is VirtualizationWidgetStatus.NO_DATA
    assert nd_admin.virtualization_capacity.platforms[0].hosts_total is None
    assert nd_admin.virtualization_capacity.platforms[0].cpu_capacity_mhz is None
    assert nd_admin.provisioned_vms.status is VirtualizationWidgetStatus.NO_DATA
    assert nd_admin.provisioned_vms.running is None
    assert nd_acme.provisioned_vms.status is VirtualizationWidgetStatus.NO_DATA
    assert nd_acme.provisioned_vms.running is None
    assert nd_acme.provisioned_vms.running_vcpu is None

    # 4. After first poll -> "ok"; after two missed polls -> "stale" keeping last_good_poll_at.
    mock_p = h_nodata.services.virtualization.list_platforms(PLATFORM_ADMIN)[0]
    first_poll = h_nodata.services.virtualization.poll_platform(PLATFORM_ADMIN, mock_p.id)
    assert first_poll.succeeded is True
    good_at = first_poll.polled_at
    assert (
        h_nodata.dashboard.summary(PLATFORM_ADMIN).virtualization_capacity.status  # type: ignore[union-attr]
        is VirtualizationWidgetStatus.OK
    )

    mock_reader = h_nodata.services.virtualization.readers.mock_site_reader(
        h_nodata.services.inventory.sites[0].name
    )
    assert mock_reader is not None
    mock_reader.fail_snapshot(MONITOR_UNREACHABLE)

    h_nodata.clock.advance(400)
    h_nodata.services.virtualization_collector.tick(respect_switch=True)
    h_nodata.clock.advance(400)
    h_nodata.services.virtualization_collector.tick(respect_switch=True)

    stale_admin = h_nodata.dashboard.summary(PLATFORM_ADMIN)
    stale_acme = h_nodata.dashboard.summary(ACME_ADMIN)
    assert stale_admin.virtualization_capacity is not None
    assert stale_admin.virtualization_capacity.status is VirtualizationWidgetStatus.STALE
    assert stale_admin.virtualization_capacity.platforms[0].status == PlatformStatus.STALE.value
    assert stale_admin.virtualization_capacity.platforms[0].last_good_poll_at == good_at
    assert stale_acme.provisioned_vms.status is VirtualizationWidgetStatus.STALE

    # 5. Disabling all platforms transitions both figures to "monitoring_off".
    h_nodata.services.virtualization.disable_platform(PLATFORM_ADMIN, mock_p.id)
    disabled_admin = h_nodata.dashboard.summary(PLATFORM_ADMIN)
    disabled_acme = h_nodata.dashboard.summary(ACME_ADMIN)
    assert disabled_admin.virtualization_capacity is not None
    assert (
        disabled_admin.virtualization_capacity.status is VirtualizationWidgetStatus.MONITORING_OFF
    )
    assert disabled_acme.provisioned_vms.status is VirtualizationWidgetStatus.MONITORING_OFF


def test_marker_secret_screening_and_d21_platform_vocabulary(
    make_virt_harness: VirtHarnessFactory,
) -> None:
    h = make_virt_harness(virtualization_monitor=True)
    east_ep = "vc-sec-check.lab.internal"
    h.services.virtualization.readers.register_fake_reader(
        east_ep, FakeVSphereMonitorReader(endpoint=east_ep, clock=h.clock)
    )
    conn_id = h.create_vcenter_connection(name="sec-check-vc", endpoint=east_ep)
    p = h.services.virtualization.create_platform(
        PLATFORM_ADMIN,
        name="Security Check vCenter",
        connection_id=conn_id,
        visibility=PlatformVisibility.ALL_TENANTS,
    )
    h.services.virtualization.poll_platform(PLATFORM_ADMIN, p.id)

    summary = h.dashboard.summary(PLATFORM_ADMIN)
    events = h.dashboard.events(PLATFORM_ADMIN, after=0)
    audit_dump = h.services.audit.export_jsonl()
    payload = summary.to_json() + "\n" + "\n".join(e.to_json() for e in events) + "\n" + audit_dump

    assert VC_MARKER_SECRET not in payload
    assert ROOT_PASS not in payload
    assert "secret://" not in summary.to_json()

    # Decision D21: VirtualizationCapacityFigures / DashboardPlatformCapacityItem never call a
    # vCenter a "tenant".
    assert summary.virtualization_capacity is not None
    cap_dump = summary.virtualization_capacity.model_dump()
    assert "tenant" not in cap_dump
    for p_item in cap_dump["platforms"]:
        assert "tenant" not in p_item
