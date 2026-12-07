"""T74 criteria 2-5: PyVmomiMonitorReader mapping, strict read-only allow-list, error/secret
safety, pagination/timeout partial snapshots, lazy import, and live-gate checks."""

from __future__ import annotations

import inspect
import logging
import ssl
import subprocess
import sys
import textwrap
import traceback
import types
from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.domain import DomainValidationError, FixedClock, SecretRef
from cyberrange.providers.esxi import (
    LIVE_MONITOR_CREDENTIAL_REF_VAR,
    LIVE_MONITOR_ENDPOINT_VAR,
    LIVE_MONITOR_OPT_IN,
    MONITOR_AUTH_FAILED,
    MONITOR_NOT_CONNECTED,
    MONITOR_NOT_VCENTER,
    MONITOR_TIMEOUT,
    MONITOR_TLS_FAILED,
    MONITOR_UNREACHABLE,
    READ_ONLY_VSPHERE_CALLS,
    AboutInfo,
    AlarmSeverity,
    EventLevel,
    FakeVSphereMonitorReader,
    HostConnectionState,
    HostPowerState,
    PyVmomiClient,
    PyVmomiMonitorReader,
    VmPowerState,
    VmToolsStatus,
    VSphereCredentials,
    VSphereMonitorError,
    VSphereMonitorReader,
    env_var_names,
    live_vcenter_monitor_gate,
)
from cyberrange.providers.esxi.pyvmomi_client import _Bound
from cyberrange.providers.esxi.testing import esxi_config

from .stub_vsphere import (
    CallRecorder,
    StubInvalidLogin,
    StubNoPermission,
    StubServiceInstance,
    StubVirtualMachine,
    build_sample_vcenter_world,
    install_pyvmomi_stub,
)

ROOT = Path(__file__).resolve().parents[3]
MARKER_SECRET = "MARKER_VC_SECRET_991827_DO_NOT_LEAK"


# -- lazy import without pyVmomi ------------------------------------------------------


