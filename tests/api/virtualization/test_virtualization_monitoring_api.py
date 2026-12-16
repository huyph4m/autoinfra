"""HTTP API tests for T76 virtualization monitoring endpoints, SSE stream, 10k VMs, & tenancy."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.api.core.harness import (
    BOOTSTRAP_ENV,
    BOOTSTRAP_REF,
    ROOT_LOGIN,
    ROOT_PASSWORD,
    Person,
    SessionApp,
)
from tests.api.core.test_list_conventions import check_contract

from cyberrange.api import Settings, create_app
from cyberrange.api.roles import StaticRoleSource
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    Principal,
    PrincipalKind,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.identity import IdentityConfig, ScryptParams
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
from cyberrange.rbac import Assignment, AssignmentScope, RbacRoleSource, role_content_hash
from cyberrange.scenarios import Audience, Caller, Right, Sharing

T76_API_MARKER_SECRET = "T76-API-VC-MARKER-SECRET-77301"

QUOTA = {
    "vcpu": 500,
    "memory_mb": 1_000_000,
    "storage_gb": 100_000,
    "physical_duts": 10,
    "generator_ports": 10,
    "licenses": 10,
    "access_grants": 10,
}


def _parse_sse_frames(body: str) -> list[dict[str, Any]]:
    """Parse ``text/event-stream`` response text into structured event dicts."""
    frames: list[dict[str, Any]] = []
    for chunk in body.split("\n\n"):
        lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if not lines or lines == ["retry: 2000"]:
            continue
        frame: dict[str, Any] = {}
        for ln in lines:
            key, _, val = ln.partition(": ")
            if key == "id":
                frame["id"] = int(val)
            elif key == "event":
                frame["event"] = val
            elif key == "data":
                frame["data"] = json.loads(val)
        if "data" in frame:
            frames.append(frame)
    return frames


@pytest.fixture
def mon_api(tmp_path: Path) -> Any:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    environ = {
        **BOOTSTRAP_ENV,
        "CR_SECRET_VCENTER_MON_SHARED_USERNAME": "svc-shared@vsphere.local",
        "CR_SECRET_VCENTER_MON_SHARED_PASSWORD": T76_API_MARKER_SECRET,
        "CR_SECRET_VCENTER_MON_GLOBEX_USERNAME": "svc-globex@vsphere.local",
        "CR_SECRET_VCENTER_MON_GLOBEX_PASSWORD": "globex-vc-secret-marker-441",
        "CR_SECRET_VCENTER_MON_ADMIN_USERNAME": "svc-admin@vsphere.local",
        "CR_SECRET_VCENTER_MON_ADMIN_PASSWORD": "admin-vc-secret-marker-882",
    }
    settings = Settings(
        storage="sqlite",
        data_dir=tmp_path,
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1), max_failed_attempts=5),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant="acme", password_ref=BOOTSTRAP_REF
        ),
        tenant_quotas={"acme": QUOTA, "globex": QUOTA},
        job_executor="inline",
    )
    app = create_app(settings, clock=clock, ids=ids, environ=environ)
    with TestClient(app) as client:
        sapp = SessionApp(client, app.state.services, clock, StaticRoleSource())
        root = sapp.person(ROOT_LOGIN, ROOT_PASSWORD, "acme")
        rbac_source = app.state.services.role_source
        assert isinstance(rbac_source, RbacRoleSource)

        def _invite(login: str, tenant: str, roles: tuple[str, ...]) -> Person:
            person = sapp.invite(root, login, tenants=[tenant], scope="platform")
            for idx, role in enumerate(roles):
                rbac_source.store.add_assignment(
                    Assignment(
                        id=f"rol_t76_{login}_{idx}",
                        user_id=person.id,
                        role=role,
                        scope=AssignmentScope.TENANT,
                        tenant=tenant,
                        role_hash=role_content_hash(role, None, ()),
                        created_by="seed",
                        created_at=DEFAULT_EPOCH,
                    )
                )
            return person

        acme_admin = _invite("acme-tadmin", "acme", (Role.TENANT_ADMIN.value,))
        acme_op = _invite(
            "acme-op",
            "acme",
            (Role.RANGE_OPERATOR.value, Role.TRAINER.value, Role.TEMPLATE_OWNER.value),
        )
        globex_op = _invite(
            "globex-op",
            "globex",
            (Role.RANGE_OPERATOR.value, Role.TRAINER.value, Role.TEMPLATE_OWNER.value),
        )
        acme_trainee = _invite("acme-trainee", "acme", (Role.TRAINEE.value,))

        yield (
            sapp,
            app,
            clock,
            {
                "platform_admin": root,
                "acme_admin": acme_admin,
                "acme_operator": acme_op,
                "globex_operator": globex_op,
                "trainee": acme_trainee,
            },
        )


def _register_vc(
    api: SessionApp,
    admin: Person,
    clock: FixedClock,
    *,
    name: str,
    endpoint: str,
    credential_ref: str,
    reader: FakeVSphereMonitorReader,
    visibility: str = "all_tenants",
    shared_with: list[str] | None = None,
    linked_site: str | None = None,
) -> str:
    api.services.virtualization.readers.register_fake_reader(endpoint, reader)
    conn_res = api.post(
        "/connections",
        admin,
        {
            "name": f"conn-{name}",
            "connection_type": "vcenter",
            "scope": "platform",
            "endpoint": endpoint,
            "settings": {"username": "svc@vsphere.local"},
            "credential_ref": credential_ref,
            "tls_verify": True,
        },
    )
    assert conn_res.status_code == 201, conn_res.text
    cid = str(conn_res.json()["id"])

    payload: dict[str, Any] = {
        "name": name,
        "connection_id": cid,
        "visibility": visibility,
        "real_vcenter_opted_in": True,
        "confirm_endpoint": endpoint,
    }
    if shared_with is not None:
        payload["shared_with"] = shared_with
    if linked_site is not None:
        payload["linked_site"] = linked_site

    plat_res = api.post("/virtualization/platforms", admin, payload)
    assert plat_res.status_code == 201, plat_res.text
    return str(plat_res.json()["id"])


def _seed_instance(
    api: SessionApp,
    clock: FixedClock,
    actor: Person,
    *,
    tenant: str,
    title: str,
) -> tuple[str, str]:
    services = api.services
    principal = Principal(
        id=actor.id,
        tenant=tenant,
        kind=PrincipalKind.USER,
        roles=(Role.RANGE_OPERATOR.value, Role.TRAINER.value, Role.TEMPLATE_OWNER.value),
    )
    caller = Caller.of(principal)
    scn = services.scenarios.create_from_template(
        caller,
        template_id="single-vm-sandbox",
        title=f"Scenario {title}",
        sharing=Sharing(audience=Audience.TENANT, right=Right.USE),
    )
    services.scenarios.submit(caller, scn.id)
    services.scenarios.approve(caller, scn.id)
    now = clock.now()
    if not services.ipam.list_subnets(tenant=tenant, assigned_user=actor.id):
        for inv_site in services.inventory.sites:
            services.ipam.assign_user_ranges_from_site(
                actor="test-bootstrap",
                tenant=tenant,
                user=actor.id,
                site=inv_site,
            )
    ticket = services.instances.launch(
        principal,
        LaunchRequest(
            scenario_id=scn.id,
            window=TimeWindow(start=now, end=now + timedelta(hours=6)),
            title=title,
        ),
    )
    services.instances.run_launch(tenant, ticket.instance.id, actor=actor.id)
    return ticket.instance.id, ticket.instance.reservation_id


def _seed_rich_platform(
    api: SessionApp,
    clock: FixedClock,
    actors: dict[str, Person],
) -> dict[str, Any]:
    admin = actors["platform_admin"]
    acme_iid, acme_res = _seed_instance(
        api, clock, actors["acme_operator"], tenant="acme", title="ACME WAF Lab"
    )
    globex_iid, globex_res = _seed_instance(
        api, clock, actors["globex_operator"], tenant="globex", title="Globex SOC Lab"
    )
    site_name = api.services.inventory.sites[0].name

    shared_reader = FakeVSphereMonitorReader(
        endpoint="vc-shared.mon.internal",
        clock=clock,
        product_version="8.0.2",
        datacenters=("dc-east",),
        resource_pool_count=5,
        clusters=(
            MonitorCluster(
                name="range-cluster-a",
                datacenter="dc-east",
                host_count=2,
                physical_cores=64,
                cpu_capacity_mhz=160_000,
                cpu_used_mhz=96_000,
                cpu_usage_percent=60.0,
                memory_capacity_mb=524_288,
                memory_used_mb=262_144,
                memory_usage_percent=50.0,
            ),
            MonitorCluster(
                name="mgmt-cluster-b",
                datacenter="dc-east",
                host_count=1,
                physical_cores=32,
                cpu_capacity_mhz=80_000,
                cpu_used_mhz=16_000,
                cpu_usage_percent=20.0,
                memory_capacity_mb=262_144,
                memory_used_mb=65_536,
                memory_usage_percent=25.0,
            ),
        ),
        hosts=(
            MonitorHost(
                name="esx-01.mon.internal",
                datacenter="dc-east",
                cluster="range-cluster-a",
                connection_state=HostConnectionState.CONNECTED,
                physical_cores=32,
                cpu_capacity_mhz=80_000,
                cpu_used_mhz=74_400,
                cpu_usage_percent=93.0,
                memory_total_mb=262_144,
                memory_used_mb=131_072,
                memory_usage_percent=50.0,
                uptime_seconds=86_400,
                running_vms=2,
                total_vms=2,
            ),
            MonitorHost(
                name="esx-02.mon.internal",
                datacenter="dc-east",
                cluster="range-cluster-a",
                connection_state=HostConnectionState.CONNECTED,
                maintenance_mode=True,
                physical_cores=32,
                cpu_capacity_mhz=80_000,
                cpu_used_mhz=21_600,
                cpu_usage_percent=27.0,
                memory_total_mb=262_144,
                memory_used_mb=131_072,
                memory_usage_percent=50.0,
                uptime_seconds=172_800,
                running_vms=1,
                total_vms=1,
            ),
            MonitorHost(
                name="esx-standalone-03.mon.internal",
                datacenter="dc-east",
                cluster=None,
                connection_state=HostConnectionState.DISCONNECTED,
                physical_cores=16,
                cpu_capacity_mhz=40_000,
                cpu_used_mhz=0,
                cpu_usage_percent=0.0,
                memory_total_mb=131_072,
                memory_used_mb=0,
                memory_usage_percent=0.0,
                uptime_seconds=None,
                running_vms=0,
                total_vms=0,
            ),
        ),
        datastores=(
            MonitorDatastore(
                name="vsan-east-01",
                datacenter="dc-east",
                datastore_type="vsan",
                capacity_bytes=20 * 1024**4,
                free_bytes=2 * 1024**4,
                used_bytes=18 * 1024**4,
                used_percent=90.0,
                accessible=True,
                clusters=("range-cluster-a",),
            ),
            MonitorDatastore(
                name="vmfs-east-02",
                datacenter="dc-east",
                datastore_type="VMFS",
                capacity_bytes=10 * 1024**4,
                free_bytes=7 * 1024**4,
                used_bytes=3 * 1024**4,
                used_percent=30.0,
                accessible=True,
                clusters=("mgmt-cluster-b",),
            ),
            MonitorDatastore(
                name="nfs-archive-03",
                datacenter="dc-east",
                datastore_type="NFS",
                capacity_bytes=5 * 1024**4,
                free_bytes=4 * 1024**4,
                used_bytes=1 * 1024**4,
                used_percent=20.0,
                accessible=False,
                clusters=(),
            ),
        ),
        vms=(
            MonitorVm(
                moid="vm-acme-1",
                name="acme-waf-01",
                power_state=VmPowerState.POWERED_ON,
                folder_path=f"/dc-{site_name}/vm/cyber-range/{acme_res}",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-01.mon.internal",
                resource_pool="rp-acme",
                vcpu=4,
                memory_mb=8192,
                storage_provisioned_bytes=40 * 1024**3,
                storage_used_bytes=20 * 1024**3,
                powered_on_since=DEFAULT_EPOCH,
                running_seconds=3600,
                guest_os_family="linuxGuest",
                tools_status=VmToolsStatus.NOT_RUNNING,
                reservation_id=acme_res,
            ),
            MonitorVm(
                moid="vm-globex-1",
                name="globex-siem-01",
                power_state=VmPowerState.POWERED_ON,
                folder_path=f"/dc-{site_name}/vm/cyber-range/{globex_res}",
                datacenter="dc-east",
                cluster="range-cluster-a",
                host="esx-02.mon.internal",
                resource_pool="rp-globex",
                vcpu=8,
                memory_mb=16384,
                storage_provisioned_bytes=80 * 1024**3,
                storage_used_bytes=50 * 1024**3,
                powered_on_since=DEFAULT_EPOCH,
                running_seconds=7200,
                guest_os_family="linuxGuest",
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=globex_res,
            ),
            MonitorVm(
                moid="vm-unmanaged-1",
                name="infra-jumpbox",
                power_state=VmPowerState.POWERED_ON,
                folder_path=f"/dc-{site_name}/vm/cyber-range/untagged",
                datacenter="dc-east",
                cluster="mgmt-cluster-b",
                host="esx-01.mon.internal",
                resource_pool="Mgmt",
                vcpu=2,
                memory_mb=4096,
                storage_provisioned_bytes=20 * 1024**3,
                storage_used_bytes=10 * 1024**3,
                running_seconds=86400,
                tools_status=VmToolsStatus.RUNNING,
                reservation_id=None,
            ),
        ),
        alarms=(
            MonitorAlarm(
                alarm_key="al-host-disc",
                entity_kind="host",
                entity_name="esx-standalone-03.mon.internal",
                name="Host connection state alarm",
                severity=AlarmSeverity.ERROR,
                triggered_at=clock.now() - timedelta(minutes=5),
            ),
            MonitorAlarm(
                alarm_key="al-ds-space",
                entity_kind="datastore",
                entity_name="vsan-east-01",
                name="Datastore usage above threshold",
                severity=AlarmSeverity.WARNING,
                triggered_at=clock.now() - timedelta(minutes=10),
            ),
        ),
    )
    shared_reader.plant_event(
        occurred_at=clock.now() - timedelta(minutes=30),
        level=EventLevel.INFO,
        entity_kind="host",
        entity_name="esx-02.mon.internal",
        event_id="ev-1",
        message="Host esx-02.mon.internal entered maintenance mode",
    )
    shared_reader.plant_event(
        occurred_at=clock.now() - timedelta(minutes=10),
        level=EventLevel.WARNING,
        entity_kind="datastore",
        entity_name="vsan-east-01",
        event_id="ev-2",
        message=f"Datastore warning password={T76_API_MARKER_SECRET} secret://vcenter/mon/shared",
    )
    shared_reader.plant_event(
        occurred_at=clock.now() - timedelta(minutes=2),
        level=EventLevel.ERROR,
        entity_kind="host",
        entity_name="esx-standalone-03.mon.internal",
        event_id="ev-3",
        message="Host esx-standalone-03.mon.internal stopped responding",
    )

    shared_pid = _register_vc(
        api,
        admin,
        clock,
        name="Shared East vCenter",
        endpoint="vc-shared.mon.internal",
        credential_ref="secret://vcenter/mon/shared",
        reader=shared_reader,
        visibility="all_tenants",
        linked_site=site_name,
    )

    # Globex-only platform (not shared with acme) carrying a globex VM.
    globex_only_reader = FakeVSphereMonitorReader(
        endpoint="vc-globex.mon.internal",
        clock=clock,
        datacenters=("dc-globex",),
        hosts=(
            MonitorHost(
                name="esx-globex-01",
                datacenter="dc-globex",
                physical_cores=16,
            ),
        ),
        vms=(
            MonitorVm(
                moid="vm-globex-private",
                name="globex-private-vm",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-globex/vm/range",
                datacenter="dc-globex",
                host="esx-globex-01",
                vcpu=4,
                memory_mb=8192,
                reservation_id=globex_res,
            ),
        ),
    )
    globex_pid = _register_vc(
        api,
        admin,
        clock,
        name="Globex Dedicated vCenter",
        endpoint="vc-globex.mon.internal",
        credential_ref="secret://vcenter/mon/globex",
        reader=globex_only_reader,
        visibility="shared",
        shared_with=["globex"],
    )

    # Poll mock site, shared_pid, and globex_pid.
    for plat in api.get("/virtualization/platforms", admin).json()["items"]:
        res = api.post(f"/virtualization/platforms/{plat['id']}/poll", admin, {})
        assert res.status_code == 200, res.text

    return {
        "shared_pid": shared_pid,
        "globex_pid": globex_pid,
        "shared_reader": shared_reader,
        "globex_reader": globex_only_reader,
        "acme_iid": acme_iid,
        "globex_iid": globex_iid,
    }


def test_list_conventions_contract_on_hosts_datastores_vms_and_events(mon_api: Any) -> None:
    api, _app, clock, actors = mon_api
    admin = actors["platform_admin"]
    seeded = _seed_rich_platform(api, clock, actors)

    for path in (
        "/virtualization/hosts",
        "/virtualization/datastores",
        "/virtualization/vms",
        "/virtualization/events",
    ):
        body = check_contract(api, admin, path)  # type: ignore[arg-type]
        assert body["total"] >= 3, (path, body["total"])

    # Every non-list T76 GET route also fails closed with 422 unknown_parameter on bogus query keys.
    for path in (
        "/virtualization/summary",
        "/virtualization/tree",
        f"/virtualization/platforms/{seeded['shared_pid']}",
        "/virtualization/utilization",
        "/virtualization/issues",
        "/virtualization/stream",
    ):
        bad = api.get(path, admin, params={"bogus_param": "1"})
        assert bad.status_code == 422, (path, bad.text)
        assert bad.json()["code"] == "unknown_parameter"


def test_summary_tree_detail_utilization_issues_and_events_endpoints(
    mon_api: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    api, _app, clock, actors = mon_api
    admin = actors["platform_admin"]
    seeded = _seed_rich_platform(api, clock, actors)
    shared_pid = seeded["shared_pid"]

    # 1. Summary endpoint: overall, by_platform_type, by_platform, and tree-node scoping.
    sum_res = api.get("/virtualization/summary", admin)
    assert sum_res.status_code == 200
    sbody = sum_res.json()
    assert sbody["scope"] == "platform"
    assert sbody["overall"]["vcenter_count"] == 2
    assert sbody["overall"]["standalone_host_count"] == 2  # esx-standalone-03 + esx-globex-01
    by_plat = {p["platform_id"]: p for p in sbody["by_platform"]}
    shared_sum = by_plat[shared_pid]["summary"]
    assert shared_sum["cluster_count"] == 2
    assert shared_sum["resource_pool_count"] == 5
    assert shared_sum["host_count"] == 3
    assert shared_sum["clustered_host_count"] == 2
    assert shared_sum["standalone_host_count"] == 1
    assert shared_sum["datastore_count"] == 3
    assert shared_sum["vm_count"] == 3
    assert shared_sum["running_vm_count"] == 3
    assert shared_sum["physical_cores"] == 80

    scoped_cluster_sum = api.get(
        "/virtualization/summary",
        admin,
        params={"platform_id": shared_pid, "cluster": "range-cluster-a"},
    ).json()
    assert scoped_cluster_sum["overall"]["host_count"] == 2
    assert scoped_cluster_sum["overall"]["vm_count"] == 2

    # 2. Tree endpoint: platform_type -> platform -> datacenter -> cluster/standalone host.
    tree_res = api.get("/virtualization/tree", admin, params={"platform_id": shared_pid})
    assert tree_res.status_code == 200
    tnodes = tree_res.json()["nodes"]
    assert len(tnodes) == 1 and tnodes[0]["kind"] == "vcenter"
    pnode = tnodes[0]["children"][0]
    assert pnode["platform_id"] == shared_pid
    assert pnode["status"] == "danger"  # esx-standalone-03 is disconnected!
    dcnode = pnode["children"][0]
    assert dcnode["datacenter"] == "dc-east"
    child_types = [(c["node_type"], c["label"], c["status"]) for c in dcnode["children"]]
    assert ("cluster", "mgmt-cluster-b", "ok") in child_types
    assert ("cluster", "range-cluster-a", "warning") in child_types  # esx-01 CPU 93% > 90%
    assert ("host", "esx-standalone-03.mon.internal", "danger") in child_types

    # 3. Platform detail endpoint.
    det_res = api.get(f"/virtualization/platforms/{shared_pid}", admin)
    assert det_res.status_code == 200
    det = det_res.json()
    assert det["platform"]["id"] == shared_pid
    assert det["datacenters"] == ["dc-east"]
    assert len(det["clusters"]) == 2
    assert len(det["hosts"]) == 3
    assert len(det["datastores"]) == 3
    assert det["issue_counts"]["total"] >= 5
    assert api.get("/virtualization/platforms/vpl_999999", admin).status_code == 404

    # 4. Utilization endpoint across 1h, 24h, 7d, 30d + invalid range rejected with 422.
    clock.advance(300)
    api.post(f"/virtualization/platforms/{shared_pid}/poll", admin, {})
    for rng, expected_gran in (
        ("1h", "raw"),
        ("24h", "raw"),
        ("7d", "hourly"),
        ("30d", "hourly"),
    ):
        u_res = api.get(
            "/virtualization/utilization",
            admin,
            params={"platform_id": shared_pid, "range": rng},
        )
        assert u_res.status_code == 200, u_res.text
        ubody = u_res.json()
        assert ubody["granularity"] == expected_gran
        assert ubody["cpu_series"][0]["subject_name"] == "range-cluster-a"
        assert ubody["cpu_series"][0]["latest_value"] == 60.0
        assert ubody["datastore_series"][0]["subject_name"] == "vsan-east-01"
        assert ubody["datastore_series"][0]["latest_value"] == 90.0

    bad_rng = api.get("/virtualization/utilization", admin, params={"range": "90d"})
    assert bad_rng.status_code == 422

    # 5. Issues endpoint: counts per rule, affected objects, filter by code, and live Settings.
    iss_res = api.get("/virtualization/issues", admin, params={"platform_id": shared_pid})
    assert iss_res.status_code == 200
    ibody = iss_res.json()
    counts_by_rule = {r["code"]: r["count"] for r in ibody["rules"]}
    assert counts_by_rule["host_disconnected"] == 1
    assert counts_by_rule["host_in_maintenance"] == 1
    assert counts_by_rule["host_cpu_high"] == 1
    assert counts_by_rule["datastore_space_low"] == 1
    assert counts_by_rule["vm_tools_not_running"] == 1
    assert counts_by_rule["unmanaged_vm_in_range_folder"] == 1

    only_disc = api.get(
        "/virtualization/issues",
        admin,
        params={"platform_id": shared_pid, "code": "host_disconnected"},
    ).json()
    assert only_disc["total_issues"] == 1
    assert only_disc["items"][0]["subject_name"] == "esx-standalone-03.mon.internal"

    # 6. Events & alarms endpoint: time-ordered newest-first, counters, search, & secret screening.
    ev_res = api.get("/virtualization/events", admin, params={"platform_id": shared_pid})
    assert ev_res.status_code == 200
    ebody = ev_res.json()
    assert ebody["counters"] == {"error": 1, "warning": 1, "info": 1, "total": 3}
    assert ebody["alarm_counters"] == {"error": 1, "warning": 1, "total": 2}
    assert [e["event_id"] for e in ebody["items"]] == ["ev-3", "ev-2", "ev-1"]
    assert T76_API_MARKER_SECRET not in ev_res.text
    assert "secret://" not in ev_res.text
    assert T76_API_MARKER_SECRET not in caplog.text


def test_vm_list_filters_sorts_paging_and_10000_vm_store_call_budget_over_http(
    mon_api: Any,
) -> None:
    api, _app, clock, actors = mon_api
    admin = actors["platform_admin"]
    acme_iid, acme_res = _seed_instance(
        api, clock, actors["acme_operator"], tenant="acme", title="ACME 10k"
    )
    _glob_iid, glob_res = _seed_instance(
        api, clock, actors["globex_operator"], tenant="globex", title="Globex 10k"
    )

    vms = []
    for idx in range(10_000):
        res = acme_res if idx % 5 == 0 else (glob_res if idx % 5 == 1 else None)
        vms.append(
            MonitorVm(
                moid=f"vm10k-{idx:05d}",
                name=f"node-{idx:05d}",
                power_state=(VmPowerState.POWERED_ON if idx % 2 == 0 else VmPowerState.POWERED_OFF),
                folder_path=f"/dc-10k/vm/b-{idx % 20}",
                datacenter="dc-10k",
                cluster=f"cl-{idx % 4}",
                host=f"esx-{idx % 8:02d}",
                vcpu=(idx % 16) + 1,
                memory_mb=((idx % 16) + 1) * 512,
                storage_provisioned_bytes=50 * 1024**3,
                storage_used_bytes=((idx % 50) + 1) * 1024**3,
                running_seconds=(10_000 - idx) if idx % 2 == 0 else None,
                reservation_id=res,
            )
        )

    reader = FakeVSphereMonitorReader(
        endpoint="vc-10k.mon.internal",
        clock=clock,
        datacenters=("dc-10k",),
        vms=tuple(vms),
    )
    pid = _register_vc(
        api,
        admin,
        clock,
        name="10k Scale vCenter",
        endpoint="vc-10k.mon.internal",
        credential_ref="secret://vcenter/mon/shared",
        reader=reader,
    )
    assert api.post(f"/virtualization/platforms/{pid}/poll", admin, {}).status_code == 200

    # Count actual store calls during HTTP GET /virtualization/vms over 10,000 VMs!
    calls: list[str] = []

    class StoreProxy:
        def __init__(self, label: str, target: Any) -> None:
            self._label = label
            self._target = target

        def __getattr__(self, name: str) -> Any:
            attr = getattr(self._target, name)
            if not callable(attr):
                return attr

            def counted(*args: Any, **kwargs: Any) -> Any:
                calls.append(f"{self._label}.{name}")
                return attr(*args, **kwargs)

            return counted

    svc = api.services
    svc.virtualization.store = StoreProxy("virt_platforms", svc.virtualization.store)  # type: ignore[assignment]
    svc.virtualization.snapshots = StoreProxy("virt_snapshots", svc.virtualization.snapshots)  # type: ignore[assignment]
    svc.instances._store = StoreProxy("instances", svc.instances._store)
    svc.reservations._store = StoreProxy("reservations", svc.reservations._store)
    svc.workflow_store._inner = StoreProxy("workflow", svc.workflow_store._inner)
    svc.scenarios._store = StoreProxy("scenarios", svc.scenarios._store)

    calls.clear()
    page1 = api.get(
        "/virtualization/vms",
        admin,
        params={"platform_id": pid, "limit": 50, "offset": 0, "sort": "-running_seconds"},
    )
    assert page1.status_code == 200
    assert len(calls) <= 10, calls
    p1 = page1.json()
    assert p1["total"] == 10_000
    assert p1["count"] == 50
    assert p1["next_offset"] == 50
    assert p1["items"][0]["running_seconds"] == 10_000

    # Test required filters: platform_id, cluster, host, power_state, tenant, instance_id, managed.
    filtered = api.get(
        "/virtualization/vms",
        admin,
        params={
            "platform_id": pid,
            "cluster": "cl-0",
            "host": "esx-00",
            "power_state": "powered_on",
            "tenant": "acme",
            "instance_id": acme_iid,
            "managed": "true",
        },
    ).json()
    # idx % 5 == 0 and idx % 8 == 0 -> idx % 40 == 0: 10000 / 40 = 250 matching VMs.
    assert filtered["total"] == 250
    assert all(
        item["managed"] is True
        and item["tenant"] == "acme"
        and item["instance_id"] == acme_iid
        and item["cluster"] == "cl-0"
        and item["host"] == "esx-00"
        and item["power_state"] == "powered_on"
        for item in filtered["items"]
    )

    unmanaged_only = api.get(
        "/virtualization/vms",
        admin,
        params={"platform_id": pid, "managed": "false", "limit": 20},
    ).json()
    assert unmanaged_only["total"] == 6_000
    assert all(
        item["managed"] is False and item["tenant"] is None for item in unmanaged_only["items"]
    )

    # Test every required sort field: name, vcpu, memory_mb, storage_used_bytes, running_seconds.
    for sort_field in ("name", "vcpu", "memory_mb", "storage_used_bytes", "running_seconds"):
        asc = api.get(
            "/virtualization/vms",
            admin,
            params={
                "platform_id": pid,
                "managed": "true",
                "tenant": "acme",
                "sort": sort_field,
                "limit": 20,
            },
        ).json()["items"]
        desc = api.get(
            "/virtualization/vms",
            admin,
            params={
                "platform_id": pid,
                "managed": "true",
                "tenant": "acme",
                "sort": f"-{sort_field}",
                "limit": 20,
            },
        ).json()["items"]
        asc_vals = [i[sort_field] for i in asc if i[sort_field] is not None]
        desc_vals = [i[sort_field] for i in desc if i[sort_field] is not None]
        assert asc_vals == sorted(asc_vals), sort_field
        assert desc_vals == sorted(desc_vals, reverse=True), sort_field


def test_every_endpoint_and_sse_stream_enforce_strict_tenant_visibility(mon_api: Any) -> None:
    api, _app, clock, actors = mon_api
    admin = actors["platform_admin"]
    acme_op = actors["acme_operator"]
    acme_admin = actors["acme_admin"]
    globex_op = actors["globex_operator"]
    trainee = actors["trainee"]
    seeded = _seed_rich_platform(api, clock, actors)
    shared_pid = seeded["shared_pid"]
    globex_pid = seeded["globex_pid"]

    # 1. Trainee lacks virtualization.view -> 403 policy_denied on EVERY T76 endpoint & stream!
    for path in (
        "/virtualization/summary",
        "/virtualization/tree",
        f"/virtualization/platforms/{shared_pid}",
        "/virtualization/hosts",
        "/virtualization/datastores",
        "/virtualization/vms",
        "/virtualization/utilization",
        "/virtualization/issues",
        "/virtualization/events",
        "/virtualization/stream",
    ):
        denied = api.get(path, trainee)
        assert denied.status_code == 403, (path, denied.text)
        assert denied.json()["code"] == "policy_denied"

    # 2. Tenant users (acme_operator & acme_admin) hold virtualization.view:
    #    - Receive ONLY their own tenant's provisioned VMs and zero host/cluster/datastore/platform/
    #      unmanaged/alarm/event/issue/utilization figures!
    for viewer in (acme_op, acme_admin):
        s = api.get("/virtualization/summary", viewer).json()
        assert s["scope"] == "tenant"
        assert s["tenant"] == "acme"
        assert s["overall"] is None
        assert s["by_platform_type"] == []
        assert s["by_platform"] == []
        # 2 acme provisioned VMs total: 1 on mock inventory site + 1 on Shared East vCenter!
        assert s["provisioned_vms"]["vm_count"] == 2
        assert s["provisioned_vms"]["running_vm_count"] == 2

        # Cross-tenant filter attempt by tenant user -> 403 tenant_scope_violation!
        cross_sum = api.get("/virtualization/summary", viewer, params={"tenant": "globex"})
        assert cross_sum.status_code == 403
        assert cross_sum.json()["code"] == "tenant_scope_violation"

        tree = api.get("/virtualization/tree", viewer).json()
        assert tree["nodes"] == []
        assert tree["has_platforms"] is False

        det = api.get(f"/virtualization/platforms/{shared_pid}", viewer)
        assert det.status_code == 404
        assert det.json()["code"] == "virtualization_platform_not_found"
        assert det.json()["details"] == {}

        hosts = api.get("/virtualization/hosts", viewer).json()
        assert hosts["items"] == [] and hosts["total"] == 0

        datastores = api.get("/virtualization/datastores", viewer).json()
        assert datastores["items"] == [] and datastores["total"] == 0

        vms = api.get("/virtualization/vms", viewer).json()
        assert vms["total"] == 2
        assert all(item["managed"] is True and item["tenant"] == "acme" for item in vms["items"])
        assert all("globex" not in json.dumps(item) for item in vms["items"])

        unmanaged_try = api.get("/virtualization/vms", viewer, params={"managed": "false"}).json()
        assert unmanaged_try["items"] == [] and unmanaged_try["total"] == 0

        cross_vms = api.get("/virtualization/vms", viewer, params={"tenant": "globex"})
        assert cross_vms.status_code == 403
        assert cross_vms.json()["code"] == "tenant_scope_violation"

        util = api.get("/virtualization/utilization", viewer).json()
        assert util["cpu_series"] == []
        assert util["memory_series"] == []
        assert util["datastore_series"] == []

        issues = api.get("/virtualization/issues", viewer).json()
        assert issues["total_issues"] == 0
        assert issues["rules"] == []
        assert issues["items"] == []

        events = api.get("/virtualization/events", viewer).json()
        assert events["items"] == [] and events["total"] == 0
        assert events["alarms"] == []
        assert events["counters"] == {"error": 0, "warning": 0, "info": 0, "total": 0}
        assert events["alarm_counters"] == {"error": 0, "warning": 0, "total": 0}

    # 3. SSE Stream (c5, c6): 1 event per poll, Last-Event-ID resumption, & zero cross-tenant leak!
    admin_initial_sse = api.get("/virtualization/stream", admin)
    assert admin_initial_sse.status_code == 200
    assert admin_initial_sse.headers["content-type"].startswith("text/event-stream")
    initial_frames = _parse_sse_frames(admin_initial_sse.text)
    assert len(initial_frames) == 3  # initial polls of mock, shared_pid, globex_pid
    cursor = initial_frames[-1]["id"]

    # Poll globex_pid (shared ONLY with globex) ->
    #   admin gets 1 event, globex_op gets 1 tenant-scoped event, acme_op gets ZERO events!
    clock.advance(120)
    assert api.post(f"/virtualization/platforms/{globex_pid}/poll", admin, {}).status_code == 200

    admin_after_globex = _parse_sse_frames(
        api.get("/virtualization/stream", admin, headers={"Last-Event-ID": str(cursor)}).text
    )
    assert len(admin_after_globex) == 1
    assert admin_after_globex[0]["event"] == "poll"
    assert admin_after_globex[0]["data"]["platform_id"] == globex_pid
    assert admin_after_globex[0]["data"]["platform_name"] == "Globex Dedicated vCenter"

    acme_after_globex = _parse_sse_frames(
        api.get("/virtualization/stream", acme_op, params={"after": cursor}).text
    )
    assert acme_after_globex == []

    globex_after_globex = _parse_sse_frames(
        api.get("/virtualization/stream", globex_op, params={"after": cursor}).text
    )
    assert len(globex_after_globex) == 1
    g_data = globex_after_globex[0]["data"]
    assert g_data["tenant"] == "globex"
    assert g_data["provisioned_vm_count"] == 1
    # Tenant SSE payload exposes zero platform name, status, duration, error_code, or other tenants!
    assert g_data["platform_name"] is None
    assert g_data["status"] is None
    assert g_data["duration_ms"] is None
    assert g_data["error_code"] is None
    assert "acme" not in json.dumps(g_data)

    cursor2 = admin_after_globex[0]["id"]

    # Poll shared_pid (fails with unreachable) ->
    #   admin gets 1 event with status="unreachable", error_code="unreachable";
    #   acme_op gets 1 event for acme ONLY (no error_code/status/globex count)!
    seeded["shared_reader"].fail_snapshot(MONITOR_UNREACHABLE)
    clock.advance(120)
    assert api.post(f"/virtualization/platforms/{shared_pid}/poll", admin, {}).status_code == 200

    admin_shared = _parse_sse_frames(
        api.get("/virtualization/stream", admin, params={"after": cursor2}).text
    )
    assert len(admin_shared) == 1
    assert admin_shared[0]["data"]["status"] == "unreachable"
    assert admin_shared[0]["data"]["error_code"] == MONITOR_UNREACHABLE

    acme_shared = _parse_sse_frames(
        api.get("/virtualization/stream", acme_op, params={"after": cursor2}).text
    )
    assert len(acme_shared) == 1
    a_data = acme_shared[0]["data"]
    assert a_data["tenant"] == "acme"
    assert a_data["provisioned_vm_count"] == 1
    assert a_data["status"] is None
    assert a_data["error_code"] is None
    assert "globex" not in json.dumps(a_data)

    # Invalid Last-Event-ID fails closed with 422 last_event_id_invalid; cross-tenant stream is 403.
    bad_id = api.get("/virtualization/stream", admin, headers={"Last-Event-ID": "not-an-int"})
    assert bad_id.status_code == 422 and bad_id.json()["code"] == "last_event_id_invalid"
    cross_stream = api.get("/virtualization/stream", acme_op, params={"tenant": "globex"})
    assert (
        cross_stream.status_code == 403 and cross_stream.json()["code"] == "tenant_scope_violation"
    )
