"""Unit and service tests for T76 utilization history, 10 A4.4 issue rules, summary, & 10k VMs."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api import Services, Settings, build_services
from cyberrange.connections import ConnectionScope
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    InvariantViolationError,
    PlatformRole,
    Principal,
    PrincipalKind,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.instances import LaunchRequest
from cyberrange.providers.esxi import (
    MONITOR_UNREACHABLE,
    AlarmSeverity,
    EventLevel,
    FakeVSphereMonitorReader,
    HostConnectionState,
    MonitorAlarm,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorVm,
    VmPowerState,
    VmToolsStatus,
)
from cyberrange.scenarios import Audience, Caller, Right, Sharing
from cyberrange.virtualization import (
    ISSUE_RULES,
    InMemoryUtilizationHistoryStore,
    InMemoryVirtualizationStreamStore,
    IssueCode,
    IssueSeverity,
    PlatformKind,
    PlatformStatus,
    PlatformVisibility,
    SqliteUtilizationHistoryStore,
    SqliteVirtualizationStreamStore,
    UtilizationGranularity,
    UtilizationHistoryStore,
    UtilizationRange,
    UtilizationSample,
    UtilizationSubjectKind,
    VirtualizationStreamStore,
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

MARKER_SECRET = "T76-HISTORY-VC-SECRET-MARKER-88210"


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


def _build_env(
    *,
    tmp_path: Path | None = None,
    sqlite: bool = False,
    history_days: int = 30,
) -> tuple[Services, FixedClock]:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    environ = {
        "CR_SECRET_VCENTER_T76_EAST_USERNAME": "svc-monitor@vsphere.local",
        "CR_SECRET_VCENTER_T76_EAST_PASSWORD": MARKER_SECRET,
    }
    settings = Settings(
        storage="sqlite" if sqlite else "memory",
        data_dir=tmp_path if sqlite else None,
        tenant_quotas={"acme": QUOTA, "globex": QUOTA},
        job_executor="inline",
        virtualization_history_days=history_days,
    )
    services = build_services(settings, clock=clock, ids=ids, environ=environ)
    return services, clock


def _create_vcenter_platform(
    services: Services,
    admin: Principal,
    *,
    name: str,
    endpoint: str,
    reader: FakeVSphereMonitorReader,
    linked_site: str | None = None,
    visibility: PlatformVisibility = PlatformVisibility.ALL_TENANTS,
) -> str:
    services.virtualization.readers.register_fake_reader(endpoint, reader)
    conn = services.connections.create(
        admin,
        name=f"conn-{name}",
        connection_type="vcenter",
        scope=ConnectionScope.PLATFORM,
        endpoint=endpoint,
        settings={"username": "svc-monitor@vsphere.local"},
        credential="secret://vcenter/t76/east",
        tls_verify=True,
    )
    plat = services.virtualization.create_platform(
        admin,
        name=name,
        connection_id=conn.id,
        linked_site=linked_site,
        visibility=visibility,
        real_vcenter_opted_in=True,
        confirm_endpoint=endpoint,
    )
    return plat.id


def _launch_active_instance(
    services: Services,
    clock: FixedClock,
    operator: Principal,
    *,
    title: str,
) -> tuple[str, str]:
    caller = Caller.of(operator)
    scn = services.scenarios.create_from_template(
        caller,
        template_id="single-vm-sandbox",
        title=f"Scenario {title}",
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
            window=TimeWindow(start=now, end=now + timedelta(hours=6)),
            title=title,
        ),
    )
    prov = services.instances.run_launch(operator.tenant, ticket.instance.id, actor=operator.id)
    assert prov.state.value == "active"
    return ticket.instance.id, ticket.instance.reservation_id


# -- Parametrized store suites (memory + sqlite) --------------------------------------


@pytest.fixture(params=["memory", "sqlite"])
def history_store(request: pytest.FixtureRequest, tmp_path: Path) -> UtilizationHistoryStore:
    if request.param == "memory":
        store: UtilizationHistoryStore = InMemoryUtilizationHistoryStore(
            max_raw_rows_per_platform=120,
            max_hourly_rows_per_platform=240,
        )
    else:
        store = SqliteUtilizationHistoryStore(
            tmp_path / "virt-history.db",
            max_raw_rows_per_platform=120,
            max_hourly_rows_per_platform=240,
        )
    yield store
    store.close()


@pytest.fixture(params=["memory", "sqlite"])
def stream_store(request: pytest.FixtureRequest, tmp_path: Path) -> VirtualizationStreamStore:
    if request.param == "memory":
        store: VirtualizationStreamStore = InMemoryVirtualizationStreamStore(max_events=25)
    else:
        store = SqliteVirtualizationStreamStore(tmp_path / "virt-stream.db", max_events=25)
    yield store
    store.close()


def test_history_store_rollups_retention_row_caps_and_delete(
    history_store: UtilizationHistoryStore,
) -> None:
    t0 = DEFAULT_EPOCH
    # Record 4 polls inside hour 0: CPU 20, 40, 60, 80 -> hourly average 50.0.
    for idx, cpu in enumerate((20.0, 40.0, 60.0, 80.0)):
        ts = t0 + timedelta(minutes=idx * 15)
        history_store.record_samples(
            (
                UtilizationSample(
                    platform_id="vpl_000001",
                    subject_kind=UtilizationSubjectKind.HOST,
                    subject_key="dc-east/cl-a/esx-01",
                    subject_name="esx-01",
                    datacenter="dc-east",
                    cluster="cl-a",
                    sampled_at=ts,
                    cpu_percent=cpu,
                    memory_percent=30.0,
                ),
                UtilizationSample(
                    platform_id="vpl_000002",
                    subject_kind=UtilizationSubjectKind.DATASTORE,
                    subject_key="dc-west/ds-01",
                    subject_name="ds-01",
                    datacenter="dc-west",
                    clusters=("cl-w",),
                    sampled_at=ts,
                    used_percent=70.0,
                ),
            ),
            now=ts,
            history_days=7,
        )

    # Same-timestamp upsert replaces the 4th point (80 -> 40) -> sum becomes 160 / 4 = 40.0.
    ts_last = t0 + timedelta(minutes=45)
    history_store.record_samples(
        (
            UtilizationSample(
                platform_id="vpl_000001",
                subject_kind=UtilizationSubjectKind.HOST,
                subject_key="dc-east/cl-a/esx-01",
                subject_name="esx-01",
                datacenter="dc-east",
                cluster="cl-a",
                sampled_at=ts_last,
                cpu_percent=40.0,
                memory_percent=30.0,
            ),
        ),
        now=ts_last,
        history_days=7,
    )

    counts = history_store.row_counts(platform_id="vpl_000001")
    assert counts.raw_rows == 4
    assert counts.hourly_rows == 1

    buckets = history_store.list_hourly(
        since=t0, until=t0 + timedelta(hours=1), platform_ids=("vpl_000001",)
    )
    assert len(buckets) == 1
    assert buckets[0].sample_count == 4
    assert buckets[0].cpu_percent == 40.0
    assert buckets[0].memory_percent == 30.0

    # Advance 25 hours: raw samples from hour 0 are pruned (< now - 24h), hourly bucket remains.
    t_25h = t0 + timedelta(hours=25)
    history_store.prune(now=t_25h, history_days=7)
    assert history_store.row_counts(platform_id="vpl_000001").raw_rows == 0
    assert history_store.row_counts(platform_id="vpl_000001").hourly_rows == 1

    # Advance past 7 days: hourly bucket is pruned too.
    t_8d = t0 + timedelta(days=8)
    history_store.prune(now=t_8d, history_days=7)
    assert history_store.row_counts(platform_id="vpl_000001").hourly_rows == 0

    # Verify hard per-platform raw row cap (configured at 120 in fixture).
    base = t0 + timedelta(days=10)
    for i in range(160):
        ts = base + timedelta(seconds=i * 10)
        history_store.record_samples(
            (
                UtilizationSample(
                    platform_id="vpl_000001",
                    subject_kind=UtilizationSubjectKind.HOST,
                    subject_key="dc-east/cl-a/esx-01",
                    subject_name="esx-01",
                    datacenter="dc-east",
                    cluster="cl-a",
                    sampled_at=ts,
                    cpu_percent=55.0,
                    memory_percent=45.0,
                ),
            ),
            now=ts,
            history_days=7,
        )
    capped = history_store.row_counts(platform_id="vpl_000001")
    assert capped.raw_rows == 120
    assert capped.hourly_rows <= 240

    # Purging vpl_000001 removes all its rows and leaves vpl_000002 untouched.
    history_store.record_samples(
        (
            UtilizationSample(
                platform_id="vpl_000002",
                subject_kind=UtilizationSubjectKind.DATASTORE,
                subject_key="dc-west/ds-01",
                subject_name="ds-01",
                datacenter="dc-west",
                sampled_at=base + timedelta(minutes=30),
                used_percent=62.0,
            ),
        ),
        now=base + timedelta(minutes=30),
        history_days=7,
    )
    history_store.delete_platform("vpl_000001")
    assert history_store.row_counts(platform_id="vpl_000001").total_rows == 0
    assert history_store.row_counts(platform_id="vpl_000002").total_rows == 2


def test_stream_store_monotonic_sequence_cap_and_delete(
    stream_store: VirtualizationStreamStore,
) -> None:
    assert stream_store.last_seq() == 0
    for i in range(30):
        pid = "vpl_000001" if i % 2 == 0 else "vpl_000002"
        rec = stream_store.append_poll(
            at=DEFAULT_EPOCH + timedelta(minutes=i),
            platform_id=pid,
            platform_name=f"Platform {pid}",
            platform_kind=PlatformKind.VCENTER,
            simulated=True,
            status=PlatformStatus.OK,
            succeeded=True,
            duration_ms=15,
            error_code=None,
            visible_tenant_vm_counts={"acme": 2} if pid == "vpl_000001" else {"globex": 1},
        )
        assert rec.seq == i + 1

    assert stream_store.last_seq() == 30
    retained = stream_store.list_after(after=0, limit=100)
    assert len(retained) == 25
    assert retained[0].seq == 6 and retained[-1].seq == 30

    stream_store.delete_platform("vpl_000001")
    after_del = stream_store.list_after(after=0, limit=100)
    assert all(r.platform_id == "vpl_000002" for r in after_del)
    # Sequence stays monotonic even after deleting a platform's events.
    nxt = stream_store.append_poll(
        at=DEFAULT_EPOCH + timedelta(hours=2),
        platform_id="vpl_000002",
        platform_name="Platform vpl_000002",
        platform_kind=PlatformKind.VCENTER,
        simulated=True,
        status=PlatformStatus.OK,
        succeeded=True,
        duration_ms=10,
        error_code=None,
        visible_tenant_vm_counts={},
    )
    assert nxt.seq == 31


def test_sqlite_history_and_stream_survive_reopen_and_detect_tampering(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "colocated.db"
    h_store = SqliteUtilizationHistoryStore(db_path)
    s_store = SqliteVirtualizationStreamStore(db_path)
    h_store.record_samples(
        (
            UtilizationSample(
                platform_id="vpl_000010",
                subject_kind=UtilizationSubjectKind.CLUSTER,
                subject_key="dc/cl-1",
                subject_name="cl-1",
                datacenter="dc",
                cluster="cl-1",
                sampled_at=DEFAULT_EPOCH,
                cpu_percent=44.0,
                memory_percent=55.0,
            ),
        ),
        now=DEFAULT_EPOCH,
    )
    s_store.append_poll(
        at=DEFAULT_EPOCH,
        platform_id="vpl_000010",
        platform_name="East",
        platform_kind=PlatformKind.VCENTER,
        simulated=True,
        status=PlatformStatus.OK,
        succeeded=True,
        duration_ms=12,
        error_code=None,
        visible_tenant_vm_counts={"acme": 1},
    )
    h_store.close()
    s_store.close()

    # Reopen and verify exact persistence.
    h2 = SqliteUtilizationHistoryStore(db_path)
    s2 = SqliteVirtualizationStreamStore(db_path)
    assert len(h2.list_raw(since=DEFAULT_EPOCH, until=DEFAULT_EPOCH)) == 1
    assert s2.last_seq() == 1
    h2.close()
    s2.close()

    # Tamper with stored document platform_id -> fail closed with InvariantViolationError.
    raw_db = sqlite3.connect(str(db_path))
    doc = json.loads(
        raw_db.execute("SELECT document FROM virtualization_utilization_raw").fetchone()[0]
    )
    doc["platform_id"] = "vpl_999999"
    raw_db.execute(
        "UPDATE virtualization_utilization_raw SET document = ?",
        (json.dumps(doc),),
    )
    sdoc = json.loads(
        raw_db.execute("SELECT document FROM virtualization_stream_events").fetchone()[0]
    )
    sdoc["platform_id"] = "vpl_999999"
    raw_db.execute(
        "UPDATE virtualization_stream_events SET document = ?",
        (json.dumps(sdoc),),
    )
    raw_db.commit()
    raw_db.close()

    h_bad = SqliteUtilizationHistoryStore(db_path)
    s_bad = SqliteVirtualizationStreamStore(db_path)
    with pytest.raises(InvariantViolationError) as herr:
        h_bad.list_raw(since=DEFAULT_EPOCH, until=DEFAULT_EPOCH)
    assert herr.value.code == "utilization_history_corrupt"
    with pytest.raises(InvariantViolationError) as serr:
        s_bad.list_after(after=0)
    assert serr.value.code == "virtualization_stream_corrupt"
    h_bad.close()
    s_bad.close()


# -- Criterion 1: Summary figures match snapshot values verbatim ----------------------


def test_c1_asset_summary_matches_snapshot_figures_overall_by_type_and_by_platform() -> None:
    services, clock = _build_env()
    try:
        admin = _platform_admin()
        east_reader = FakeVSphereMonitorReader(
            endpoint="vc-c1.lab.internal",
            clock=clock,
            product_version="8.0.2",
            datacenters=("dc-east",),
            resource_pool_count=4,
            clusters=(
                MonitorCluster(
                    name="cluster-a",
                    datacenter="dc-east",
                    host_count=2,
                    physical_cores=64,
                    cpu_capacity_mhz=160_000,
                    cpu_used_mhz=80_000,
                    cpu_usage_percent=50.0,
                    memory_capacity_mb=524_288,
                    memory_used_mb=262_144,
                    memory_usage_percent=50.0,
                ),
            ),
            hosts=(
                MonitorHost(
                    name="esx-01",
                    datacenter="dc-east",
                    cluster="cluster-a",
                    physical_cores=32,
                    cpu_capacity_mhz=80_000,
                    cpu_used_mhz=40_000,
                    cpu_usage_percent=50.0,
                    memory_total_mb=262_144,
                    memory_used_mb=131_072,
                    memory_usage_percent=50.0,
                    running_vms=1,
                    total_vms=2,
                ),
                MonitorHost(
                    name="esx-02",
                    datacenter="dc-east",
                    cluster="cluster-a",
                    physical_cores=32,
                    cpu_capacity_mhz=80_000,
                    cpu_used_mhz=40_000,
                    cpu_usage_percent=50.0,
                    memory_total_mb=262_144,
                    memory_used_mb=131_072,
                    memory_usage_percent=50.0,
                    running_vms=1,
                    total_vms=1,
                ),
                MonitorHost(
                    name="esx-standalone-03",
                    datacenter="dc-east",
                    cluster=None,
                    physical_cores=16,
                    cpu_capacity_mhz=40_000,
                    cpu_used_mhz=10_000,
                    cpu_usage_percent=25.0,
                    memory_total_mb=131_072,
                    memory_used_mb=32_768,
                    memory_usage_percent=25.0,
                    running_vms=0,
                    total_vms=0,
                ),
            ),
            datastores=(
                MonitorDatastore(
                    name="vsan-01",
                    datacenter="dc-east",
                    datastore_type="vsan",
                    capacity_bytes=10 * 1024**4,
                    free_bytes=6 * 1024**4,
                    used_bytes=4 * 1024**4,
                    used_percent=40.0,
                    clusters=("cluster-a",),
                ),
                MonitorDatastore(
                    name="local-03",
                    datacenter="dc-east",
                    datastore_type="VMFS",
                    capacity_bytes=2 * 1024**4,
                    free_bytes=1 * 1024**4,
                    used_bytes=1 * 1024**4,
                    used_percent=50.0,
                    clusters=(),
                ),
            ),
            vms=(
                MonitorVm(
                    moid="vm-1",
                    name="vm-running-1",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path="/dc-east/vm/lab",
                    datacenter="dc-east",
                    cluster="cluster-a",
                    host="esx-01",
                    vcpu=4,
                    memory_mb=8192,
                ),
                MonitorVm(
                    moid="vm-2",
                    name="vm-running-2",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path="/dc-east/vm/lab",
                    datacenter="dc-east",
                    cluster="cluster-a",
                    host="esx-02",
                    vcpu=8,
                    memory_mb=16384,
                ),
                MonitorVm(
                    moid="vm-3",
                    name="vm-off-3",
                    power_state=VmPowerState.POWERED_OFF,
                    folder_path="/dc-east/vm/lab",
                    datacenter="dc-east",
                    cluster="cluster-a",
                    host="esx-01",
                    vcpu=2,
                    memory_mb=4096,
                ),
            ),
        )
        east_id = _create_vcenter_platform(
            services,
            admin,
            name="East vCenter",
            endpoint="vc-c1.lab.internal",
            reader=east_reader,
        )

        # Poll mock site at t0, advance 60s, poll East vCenter at t0 + 60s.
        all_platforms = services.virtualization.list_platforms(admin)
        mock_plat = next(p for p in all_platforms if p.kind is PlatformKind.SIMULATED)
        services.virtualization.poll_platform(admin, mock_plat.id)
        clock.advance(60)
        polled_east_at = clock.now()
        services.virtualization.poll_platform(admin, east_id)

        summary = services.virtualization.asset_summary(admin)
        assert summary.overall is not None
        by_plat = {p.platform_id: p.summary for p in summary.by_platform}
        by_type = {t.kind: t.summary for t in summary.by_platform_type}

        east_sum = by_plat[east_id]
        assert east_sum.vcenter_count == 1
        assert east_sum.cluster_count == 1
        assert east_sum.resource_pool_count == 4
        assert east_sum.host_count == 3
        assert east_sum.clustered_host_count == 2
        assert east_sum.standalone_host_count == 1
        assert east_sum.datastore_count == 2
        assert east_sum.vm_count == 3
        assert east_sum.running_vm_count == 2
        assert east_sum.physical_cores == 80
        assert east_sum.memory_capacity_mb == 655_360
        assert east_sum.last_poll_at == polled_east_at
        assert by_type[PlatformKind.VCENTER] == east_sum

        mock_snap = services.virtualization.latest_snapshot(admin, mock_plat.id)
        assert mock_snap is not None
        mock_sum = by_plat[mock_plat.id]
        assert mock_sum.host_count == len(mock_snap.snapshot.hosts)
        assert mock_sum.cluster_count == len(mock_snap.snapshot.clusters)
        assert mock_sum.datastore_count == len(mock_snap.snapshot.datastores)
        assert mock_sum.physical_cores == sum(h.physical_cores for h in mock_snap.snapshot.hosts)
        assert mock_sum.memory_capacity_mb == sum(
            h.memory_total_mb for h in mock_snap.snapshot.hosts
        )

        # Overall equals exact sum across platforms and latest poll time.
        ov = summary.overall
        assert ov.platform_count == 2
        assert ov.vcenter_count == 1
        assert ov.host_count == east_sum.host_count + mock_sum.host_count
        assert (
            ov.clustered_host_count == east_sum.clustered_host_count + mock_sum.clustered_host_count
        )
        assert ov.standalone_host_count == 1
        assert ov.cluster_count == east_sum.cluster_count + mock_sum.cluster_count
        assert ov.resource_pool_count == east_sum.resource_pool_count + mock_sum.resource_pool_count
        assert ov.datastore_count == east_sum.datastore_count + mock_sum.datastore_count
        assert ov.vm_count == east_sum.vm_count + mock_sum.vm_count
        assert ov.running_vm_count == east_sum.running_vm_count + mock_sum.running_vm_count
        assert ov.physical_cores == east_sum.physical_cores + mock_sum.physical_cores
        assert ov.memory_capacity_mb == east_sum.memory_capacity_mb + mock_sum.memory_capacity_mb
        assert ov.last_poll_at == polled_east_at
    finally:
        services.close()


# -- Criterion 2: Chart ranges (1h, 24h, 7d, 30d), top-5, hourly averages, & retention -


@pytest.mark.parametrize("sqlite", [False, True])
def test_c2_chart_ranges_top5_hourly_rollups_live_retention_and_bounded_rows(
    tmp_path: Path,
    sqlite: bool,
) -> None:
    services, clock = _build_env(tmp_path=tmp_path, sqlite=sqlite, history_days=30)
    try:
        admin = _platform_admin()
        # 7 clusters with distinct utilization so top-5 ranking is strictly tested.
        clusters = tuple(
            MonitorCluster(
                name=f"cluster-{idx:02d}",
                datacenter="dc-hist",
                host_count=1,
                physical_cores=16,
                cpu_usage_percent=float(10 * idx),
                memory_usage_percent=float(80 - 5 * idx),
            )
            for idx in range(1, 8)
        )
        hosts = tuple(
            MonitorHost(
                name=f"esx-{idx:02d}",
                datacenter="dc-hist",
                cluster=f"cluster-{idx:02d}",
                physical_cores=16,
                cpu_usage_percent=float(10 * idx),
                memory_usage_percent=float(80 - 5 * idx),
            )
            for idx in range(1, 8)
        )
        reader = FakeVSphereMonitorReader(
            endpoint="vc-hist.lab.internal",
            clock=clock,
            datacenters=("dc-hist",),
            clusters=clusters,
            hosts=hosts,
            datastores=(
                MonitorDatastore(
                    name="ds-hist-01",
                    datacenter="dc-hist",
                    datastore_type="vsan",
                    capacity_bytes=1024**4,
                    free_bytes=400 * 1024**3,
                    used_bytes=624 * 1024**3,
                    used_percent=61.0,
                    clusters=("cluster-07",),
                ),
            ),
        )
        pid = _create_vcenter_platform(
            services,
            admin,
            name="History vCenter",
            endpoint="vc-hist.lab.internal",
            reader=reader,
        )

        # Phase 1: Poll once every 24h for 32 days (days 0..31 -> 32 polls, > 30d retention).
        for day in range(32):
            if day > 0:
                clock.advance(86_400)
            services.virtualization.execute_poll(pid)

        # Phase 2: Advance 23h, then poll 3 times in the final hour (0m, 20m, 40m).
        clock.advance(23 * 3600)
        services.virtualization.execute_poll(pid)  # -40m
        clock.advance(20 * 60)
        services.virtualization.execute_poll(pid)  # -20m
        clock.advance(20 * 60)
        services.virtualization.execute_poll(pid)  # now (0m)

        # 1h range: raw granularity, top 5 busiest clusters (cluster-07..cluster-03 for CPU),
        # each having the 3 raw points from the last hour!
        u_1h = services.virtualization.utilization(
            admin, chart_range=UtilizationRange.ONE_HOUR, platform_id=pid
        )
        assert u_1h.granularity is UtilizationGranularity.RAW
        assert [s.subject_name for s in u_1h.cpu_series] == [
            "cluster-07",
            "cluster-06",
            "cluster-05",
            "cluster-04",
            "cluster-03",
        ]
        assert u_1h.cpu_series[0].latest_value == 70.0
        assert all(len(s.points) == 3 for s in u_1h.cpu_series)
        # Memory top-5 is inverted (cluster-01 busiest at 75.0 down to cluster-05 at 55.0).
        assert [s.subject_name for s in u_1h.memory_series] == [
            "cluster-01",
            "cluster-02",
            "cluster-03",
            "cluster-04",
            "cluster-05",
        ]
        assert u_1h.memory_series[0].latest_value == 75.0

        # 24h range: raw granularity, includes the -23h40m poll + the 3 last-hour polls = 4 points.
        u_24h = services.virtualization.utilization(
            admin, chart_range=UtilizationRange.TWENTY_FOUR_HOURS, platform_id=pid
        )
        assert u_24h.granularity is UtilizationGranularity.RAW
        assert all(len(s.points) == 4 for s in u_24h.cpu_series)

        # 7d range: hourly granularity (last 7 days of polls).
        u_7d = services.virtualization.utilization(
            admin, chart_range=UtilizationRange.SEVEN_DAYS, platform_id=pid
        )
        assert u_7d.granularity is UtilizationGranularity.HOURLY
        assert all(len(s.points) == 8 for s in u_7d.cpu_series)

        # 30d range: hourly granularity; samples from day 0 & day 1 (>30d ago) were pruned!
        u_30d = services.virtualization.utilization(
            admin, chart_range=UtilizationRange.THIRTY_DAYS, platform_id=pid
        )
        assert u_30d.granularity is UtilizationGranularity.HOURLY
        assert all(len(s.points) == 31 for s in u_30d.cpu_series)

        # Assert bounded stored row count: 16 subjects (1 platform + 7 clusters + 7 hosts + 1 ds)
        # * 4 raw points within 24h = 64 raw rows; * 31 retained hourly buckets = 496 hourly rows.
        counts = services.virtualization.history.row_counts(platform_id=pid)
        assert counts.raw_rows == 16 * 4
        assert counts.hourly_rows == 16 * 31

        # Lowering virtualization_history_days live to 7 immediately prunes hourly rows > 7d!
        services.platform_settings.set_setting(
            admin,
            "virtualization_history_days",
            7,
        )
        counts_7d = services.virtualization.history.row_counts(platform_id=pid)
        assert counts_7d.hourly_rows == 16 * 8

        # Scoping to a single cluster resolves to host series inside that cluster.
        u_cluster = services.virtualization.utilization(
            admin,
            chart_range=UtilizationRange.ONE_HOUR,
            platform_id=pid,
            cluster="cluster-07",
        )
        assert u_cluster.subject_kind is UtilizationSubjectKind.HOST
        assert [s.subject_name for s in u_cluster.cpu_series] == ["esx-07"]

        # Deleting the platform purges all raw & hourly rows and stream events for pid.
        services.virtualization.delete_platform(admin, pid)
        assert services.virtualization.history.row_counts(platform_id=pid).total_rows == 0
    finally:
        services.close()


# -- Criterion 3: All 10 A4.4 issue rules fire and clear + live Settings thresholds ---


def test_c3_all_ten_issue_rules_fire_on_condition_and_clear_when_resolved() -> None:
    services, clock = _build_env()
    try:
        assert len(ISSUE_RULES) == 10
        admin = _platform_admin()
        acme_op = _tenant_operator("acme")

        # Launch an active instance on the shipped mock site so we have a real reservation_id
        # and configured range_folder (/dc-<site>/vm/cyber-range).
        inst_id, res_id = _launch_active_instance(services, clock, acme_op, title="Issue Rule Lab")
        site_name = services.inventory.sites[0].name

        # Build a vCenter linked to `site_name` so `range_folder` is configured on it.
        def make_snapshot_entities(
            *,
            host_state: HostConnectionState = HostConnectionState.CONNECTED,
            maintenance: bool = False,
            cpu_pct: float = 35.0,
            mem_pct: float = 40.0,
            ds_pct: float = 50.0,
            prov_vm_power: VmPowerState = VmPowerState.POWERED_ON,
            prov_tools: VmToolsStatus = VmToolsStatus.RUNNING,
            rogue_in_range_folder: bool = False,
        ) -> tuple[
            tuple[MonitorCluster, ...],
            tuple[MonitorHost, ...],
            tuple[MonitorDatastore, ...],
            tuple[MonitorVm, ...],
        ]:
            cl = (
                MonitorCluster(
                    name="cl-issues",
                    datacenter=f"dc-{site_name}",
                    host_count=1,
                    physical_cores=32,
                ),
            )
            ho = (
                MonitorHost(
                    name="esx-issues-01",
                    datacenter=f"dc-{site_name}",
                    cluster="cl-issues",
                    connection_state=host_state,
                    maintenance_mode=maintenance,
                    physical_cores=32,
                    cpu_usage_percent=cpu_pct,
                    memory_usage_percent=mem_pct,
                    running_vms=1,
                    total_vms=2,
                ),
            )
            ds = (
                MonitorDatastore(
                    name="ds-issues-01",
                    datacenter=f"dc-{site_name}",
                    datastore_type="vsan",
                    capacity_bytes=1000,
                    free_bytes=int(1000 - ds_pct * 10),
                    used_bytes=int(ds_pct * 10),
                    used_percent=ds_pct,
                    clusters=("cl-issues",),
                ),
            )
            vms_list = [
                MonitorVm(
                    moid="vm-prov-01",
                    name="acme-range-vm",
                    power_state=prov_vm_power,
                    folder_path=f"/dc-{site_name}/vm/cyber-range/{res_id}",
                    datacenter=f"dc-{site_name}",
                    cluster="cl-issues",
                    host="esx-issues-01",
                    vcpu=4,
                    memory_mb=8192,
                    tools_status=prov_tools,
                    reservation_id=res_id,
                ),
                MonitorVm(
                    moid="vm-outside-01",
                    name="infra-dns",
                    power_state=VmPowerState.POWERED_ON,
                    folder_path=f"/dc-{site_name}/vm/infrastructure",
                    datacenter=f"dc-{site_name}",
                    cluster="cl-issues",
                    host="esx-issues-01",
                    vcpu=2,
                    memory_mb=4096,
                    tools_status=VmToolsStatus.NOT_INSTALLED,
                    reservation_id=None,
                ),
            ]
            if rogue_in_range_folder:
                vms_list.append(
                    MonitorVm(
                        moid="vm-rogue-01",
                        name="stray-untagged-vm",
                        power_state=VmPowerState.POWERED_ON,
                        folder_path=f"/dc-{site_name}/vm/cyber-range/stray",
                        datacenter=f"dc-{site_name}",
                        cluster="cl-issues",
                        host="esx-issues-01",
                        vcpu=2,
                        memory_mb=4096,
                        reservation_id=None,
                    )
                )
            return cl, ho, ds, tuple(vms_list)

        cl0, ho0, ds0, vm0 = make_snapshot_entities()
        reader = FakeVSphereMonitorReader(
            endpoint="vc-issues.lab.internal",
            clock=clock,
            datacenters=(f"dc-{site_name}",),
            clusters=cl0,
            hosts=ho0,
            datastores=ds0,
            vms=vm0,
        )
        pid = _create_vcenter_platform(
            services,
            admin,
            name="Issues vCenter",
            endpoint="vc-issues.lab.internal",
            reader=reader,
            linked_site=site_name,
        )

        def active_codes() -> dict[IssueCode, IssueSeverity]:
            rep = services.virtualization.issues(admin, platform_id=pid)
            return {i.code: i.severity for i in rep.items}

        def swap_reader(
            cl: tuple[MonitorCluster, ...],
            ho: tuple[MonitorHost, ...],
            ds: tuple[MonitorDatastore, ...],
            vms_t: tuple[MonitorVm, ...],
        ) -> FakeVSphereMonitorReader:
            new_reader = FakeVSphereMonitorReader(
                endpoint="vc-issues.lab.internal",
                clock=clock,
                datacenters=(f"dc-{site_name}",),
                clusters=cl,
                hosts=ho,
                datastores=ds,
                vms=vms_t,
            )
            services.virtualization.readers.register_fake_reader(
                "vc-issues.lab.internal", new_reader
            )
            return new_reader

        # Clean baseline poll -> 0 issues!
        services.virtualization.poll_platform(admin, pid)
        assert active_codes() == {}

        # Rules 3..7, 9, 10: fire host_disconnected, host_in_maintenance, host_cpu_high,
        # host_memory_high, datastore_space_low, vm_tools_not_running, unmanaged_vm_in_range_folder.
        cl1, ho1, ds1, vm1 = make_snapshot_entities(
            host_state=HostConnectionState.DISCONNECTED,
            maintenance=True,
            cpu_pct=93.0,
            mem_pct=94.0,
            ds_pct=88.0,
            prov_vm_power=VmPowerState.POWERED_ON,
            prov_tools=VmToolsStatus.NOT_RUNNING,
            rogue_in_range_folder=True,
        )
        swap_reader(cl1, ho1, ds1, vm1)
        services.virtualization.poll_platform(admin, pid)
        fired = active_codes()
        assert fired == {
            IssueCode.HOST_DISCONNECTED: IssueSeverity.ERROR,
            IssueCode.HOST_IN_MAINTENANCE: IssueSeverity.INFO,
            IssueCode.HOST_CPU_HIGH: IssueSeverity.WARNING,
            IssueCode.HOST_MEMORY_HIGH: IssueSeverity.WARNING,
            IssueCode.DATASTORE_SPACE_LOW: IssueSeverity.WARNING,
            IssueCode.VM_TOOLS_NOT_RUNNING: IssueSeverity.INFO,
            IssueCode.UNMANAGED_VM_IN_RANGE_FOLDER: IssueSeverity.WARNING,
        }

        # Live threshold change in Settings raises CPU/Mem/Datastore thresholds to 98% ->
        # host_cpu_high, host_memory_high, and datastore_space_low clear immediately without poll!
        services.platform_settings.set_setting(
            admin,
            "virtualization_issue_thresholds",
            {
                "host_cpu_percent": 98,
                "host_memory_percent": 98,
                "datastore_used_percent": 98,
            },
        )
        after_thresh = active_codes()
        assert IssueCode.HOST_CPU_HIGH not in after_thresh
        assert IssueCode.HOST_MEMORY_HIGH not in after_thresh
        assert IssueCode.DATASTORE_SPACE_LOW not in after_thresh

        # Reset thresholds back to defaults (90 / 90 / 85) -> those three fire again!
        services.platform_settings.reset_setting(admin, "virtualization_issue_thresholds")
        assert IssueCode.HOST_CPU_HIGH in active_codes()
        assert IssueCode.HOST_MEMORY_HIGH in active_codes()
        assert IssueCode.DATASTORE_SPACE_LOW in active_codes()

        # Rule 8: vm_powered_off_in_active_instance fires when provisioned VM is off in active
        # instance, and all previous host/ds/tools/rogue conditions clear when restored.
        cl2, ho2, ds2, vm2 = make_snapshot_entities(
            prov_vm_power=VmPowerState.POWERED_OFF,
            prov_tools=VmToolsStatus.NOT_RUNNING,
        )
        swap_reader(cl2, ho2, ds2, vm2)
        services.virtualization.poll_platform(admin, pid)
        assert active_codes() == {
            IssueCode.VM_POWERED_OFF_IN_ACTIVE_INSTANCE: IssueSeverity.WARNING,
        }

        # Suspending the owning instance clears vm_powered_off_in_active_instance!
        services.instances.suspend("acme", inst_id, actor=acme_op.id)
        assert active_codes() == {}

        # Resume instance -> active again -> fires again; power VM back on -> clears!
        services.instances.resume("acme", inst_id, actor=acme_op.id)
        assert active_codes() == {
            IssueCode.VM_POWERED_OFF_IN_ACTIVE_INSTANCE: IssueSeverity.WARNING,
        }
        reader = swap_reader(cl0, ho0, ds0, vm0)
        services.virtualization.poll_platform(admin, pid)
        assert active_codes() == {}

        # Rules 1 & 2: 1st failed poll fires platform_unreachable; 2nd failed poll in a row
        # adds platform_stale; next successful poll clears both!
        reader.fail_snapshot(MONITOR_UNREACHABLE)
        services.virtualization.poll_platform(admin, pid)
        assert active_codes() == {
            IssueCode.PLATFORM_UNREACHABLE: IssueSeverity.ERROR,
        }

        services.virtualization.poll_platform(admin, pid)
        assert active_codes() == {
            IssueCode.PLATFORM_UNREACHABLE: IssueSeverity.ERROR,
            IssueCode.PLATFORM_STALE: IssueSeverity.WARNING,
        }

        reader.fail_snapshot(None)
        services.virtualization.poll_platform(admin, pid)
        assert active_codes() == {}
    finally:
        services.close()


# -- Criterion 4 & 7: 10,000-VM O(1) store-call budget & text-screened events ---------


def test_c4_and_c7_ten_thousand_vms_answer_within_fixed_o1_store_call_budget() -> None:
    class StoreProxy:
        def __init__(self, label: str, target: Any, log: list[str]) -> None:
            self._label = label
            self._target = target
            self._log = log

        def __getattr__(self, name: str) -> Any:
            attr = getattr(self._target, name)
            if not callable(attr):
                return attr

            def counted(*args: Any, **kwargs: Any) -> Any:
                self._log.append(f"{self._label}.{name}")
                return attr(*args, **kwargs)

            return counted

    def measure_at(vm_total: int) -> tuple[int, int]:
        services, clock = _build_env()
        try:
            admin = _platform_admin()
            acme_op = _tenant_operator("acme", "usr_acme_op")
            globex_op = _tenant_operator("globex", "usr_globex_op")
            acme_iid, acme_res = _launch_active_instance(
                services, clock, acme_op, title="ACME Scale"
            )
            _glob_iid, glob_res = _launch_active_instance(
                services, clock, globex_op, title="Globex Scale"
            )

            vms = []
            for idx in range(vm_total):
                if idx % 3 == 0:
                    res = acme_res
                elif idx % 3 == 1:
                    res = glob_res
                else:
                    res = None
                vms.append(
                    MonitorVm(
                        moid=f"vm-{idx:05d}",
                        name=f"workload-{idx:05d}",
                        power_state=(
                            VmPowerState.POWERED_ON if idx % 4 != 0 else VmPowerState.POWERED_OFF
                        ),
                        folder_path=f"/dc-scale/vm/pool-{idx % 10}",
                        datacenter="dc-scale",
                        cluster=f"cl-{idx % 2}",
                        host=f"esx-{idx % 5:02d}",
                        vcpu=(idx % 8) + 1,
                        memory_mb=((idx % 8) + 1) * 1024,
                        storage_provisioned_bytes=40 * 1024**3,
                        storage_used_bytes=((idx % 20) + 1) * 1024**3,
                        running_seconds=(idx * 30) if idx % 4 != 0 else None,
                        reservation_id=res,
                    )
                )

            reader = FakeVSphereMonitorReader(
                endpoint="vc-scale.lab.internal",
                clock=clock,
                datacenters=("dc-scale",),
                vms=tuple(vms),
                alarms=(
                    MonitorAlarm(
                        alarm_key="a-1",
                        entity_kind="host",
                        entity_name="esx-00",
                        name="High latency",
                        severity=AlarmSeverity.ERROR,
                        triggered_at=clock.now(),
                    ),
                ),
            )
            # Plant event with credential-shaped text to prove screening (c7).
            reader.plant_event(
                occurred_at=clock.now(),
                level=EventLevel.WARNING,
                entity_kind="host",
                entity_name="esx-01",
                event_id="ev-secret",
                message=f"Login token={MARKER_SECRET} secret://vcenter/t76/east rejected",
            )
            pid = _create_vcenter_platform(
                services,
                admin,
                name="Scale vCenter",
                endpoint="vc-scale.lab.internal",
                reader=reader,
            )
            services.virtualization.poll_platform(admin, pid)

            calls: list[str] = []
            services.virtualization.store = StoreProxy(  # type: ignore[assignment]
                "virt_platforms", services.virtualization.store, calls
            )
            services.virtualization.snapshots = StoreProxy(  # type: ignore[assignment]
                "virt_snapshots", services.virtualization.snapshots, calls
            )
            services.instances._store = StoreProxy("instances", services.instances._store, calls)
            services.reservations._store = StoreProxy(
                "reservations", services.reservations._store, calls
            )
            services.workflow_store._inner = StoreProxy(
                "workflow", services.workflow_store._inner, calls
            )
            services.scenarios._store = StoreProxy("scenarios", services.scenarios._store, calls)

            calls.clear()
            rows = services.virtualization.query_vm_rows(
                admin,
                platform_id=pid,
                cluster="cl-0",
                host="esx-00",
                power_state=VmPowerState.POWERED_ON,
                tenant="acme",
                instance_id=acme_iid,
                managed=True,
            )
            admin_calls = len(calls)
            assert all(r.managed and r.tenant == "acme" and r.instance_id == acme_iid for r in rows)

            calls.clear()
            tenant_rows = services.virtualization.query_vm_rows(acme_op, platform_id=pid)
            tenant_calls = len(calls)
            assert all(r.managed and r.tenant == "acme" for r in tenant_rows)

            # Verify event text screening removed marker secret and secret:// reference (c7).
            evs = services.virtualization.alarms_and_events(admin, platform_id=pid)
            assert len(evs.events) == 1
            assert MARKER_SECRET not in evs.events[0].message
            assert "secret://" not in evs.events[0].message
            return admin_calls, tenant_calls
        finally:
            services.close()

    calls_20 = measure_at(20)
    calls_10000 = measure_at(10_000)
    # Exact same O(1) store-call count at 10,000 VMs as at 20 VMs, strictly <= 10 calls!
    assert calls_10000 == calls_20
    assert calls_10000[0] <= 10
    assert calls_10000[1] <= 10