def test_monitor_imports_lazily_without_pyvmomi() -> None:
    header = "import sys\nsys.path.insert(0, " + repr(str(ROOT / "src")) + ")\n"
    script = header + textwrap.dedent(
        """
        import importlib.abc

        class BlockPyVmomi(importlib.abc.MetaPathFinder):
            def find_spec(self, name, path, target=None):
                if name.split(".")[0] in {"pyVmomi", "pyVim"}:
                    raise ModuleNotFoundError(name)
                return None

        sys.meta_path.insert(0, BlockPyVmomi())

        from cyberrange.providers.esxi import (
            MONITOR_PYVMOMI_UNAVAILABLE,
            FakeVSphereMonitorReader,
            PyVmomiMonitorReader,
            VSphereCredentials,
            VSphereMonitorError,
        )

        # Fake reader works completely without pyVmomi.
        fake = FakeVSphereMonitorReader()
        fake.connect()
        assert fake.snapshot().simulated is True

        # PyVmomiMonitorReader constructs without importing pyVmomi, and fails closed
        # with stable code pyvmomi_unavailable only when connect() is called.
        real = PyVmomiMonitorReader(
            endpoint="vcenter.lab.internal",
            credentials=lambda: VSphereCredentials(username="svc", password="redacted"),
        )
        try:
            real.connect()
        except VSphereMonitorError as err:
            assert err.code == MONITOR_PYVMOMI_UNAVAILABLE, err.code
            print("LAZY-MONITOR-OK")
        else:
            raise SystemExit("connect() did not require pyVmomi")
        """
    )
    result = subprocess.run(
        [sys.executable, "-E", "-s", "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "LAZY-MONITOR-OK" in result.stdout


# -- criterion 2: full field mapping & resilience on stubbed ServiceInstance ----------


def test_pyvmomi_reader_maps_every_a4_4_field_and_handles_disconnected_host_and_missing_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    clock.advance(43_200)  # 2026-01-01T12:00:00Z
    world = build_sample_vcenter_world(now=clock.now())
    install_pyvmomi_stub(monkeypatch, world.recorder)

    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=world.service_instance,
        clock=clock,
    )
    assert isinstance(reader, VSphereMonitorReader)

    about = reader.connect()
    assert about == AboutInfo(
        api_type="VirtualCenter", version="8.0.2", instance_uuid="vc-uuid-east-01"
    )

    snap = reader.snapshot()

    # Platform metadata
    assert snap.endpoint == "vcenter-east.lab.internal"
    assert snap.platform.api_type == "VirtualCenter"
    assert snap.product_version == "8.0.2"
    assert "VMware vCenter Server 8.0.2" in snap.platform.product_name
    assert snap.platform.instance_uuid == "vc-uuid-east-01"
    assert snap.polled_at == clock.now()
    assert snap.partial is False
    assert snap.simulated is False
    assert snap.datacenters == ("dc-east",)
    # Implicit 'Resources' root pools excluded; 'cyber-range' + 'cr-res_000001-pool' counted
    assert snap.resource_pool_count == 2

    # Clusters
    assert len(snap.clusters) == 1
    cluster = snap.clusters[0]
    assert cluster.name == "range-cluster-a"
    assert cluster.datacenter == "dc-east"
    assert cluster.host_count == 2
    assert cluster.physical_cores == 64
    assert cluster.cpu_capacity_mhz == 153_600
    assert cluster.cpu_used_mhz == 38_400
    assert cluster.cpu_usage_percent == 25.0
    assert cluster.memory_capacity_mb == 512 * 1024
    assert cluster.memory_used_mb == 131_072
    assert cluster.memory_usage_percent == 25.0

    # ESXi Hosts (connected, disconnected without hardware/stats, and standalone maintenance)
    hosts_by_name = {h.name: h for h in snap.hosts}
    assert set(hosts_by_name) == {
        "esx-01.lab.internal",
        "esx-02.lab.internal",
        "esx-solo.lab.internal",
    }

    esx01 = hosts_by_name["esx-01.lab.internal"]
    assert esx01.datacenter == "dc-east"
    assert esx01.cluster == "range-cluster-a"
    assert esx01.connection_state is HostConnectionState.CONNECTED
    assert esx01.power_state is HostPowerState.POWERED_ON
    assert esx01.maintenance_mode is False
    assert esx01.esxi_version == "8.0.2"
    assert esx01.cpu_model == "Intel(R) Xeon(R) Gold 6338 CPU @ 2.00GHz"
    assert (esx01.cpu_sockets, esx01.physical_cores, esx01.logical_threads) == (2, 32, 64)
    assert esx01.cpu_usage_percent == 50.0
    assert (esx01.memory_total_mb, esx01.memory_used_mb, esx01.memory_usage_percent) == (
        256 * 1024,
        131_072,
        50.0,
    )
    assert esx01.uptime_seconds == 5_270_400
    # 3 non-template VMs on esx-01 (web-01, db-01 running; legacy-ad off); template excluded.
    assert (esx01.running_vms, esx01.total_vms) == (2, 3)

    esx02 = hosts_by_name["esx-02.lab.internal"]
    assert esx02.cluster == "range-cluster-a"
    assert esx02.connection_state is HostConnectionState.DISCONNECTED
    assert esx02.power_state is HostPowerState.UNKNOWN
    assert esx02.esxi_version == ""
    assert esx02.cpu_model == ""
    assert esx02.uptime_seconds is None
    assert (esx02.cpu_usage_percent, esx02.memory_usage_percent) == (0.0, 0.0)

    esx_solo = hosts_by_name["esx-solo.lab.internal"]
    assert esx_solo.datacenter == "dc-east"
    assert esx_solo.cluster is None  # standalone host under vCenter
    assert esx_solo.maintenance_mode is True

    # Datastores
    ds_by_name = {d.name: d for d in snap.datastores}
    assert set(ds_by_name) == {"ds-nvme-01", "ds-archive-01"}
    ds01 = ds_by_name["ds-nvme-01"]
    assert ds01.datacenter == "dc-east"
    assert ds01.datastore_type == "VMFS"
    assert ds01.capacity_bytes == 10_000 * 1024**3
    assert ds01.free_bytes == 6_000 * 1024**3
    assert ds01.used_bytes == 4_000 * 1024**3
    assert ds01.used_percent == 40.0
    assert ds01.accessible is True
    assert ds01.clusters == ("range-cluster-a",)

    ds02 = ds_by_name["ds-archive-01"]
    assert ds02.datastore_type == "NFS41"
    assert ds02.accessible is False
    assert ds02.clusters == ()  # mounted only on standalone host

    # VMs: template excluded; folder path, committed+uncommitted, bootTime, tools, reservation.
    vms_by_name = {v.name: v for v in snap.vms}
    assert set(vms_by_name) == {"web-01", "db-01", "legacy-ad"}
    assert "ubuntu-22.04:22.04" not in vms_by_name

    GiB = 1024**3
    web = vms_by_name["web-01"]
    assert web.power_state is VmPowerState.POWERED_ON
    assert web.folder_path == "/dc-east/vm/cyber-range/cr-res_000001"
    assert web.datacenter == "dc-east"
    assert web.cluster == "range-cluster-a"
    assert web.host == "esx-01.lab.internal"
    assert web.resource_pool == "cr-res_000001-pool"
    assert (web.vcpu, web.memory_mb) == (4, 8192)
    assert web.storage_used_bytes == 12 * GiB
    assert web.storage_provisioned_bytes == 40 * GiB  # committed (12) + uncommitted (28)
    assert web.powered_on_since == clock.now() - timedelta(hours=2)
    assert web.running_seconds == 7200
    assert web.guest_os_family == "linuxGuest"
    assert web.tools_status is VmToolsStatus.RUNNING
    assert web.reservation_id == "res_000001"

    # VM without guest tools (guest=None) + quickStats.uptimeSeconds fallback + annotation tag
    db = vms_by_name["db-01"]
    assert db.tools_status is VmToolsStatus.UNKNOWN
    assert db.guest_os_family is None
    assert db.running_seconds == 3600
    assert db.powered_on_since == clock.now() - timedelta(hours=1)
    assert db.storage_used_bytes == 25 * GiB
    assert db.storage_provisioned_bytes == 100 * GiB
    assert db.reservation_id == "res_000001"

    # Unmanaged VM: free-text annotation ignored; poweredOff -> no running time
    legacy = vms_by_name["legacy-ad"]
    assert legacy.power_state is VmPowerState.POWERED_OFF
    assert legacy.folder_path == "/dc-east/vm/workloads"
    assert legacy.reservation_id is None
    assert legacy.powered_on_since is None
    assert legacy.running_seconds is None
    assert legacy.tools_status is VmToolsStatus.NOT_INSTALLED

    # Triggered alarms: green ignored, propagated duplicate deduplicated, newest first
    assert len(snap.alarms) == 2
    assert [a.name for a in snap.alarms] == ["Datastore usage on disk", "Host CPU usage high"]
    assert [a.severity for a in snap.alarms] == [AlarmSeverity.WARNING, AlarmSeverity.ERROR]
    assert [a.entity_kind for a in snap.alarms] == ["datastore", "host"]

    # Events: sorted newest first
    assert len(snap.events) == 3
    assert [e.level for e in snap.events] == [
        EventLevel.INFO,
        EventLevel.WARNING,
        EventLevel.ERROR,
    ]
    assert [e.entity_kind for e in snap.events] == ["vm", "datastore", "host"]


def test_pyvmomi_reader_rejects_contradictory_reservation_tags_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    clock.advance(3600)
    world = build_sample_vcenter_world(now=clock.now())
    install_pyvmomi_stub(monkeypatch, world.recorder)

    # Tamper web-01 annotation to disagree with cr.reservation: must fail closed to None.
    web_mo = world.objects["vm-101"]
    assert isinstance(web_mo, StubVirtualMachine)
    object.__getattribute__(web_mo, "_server_props")["config.annotation"] = "res_999999"

    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=world.service_instance,
        clock=clock,
    )
    reader.connect()
    snap = reader.snapshot()
    web = next(v for v in snap.vms if v.name == "web-01")
    assert web.reservation_id is None


