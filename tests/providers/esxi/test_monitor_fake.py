"""T74 criterion 1: FakeVSphereMonitorReader planted A4.4 inventory, deterministic & sorted."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from cyberrange.domain import (
    FixedClock,
    SequentialIdFactory,
    canonical_hash,
)
from cyberrange.providers.esxi import (
    MONITOR_AUTH_FAILED,
    MONITOR_NOT_CONNECTED,
    MONITOR_NOT_VCENTER,
    MONITOR_TIMEOUT,
    AlarmSeverity,
    EventLevel,
    FakeVSphereClient,
    FakeVSphereMonitorReader,
    HostConnectionState,
    HostPowerState,
    MonitorAlarm,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorVm,
    VmPowerState,
    VmToolsStatus,
    VSphereMonitorError,
    VSphereMonitorReader,
    VSphereMonitorSnapshot,
)
from cyberrange.providers.esxi.testing import esxi_config


def _build_reader(clock: FixedClock, *, reversed_order: bool = False) -> FakeVSphereMonitorReader:
    now = clock.now()
    reader = FakeVSphereMonitorReader(
        endpoint="vcenter-east.lab.internal",
        clock=clock,
        product_version="8.0.2",
        product_name="VMware vCenter Server 8.0.2",
        instance_uuid="vc-fake-01",
        datacenters=("dc-west", "dc-east") if reversed_order else ("dc-east", "dc-west"),
        resource_pool_count=3,
        max_alarms=2,
        max_events=2,
    )

    clusters = [
        MonitorCluster(
            name="cluster-a",
            datacenter="dc-east",
            host_count=2,
            physical_cores=64,
            cpu_capacity_mhz=153_600,
            cpu_used_mhz=38_400,
            cpu_usage_percent=25.0,
            memory_capacity_mb=524_288,
            memory_used_mb=131_072,
            memory_usage_percent=25.0,
        ),
        MonitorCluster(
            name="cluster-b",
            datacenter="dc-east",
            host_count=1,
            physical_cores=32,
            cpu_capacity_mhz=76_800,
            cpu_used_mhz=19_200,
            cpu_usage_percent=25.0,
            memory_capacity_mb=262_144,
            memory_used_mb=65_536,
            memory_usage_percent=25.0,
        ),
    ]
    hosts = [
        MonitorHost(
            name="esx-01",
            datacenter="dc-east",
            cluster="cluster-a",
            connection_state=HostConnectionState.CONNECTED,
            power_state=HostPowerState.POWERED_ON,
            maintenance_mode=False,
            esxi_version="8.0.2",
            cpu_model="Intel Xeon Gold 6338",
            cpu_sockets=2,
            physical_cores=32,
            logical_threads=64,
            cpu_capacity_mhz=76_800,
            cpu_used_mhz=38_400,
            cpu_usage_percent=50.0,
            memory_total_mb=262_144,
            memory_used_mb=131_072,
            memory_usage_percent=50.0,
            uptime_seconds=5_270_400,
        ),
        MonitorHost(
            name="esx-02",
            datacenter="dc-east",
            cluster="cluster-a",
            connection_state=HostConnectionState.CONNECTED,
            power_state=HostPowerState.POWERED_ON,
            maintenance_mode=True,
            esxi_version="8.0.2",
            cpu_model="Intel Xeon Gold 6338",
            cpu_sockets=2,
            physical_cores=32,
            logical_threads=64,
            cpu_capacity_mhz=76_800,
            cpu_used_mhz=0,
            cpu_usage_percent=0.0,
            memory_total_mb=262_144,
            memory_used_mb=4096,
            memory_usage_percent=1.56,
            uptime_seconds=86_400,
        ),
    ]
    datastores = [
        MonitorDatastore(
            name="ds-01",
            datacenter="dc-east",
            datastore_type="VMFS",
            capacity_bytes=8_000_000_000_000,
            free_bytes=6_000_000_000_000,
            used_bytes=2_000_000_000_000,
            used_percent=25.0,
            accessible=True,
            clusters=("cluster-b", "cluster-a"),
        ),
        MonitorDatastore(
            name="ds-02",
            datacenter="dc-east",
            datastore_type="NFS41",
            capacity_bytes=4_000_000_000_000,
            free_bytes=1_000_000_000_000,
            used_bytes=3_000_000_000_000,
            used_percent=75.0,
            accessible=True,
            clusters=("cluster-a",),
        ),
    ]
    vms = [
        MonitorVm(
            moid="vm-101",
            name="web-01",
            power_state=VmPowerState.POWERED_ON,
            folder_path="/dc-east/vm/cyber-range/cr-res_000001",
            datacenter="dc-east",
            cluster="cluster-a",
            host="esx-01",
            resource_pool="cr-res_000001-pool",
            vcpu=4,
            memory_mb=8192,
            storage_provisioned_bytes=40_000_000_000,
            storage_used_bytes=12_000_000_000,
            powered_on_since=now - timedelta(hours=3),
            guest_os_family="linuxGuest",
            tools_status=VmToolsStatus.RUNNING,
            reservation_id="res_000001",
        ),
        MonitorVm(
            moid="vm-202",
            name="unmanaged-util",
            power_state=VmPowerState.POWERED_OFF,
            folder_path="/dc-east/vm/ops",
            datacenter="dc-east",
            cluster="cluster-a",
            host="esx-01",
            resource_pool="Resources",
            vcpu=2,
            memory_mb=4096,
            storage_provisioned_bytes=20_000_000_000,
            storage_used_bytes=8_000_000_000,
            powered_on_since=None,
            guest_os_family="windowsGuest",
            tools_status=VmToolsStatus.NOT_RUNNING,
            reservation_id=None,
        ),
        MonitorVm(
            moid="vm-tmpl-ubuntu",
            name="ubuntu-22.04:22.04",
            power_state=VmPowerState.POWERED_OFF,
            folder_path="/dc-east/vm/templates",
            datacenter="dc-east",
            cluster="cluster-a",
            host="esx-01",
            resource_pool="Resources",
            vcpu=2,
            memory_mb=2048,
            storage_provisioned_bytes=10_000_000_000,
            storage_used_bytes=4_000_000_000,
        ),
    ]
    alarms = [
        MonitorAlarm(
            alarm_key="a-1",
            entity_kind="host",
            entity_name="esx-01",
            name="Host CPU high",
            severity=AlarmSeverity.WARNING,
            triggered_at=now - timedelta(minutes=10),
        ),
        MonitorAlarm(
            alarm_key="a-2",
            entity_kind="datastore",
            entity_name="ds-02",
            name="Datastore disk usage",
            severity=AlarmSeverity.ERROR,
            triggered_at=now - timedelta(minutes=2),
        ),
        MonitorAlarm(
            alarm_key="a-3",
            entity_kind="vm",
            entity_name="web-01",
            name="Old alarm trimmed by max_alarms",
            severity=AlarmSeverity.WARNING,
            triggered_at=now - timedelta(hours=1),
        ),
    ]
    events = [
        (now - timedelta(minutes=30), EventLevel.INFO, "Old event trimmed", "vm", "web-01", "1"),
        (
            now - timedelta(minutes=5),
            EventLevel.WARNING,
            "Maintenance entered",
            "host",
            "esx-02",
            "2",
        ),
        (
            now - timedelta(minutes=1),
            EventLevel.ERROR,
            "Login failed for svc:HiddenPass123!@vc.lab",
            "host",
            "esx-01",
            "3",
        ),
    ]

    if reversed_order:
        clusters.reverse()
        hosts.reverse()
        datastores.reverse()
        vms.reverse()
        alarms.reverse()
        events.reverse()

    for c in clusters:
        reader.plant_cluster(c)
    for h in hosts:
        reader.plant_host(h)
    for d in datastores:
        reader.plant_datastore(d)
    for v in vms:
        reader.plant_vm(v)
    reader.plant_template("ubuntu-22.04:22.04")
    for a in alarms:
        reader.plant_alarm(a)
    for ts, lvl, msg, ek, en, eid in events:
        reader.plant_event(
            occurred_at=ts,
            level=lvl,
            message=msg,
            entity_kind=ek,
            entity_name=en,
            event_id=eid,
        )
    return reader


def test_fake_reader_returns_every_a4_4_field_deterministically_and_sorted() -> None:
    clock = FixedClock()
    clock.advance(10_800)  # +3h so powered_on_since is valid UTC
    reader_a = _build_reader(clock, reversed_order=False)
    reader_b = _build_reader(clock, reversed_order=True)
    assert isinstance(reader_a, VSphereMonitorReader)

    about = reader_a.connect()
    reader_b.connect()
    assert about.api_type == "VirtualCenter"
    assert about.version == "8.0.2"

    snap_a = reader_a.snapshot()
    snap_b = reader_b.snapshot()

    # Deterministic equality & canonical hash regardless of insertion order.
    assert snap_a == snap_b
    assert canonical_hash(snap_a) == canonical_hash(snap_b)
    assert VSphereMonitorSnapshot.from_json(snap_a.to_json()) == snap_a

    # Platform metadata
    assert snap_a.endpoint == "vcenter-east.lab.internal"
    assert snap_a.platform.api_type == "VirtualCenter"
    assert snap_a.product_version == "8.0.2"
    assert snap_a.polled_at == clock.now()
    assert snap_a.partial is False
    assert snap_a.simulated is True
    assert snap_a.datacenters == ("dc-east", "dc-west")
    assert snap_a.resource_pool_count == 3

    # Clusters sorted
    assert [c.name for c in snap_a.clusters] == ["cluster-a", "cluster-b"]
    c0 = snap_a.clusters[0]
    assert (c0.datacenter, c0.host_count, c0.physical_cores) == ("dc-east", 2, 64)
    assert (c0.cpu_capacity_mhz, c0.cpu_used_mhz, c0.cpu_usage_percent) == (153_600, 38_400, 25.0)
    assert (c0.memory_capacity_mb, c0.memory_used_mb, c0.memory_usage_percent) == (
        524_288,
        131_072,
        25.0,
    )

    # Hosts sorted & VM counts exclude planted template
    assert [h.name for h in snap_a.hosts] == ["esx-01", "esx-02"]
    h0 = snap_a.hosts[0]
    assert h0.connection_state is HostConnectionState.CONNECTED
    assert h0.power_state is HostPowerState.POWERED_ON
    assert h0.maintenance_mode is False
    assert h0.esxi_version == "8.0.2"
    assert h0.cpu_model == "Intel Xeon Gold 6338"
    assert (h0.cpu_sockets, h0.physical_cores, h0.logical_threads) == (2, 32, 64)
    assert (h0.running_vms, h0.total_vms) == (1, 2)
    assert h0.uptime_seconds == 5_270_400

    # Datastores sorted with sorted cluster memberships
    assert [d.name for d in snap_a.datastores] == ["ds-01", "ds-02"]
    assert snap_a.datastores[0].clusters == ("cluster-a", "cluster-b")
    assert snap_a.datastores[0].used_percent == 25.0
    assert snap_a.datastores[0].accessible is True

    # VMs sorted; template excluded; running_seconds derived from powered_on_since
    assert [v.name for v in snap_a.vms] == ["web-01", "unmanaged-util"]
    web = snap_a.vms[0]
    assert web.reservation_id == "res_000001"
    assert web.folder_path == "/dc-east/vm/cyber-range/cr-res_000001"
    assert web.running_seconds == 10_800
    assert web.tools_status is VmToolsStatus.RUNNING
    assert web.guest_os_family == "linuxGuest"
    assert (web.vcpu, web.memory_mb) == (4, 8192)
    assert (web.storage_used_bytes, web.storage_provisioned_bytes) == (
        12_000_000_000,
        40_000_000_000,
    )
    unmanaged = snap_a.vms[1]
    assert unmanaged.reservation_id is None
    assert unmanaged.running_seconds is None

    # Triggered alarms & recent events bounded to 2, newest first, message screened
    assert [a.alarm_key for a in snap_a.alarms] == ["a-2", "a-1"]
    assert [e.event_id for e in snap_a.events] == ["3", "2"]
    assert "HiddenPass123!" not in snap_a.events[0].message
    assert "[redacted]" in snap_a.events[0].message

    # Frozen immutability
    with pytest.raises(ValidationError):
        snap_a.platform.partial = True  # type: ignore[misc]
    with pytest.raises(ValidationError):
        snap_a.vms = ()  # type: ignore[misc]


def test_fake_reader_shares_fake_vsphere_client_without_mutating_it() -> None:
    clock = FixedClock()
    ids = SequentialIdFactory()
    cfg = esxi_config()
    client = FakeVSphereClient(cfg, site="lab-east", ids=ids)
    client.connect()

    folder = client.create_folder(
        name="cr-res_000001",
        reservation_id="res_000001",
        tenant="acme",
        key="k-folder",
        request_hash="sha256:" + "0" * 64,
    )
    pool = client.create_resource_pool(
        name="cr-res_000001-pool",
        reservation_id="res_000001",
        tenant="acme",
        key="k-pool",
        request_hash="sha256:" + "0" * 64,
    )
    tmpl = client.find_template("ubuntu-22.04")
    vm = client.clone_vm(
        name="app-01",
        template=tmpl,
        folder=folder.id,
        resource_pool=pool.id,
        reservation_id="res_000001",
        tenant="acme",
        key="k-vm",
        request_hash="sha256:" + "0" * 64,
        attributes={"cpu": 4, "memory_mb": 4096},
    )
    client.set_power(vm.id, running=True, power="on")
    client.plant_foreign(kind="vm", name="stray-vm")
    prior_calls = list(client.calls)

    reader = FakeVSphereMonitorReader.from_fake_client(client, clock=clock)
    reader.connect()
    snap = reader.snapshot()

    assert client.calls == prior_calls  # zero mutations on FakeVSphereClient
    assert snap.simulated is True
    assert [v.name for v in snap.vms] == ["stray-vm", "app-01"]
    provisioned = next(v for v in snap.vms if v.name == "app-01")
    assert provisioned.reservation_id == "res_000001"
    assert provisioned.folder_path == "/dc-east/vm/cyber-range/cr-res_000001"
    assert provisioned.resource_pool == "cr-res_000001-pool"
    assert provisioned.power_state is VmPowerState.POWERED_ON
    stray = next(v for v in snap.vms if v.name == "stray-vm")
    assert stray.reservation_id is None


def test_fake_reader_error_and_partial_modes() -> None:
    clock = FixedClock()
    standalone = FakeVSphereMonitorReader(clock=clock, is_vcenter=False)
    with pytest.raises(VSphereMonitorError) as not_vc:
        standalone.connect()
    assert not_vc.value.code == MONITOR_NOT_VCENTER

    reader = FakeVSphereMonitorReader(clock=clock)
    with pytest.raises(VSphereMonitorError) as not_conn:
        reader.snapshot()
    assert not_conn.value.code == MONITOR_NOT_CONNECTED

    reader.fail_connect(MONITOR_AUTH_FAILED)
    with pytest.raises(VSphereMonitorError) as auth_err:
        reader.connect()
    assert auth_err.value.code == MONITOR_AUTH_FAILED

    reader.fail_connect(None)
    reader.connect()
    reader.fail_snapshot(MONITOR_TIMEOUT)
    with pytest.raises(VSphereMonitorError) as snap_err:
        reader.snapshot()
    assert snap_err.value.code == MONITOR_TIMEOUT

    reader.fail_snapshot(None)
    reader.set_partial(True)
    assert reader.snapshot().partial is True