def test_pyvmomi_reader_shares_connected_site_client_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    clock.advance(3600)
    world = build_sample_vcenter_world(now=clock.now())
    install_pyvmomi_stub(monkeypatch, world.recorder)

    site_client = PyVmomiClient(esxi_config(), site="lab-east", env={})
    site_client._si = world.service_instance
    site_client._bound = _Bound(
        content=world.content,
        about=AboutInfo(api_type="VirtualCenter", version="8.0.2", instance_uuid="vc-uuid-east-01"),
        dvs=object(),
        range_folder=object(),
        range_pool=object(),
    )

    reader = PyVmomiMonitorReader.from_client(site_client, clock=clock)
    about = reader.connect()
    assert about.api_type == "VirtualCenter"
    # SmartConnect was NEVER called because the site client's session was shared.
    assert world.recorder.smart_connect_calls == []

    snap = reader.snapshot()
    assert len(snap.vms) == 3

    # Disconnecting the monitor reader must NOT disconnect the shared site client session.
    reader.disconnect()
    assert world.recorder.disconnect_calls == 0
    assert site_client.service_instance is world.service_instance


# -- criterion 3: strict read-only proof ----------------------------------------------


def test_every_vsphere_call_is_on_the_explicit_read_only_allow_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    clock.advance(7200)
    world = build_sample_vcenter_world(now=clock.now(), extra_vms=12)
    install_pyvmomi_stub(
        monkeypatch,
        world.recorder,
        connect_hook=lambda **_kw: world.service_instance,
    )

    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal:443",
        credentials=lambda: VSphereCredentials(username="svc-readonly", password="secret"),
        clock=clock,
        page_size=5,
        max_alarms=1,
        max_events=2,
    )
    reader.connect()
    snap = reader.snapshot()
    assert snap.partial is False
    assert len(snap.alarms) == 1
    assert len(snap.events) == 2

    # Also exercise a timeout-cancelled partial snapshot to record CancelRetrievePropertiesEx.
    timed_world = build_sample_vcenter_world(
        now=clock.now(),
        extra_vms=10,
        on_retrieve=lambda _n: clock.advance(60),
    )
    timed_world.recorder = world.recorder
    timed_world.collector._recorder = world.recorder
    partial_reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=StubServiceInstance(world.recorder, timed_world.content),
        clock=clock,
        page_size=3,
        default_timeout_seconds=10.0,
    )
    partial_reader.connect()
    partial_snap = partial_reader.snapshot()
    assert partial_snap.partial is True

    reader.disconnect()

    recorded = world.recorder.calls
    assert recorded, "expected recorded vSphere calls"
    unexpected = set(recorded) - READ_ONLY_VSPHERE_CALLS
    assert not unexpected, f"non-allow-listed vSphere calls made: {sorted(unexpected)}"
    # Confirm every major read path ran under the allow-list.
    assert "SmartConnect" in recorded
    assert "ServiceInstance.RetrieveContent" in recorded
    assert "PropertyCollector.RetrievePropertiesEx" in recorded
    assert "PropertyCollector.ContinueRetrievePropertiesEx" in recorded
    assert "PropertyCollector.CancelRetrievePropertiesEx" in recorded
    assert "EventManager.QueryEvents" in recorded
    assert "Disconnect" in recorded


def test_monitor_readers_expose_zero_mutating_methods() -> None:
    protocol_methods = {
        name
        for name, _ in inspect.getmembers(VSphereMonitorReader, predicate=inspect.isfunction)
        if not name.startswith("_")
    }
    assert protocol_methods == {"connect", "snapshot"}

    pyvmomi_public = {name for name in dir(PyVmomiMonitorReader) if not name.startswith("_")}
    assert pyvmomi_public == {"connect", "connect_with", "disconnect", "from_client", "snapshot"}

    # Fake reader only adds test-only plant_*/fail_*/set_partial/from_fake_client helpers.
    fake_public = {name for name in dir(FakeVSphereMonitorReader) if not name.startswith("_")}
    forbidden_verbs = (
        "clone",
        "create",
        "delete",
        "destroy",
        "reconfigure",
        "power",
        "revert",
        "tag",
        "bind",
        "acknowledge",
    )
    for cls_name, names in (
        ("PyVmomiMonitorReader", pyvmomi_public),
        ("FakeVSphereMonitorReader", fake_public),
    ):
        offending = [n for n in names if any(v in n.lower() for v in forbidden_verbs)]
        assert not offending, f"{cls_name} exposes mutating-named methods: {offending}"


def test_documented_monitoring_privileges_are_read_only_and_follow_d21() -> None:
    doc = (ROOT / "docs" / "providers" / "esxi.md").read_text(encoding="utf-8")
    assert "## Read-only vCenter monitoring" in doc
    for privilege in ("System.Anonymous", "System.View", "System.Read"):
        assert f"`{privilege}`" in doc
    for call_name in sorted(READ_ONLY_VSPHERE_CALLS):
        assert f"`{call_name}`" in doc
    monitoring_section = doc.split("## Read-only vCenter monitoring", 1)[1]
    assert "tenant" not in monitoring_section.lower()


# -- criterion 4: error mapping & marker credential safety ----------------------------


def test_non_vcenter_endpoint_is_refused_and_owned_session_disconnected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    world = build_sample_vcenter_world(api_type="HostAgent", now=clock.now())
    install_pyvmomi_stub(
        monkeypatch,
        world.recorder,
        connect_hook=lambda **_kw: world.service_instance,
    )

    reader = PyVmomiMonitorReader(
        endpoint="esxi-standalone.lab.internal",
        credentials=lambda: VSphereCredentials(username="root", password=MARKER_SECRET),
        clock=clock,
    )
    with pytest.raises(VSphereMonitorError) as exc:
        reader.connect()
    assert exc.value.code == MONITOR_NOT_VCENTER
    assert exc.value.details == {"api_type": "HostAgent"}
    assert world.recorder.disconnect_calls == 1
    assert MARKER_SECRET not in repr(exc.value.to_dict())


@pytest.mark.parametrize(
    "raised_exc,expected_code",
    [
        (ssl.SSLCertVerificationError(f"cert failed for {MARKER_SECRET}"), MONITOR_TLS_FAILED),
        (
            (
                lambda: (lambda e: (setattr(e, "__cause__", ssl.SSLError(MARKER_SECRET)), e)[1])(
                    OSError("wrapped tls error")
                )
            )(),
            MONITOR_TLS_FAILED,
        ),
        (StubInvalidLogin(f"Cannot complete login: {MARKER_SECRET}"), MONITOR_AUTH_FAILED),
        (StubNoPermission(f"Permission denied: {MARKER_SECRET}"), MONITOR_AUTH_FAILED),
        (TimeoutError(f"connect timed out: {MARKER_SECRET}"), MONITOR_TIMEOUT),
        (ConnectionRefusedError(f"refused: {MARKER_SECRET}"), MONITOR_UNREACHABLE),
    ],
)
def test_connect_and_snapshot_errors_map_to_stable_codes_and_never_leak_marker_secret(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    raised_exc: Exception,
    expected_code: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    recorder = CallRecorder()
    install_pyvmomi_stub(
        monkeypatch,
        recorder,
        connect_hook=lambda **_kw: (_ for _ in ()).throw(raised_exc),
    )

    ref = SecretRef(ref="secret://sites/lab-east/vcenter-monitor")
    user_var, pass_var = env_var_names(ref)
    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        credential_ref=ref,
        env={user_var: "svc-monitor@vsphere.local", pass_var: MARKER_SECRET},
    )

    with pytest.raises(VSphereMonitorError) as err:
        reader.connect()

    assert err.value.code == expected_code
    formatted_tb = "".join(traceback.format_exception(err.value))
    assert MARKER_SECRET not in str(err.value)
    assert MARKER_SECRET not in repr(err.value)
    assert MARKER_SECRET not in repr(err.value.to_dict())
    assert MARKER_SECRET not in formatted_tb
    assert MARKER_SECRET not in repr(reader.__dict__)
    assert MARKER_SECRET not in caplog.text


def test_marker_credential_never_appears_in_snapshot_events_errors_or_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = FixedClock()
    clock.advance(3600)

    poisoned_events = [
        types.SimpleNamespace(
            key=901,
            createdTime=clock.now(),
            severity="error",
            host=types.SimpleNamespace(name="esx-01.lab.internal"),
            fullFormattedMessage=(
                f"Login failed for administrator@vsphere.local:{MARKER_SECRET}@vcenter.lab "
                f"password={MARKER_SECRET} secret://sites/lab/vc"
            ),
        ),
        types.SimpleNamespace(
            key=902,
            createdTime=clock.now() - timedelta(seconds=10),
            severity="warning",
            vm=types.SimpleNamespace(name="web-01"),
            fullFormattedMessage=(
                f"Authorization: Bearer {MARKER_SECRET}\n"
                "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBA...\n-----END RSA PRIVATE KEY-----"
            ),
        ),
    ]
    world = build_sample_vcenter_world(now=clock.now(), events=poisoned_events)
    install_pyvmomi_stub(
        monkeypatch,
        world.recorder,
        connect_hook=lambda **_kw: world.service_instance,
    )

    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        credential_ref=SecretRef(ref="secret://tenants/acme/vcmon"),
        username="svc-monitor",
        password_resolver=lambda _ref: MARKER_SECRET,
        clock=clock,
    )
    reader.connect()
    snap = reader.snapshot()

    serialized = snap.to_json()
    assert MARKER_SECRET not in serialized
    assert "secret://" not in serialized
    assert "BEGIN RSA PRIVATE KEY" not in serialized
    assert MARKER_SECRET not in repr(snap)
    assert MARKER_SECRET not in repr(reader.__dict__)
    assert MARKER_SECRET not in caplog.text

    # Also test initial RetrievePropertiesEx timeout -> stable code 'timeout' and no leak.
    timeout_world = build_sample_vcenter_world(
        now=clock.now(),
        on_retrieve=lambda _n: (_ for _ in ()).throw(TimeoutError(MARKER_SECRET)),
    )
    t_reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=timeout_world.service_instance,
        clock=clock,
    )
    t_reader.connect()
    with pytest.raises(VSphereMonitorError) as t_err:
        t_reader.snapshot()
    assert t_err.value.code == MONITOR_TIMEOUT
    assert MARKER_SECRET not in "".join(traceback.format_exception(t_err.value))


@pytest.mark.parametrize(
    "bad_endpoint",
    [
        "",
        "https://vcenter.lab.internal",
        "vcenter.lab.internal/sdk",
        f"svc:{MARKER_SECRET}@vcenter.lab.internal",
        "vcenter.lab.internal:0",
        "vcenter.lab.internal:70000",
    ],
)
def test_invalid_endpoints_are_rejected_without_echoing_input(bad_endpoint: str) -> None:
    with pytest.raises(DomainValidationError) as err:
        PyVmomiMonitorReader(endpoint=bad_endpoint)
    assert err.value.code == "invalid_endpoint"
    assert MARKER_SECRET not in str(err.value)
    assert MARKER_SECRET not in repr(err.value.to_dict())


def test_snapshot_before_connect_raises_not_connected() -> None:
    reader = PyVmomiMonitorReader(endpoint="vcenter.lab.internal")
    with pytest.raises(VSphereMonitorError) as err:
        reader.snapshot()
    assert err.value.code == MONITOR_NOT_CONNECTED


# -- criterion 5: multi-page reading & timeout partial=True ---------------------------


def test_large_inventory_is_read_across_multiple_bounded_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    clock.advance(7200)
    world = build_sample_vcenter_world(now=clock.now(), extra_vms=20)
    install_pyvmomi_stub(monkeypatch, world.recorder)

    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=world.service_instance,
        clock=clock,
        page_size=6,
    )
    reader.connect()
    snap = reader.snapshot()

    assert snap.partial is False
    # 3 base non-template VMs + 20 extra VMs = 23 VMs (template still excluded!)
    assert len(snap.vms) == 23
    assert world.recorder.max_objects_seen[0] == 6
    continue_calls = [
        c for c in world.recorder.calls if c == "PropertyCollector.ContinueRetrievePropertiesEx"
    ]
    assert (
        len(continue_calls) >= 5
    )  # ~39 objects at 6 per page -> 7 pages (1 retrieve + 6 continues)
    assert world.recorder.cancelled_tokens == []


def test_snapshot_cut_short_by_clock_deadline_or_continue_timeout_is_flagged_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FixedClock()
    clock.advance(7200)

    # Case 1: Clock advances past timeout_seconds after page 2 of multi-page collection.
    def advance_on_second_continue(continue_num: int) -> None:
        if continue_num >= 2:
            clock.advance(15)

    world = build_sample_vcenter_world(
        now=clock.now(),
        extra_vms=20,
        on_continue=advance_on_second_continue,
    )
    install_pyvmomi_stub(monkeypatch, world.recorder)

    reader = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=world.service_instance,
        clock=clock,
        page_size=4,
    )
    reader.connect()
    partial_snap = reader.snapshot(timeout_seconds=10.0)

    assert partial_snap.partial is True
    assert partial_snap.platform.partial is True
    # Cancelled the unfinished PropertyCollector continuation token cleanly.
    assert len(world.recorder.cancelled_tokens) == 1
    # Cut short before reading all 23 VMs, never presented as complete.
    assert len(partial_snap.vms) < 23

    # Case 2: ContinueRetrievePropertiesEx itself raises TimeoutError after page 1.
    world2 = build_sample_vcenter_world(
        now=clock.now(),
        extra_vms=10,
        on_continue=lambda _n: (_ for _ in ()).throw(TimeoutError("page 2 timed out")),
    )
    reader2 = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=world2.service_instance,
        clock=clock,
        page_size=4,
    )
    reader2.connect()
    partial_snap2 = reader2.snapshot(timeout_seconds=30.0)
    assert partial_snap2.partial is True
    assert len(world2.recorder.cancelled_tokens) == 1

    # Case 3: EventManager.QueryEvents times out after full inventory pages -> still partial=True.
    world3 = build_sample_vcenter_world(
        now=clock.now(),
        on_query_events=lambda: (_ for _ in ()).throw(TimeoutError("events timed out")),
    )
    reader3 = PyVmomiMonitorReader(
        endpoint="vcenter-east.lab.internal",
        service_instance=world3.service_instance,
        clock=clock,
        page_size=50,
    )
    reader3.connect()
    partial_snap3 = reader3.snapshot(timeout_seconds=30.0)
    assert partial_snap3.partial is True
    assert len(partial_snap3.vms) == 3
    assert partial_snap3.events == ()


# -- criterion 6: opt-in live gate unit verification ----------------------------------


def test_live_vcenter_monitor_gate_is_off_by_default_and_validates_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert live_vcenter_monitor_gate({}).ok is False
    assert LIVE_MONITOR_OPT_IN in live_vcenter_monitor_gate({}).reason

    ref = SecretRef(ref="secret://sites/lab-east/vcenter-monitor")
    u_var, p_var = env_var_names(ref)

    missing_ep = live_vcenter_monitor_gate({LIVE_MONITOR_OPT_IN: "1"})
    assert not missing_ep.ok and LIVE_MONITOR_ENDPOINT_VAR in missing_ep.reason

    bad_ep = live_vcenter_monitor_gate(
        {
            LIVE_MONITOR_OPT_IN: "1",
            LIVE_MONITOR_ENDPOINT_VAR: "https://bad.url/sdk",
            LIVE_MONITOR_CREDENTIAL_REF_VAR: str(ref),
        }
    )
    assert not bad_ep.ok

    missing_creds = live_vcenter_monitor_gate(
        {
            LIVE_MONITOR_OPT_IN: "1",
            LIVE_MONITOR_ENDPOINT_VAR: "vcenter.lab.internal",
            LIVE_MONITOR_CREDENTIAL_REF_VAR: str(ref),
        }
    )
    assert not missing_creds.ok and u_var in missing_creds.reason

    # Stub find_spec("pyVmomi") -> present to confirm full gate approval without network.
    import importlib.util

    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name: object() if name == "pyVmomi" else None,
    )
    approved = live_vcenter_monitor_gate(
        {
            LIVE_MONITOR_OPT_IN: "1",
            LIVE_MONITOR_ENDPOINT_VAR: "vcenter.lab.internal:443",
            LIVE_MONITOR_CREDENTIAL_REF_VAR: str(ref),
            u_var: "svc-monitor",
            p_var: "opaque",
        }
    )
    assert approved.ok is True
    assert approved.endpoint == "vcenter.lab.internal:443"
    assert approved.credential_ref == ref
