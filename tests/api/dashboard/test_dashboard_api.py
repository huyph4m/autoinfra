"""Operations dashboard HTTP routes: summary, tenant scoping, SSE stream, and guards (T59)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient

from cyberrange.access.testing import sample_scope
from cyberrange.access_gateway import SimulatedGateway
from cyberrange.api import Settings, create_app
from cyberrange.api.roles import StaticRoleSource
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.providers.esxi import (
    FakeVSphereMonitorReader,
    HostConnectionState,
    MonitorHost,
    MonitorVm,
    VmPowerState,
)

from ..core.harness import (
    BIG_QUOTA,
    BOOTSTRAP_ENV,
    BOOTSTRAP_REF,
    OTHER_TENANT,
    ROOT_LOGIN,
    ROOT_PASSWORD,
    TENANT,
    Person,
    SessionApp,
)


def parse_sse(text: str) -> list[dict[str, Any]]:
    frames: list[dict[str, Any]] = []
    for chunk in text.split("\n\n"):
        lines = [line for line in chunk.splitlines() if line]
        if not lines or lines[0].startswith("retry:"):
            continue
        frame: dict[str, Any] = {}
        for line in lines:
            key, _, val = line.partition(": ")
            frame[key] = json.loads(val) if key == "data" else val
        frames.append(frame)
    return frames


def create_approved_scenario(app: SessionApp, who: Person, title: str = "HTTP Lab") -> str:
    inst = app.post("/catalog/templates/inline-dut/instantiate", who, {"variables": {}})
    assert inst.status_code == 200, inst.text
    created = app.post("/scenarios", who, {"title": title, "topology": inst.json()["topology"]})
    assert created.status_code == 201, created.text
    sid = created.json()["id"]
    assert app.post(f"/scenarios/{sid}/submit", who, {}).status_code == 200
    assert app.post(f"/scenarios/{sid}/approve", who, {}).status_code == 200
    return sid


def launch_over_http(
    app: SessionApp, who: Person, scenario_id: str, *, start_offset_hours: int = 0
) -> dict[str, Any]:
    start = app.clock.now() + timedelta(hours=start_offset_hours)
    end = start + timedelta(hours=4)
    resp = app.post(
        "/instances",
        who,
        {
            "scenario_id": scenario_id,
            "window": {"start": start.isoformat(), "end": end.isoformat()},
        },
    )
    assert resp.status_code == 202, resp.text
    return resp.json()["instance"]


def test_summary_and_stream_over_http_across_tenants_and_lifecycle(
    sapp: SessionApp,
    root: Person,
) -> None:
    admin_a = sapp.invite(root, "admina", "tenant_admin", "range_operator", "auditor")
    author_a = sapp.invite(root, "authora", "template_owner", "trainer")
    viewer_a = sapp.invite(root, "viewera", "viewer")
    admin_b = sapp.invite(
        root,
        "adminb",
        "tenant_admin",
        "template_owner",
        "trainer",
        "auditor",
        tenants=[OTHER_TENANT],
        scope="platform",
    )

    # Create scenarios in both tenants.
    scn_a = create_approved_scenario(sapp, author_a, title="ACME Range")
    scn_b = create_approved_scenario(sapp, admin_b, title="Globex Range")

    # Record stream cursor before instance lifecycle in ACME.
    init_resp = sapp.get("/dashboard", admin_a)
    assert init_resp.status_code == 200, init_resp.text
    seq0 = init_resp.json()["last_seq"]

    # Launch an instance in ACME and an instance in GLOBEX (non-overlapping windows on shared DUT).
    inst_a = launch_over_http(sapp, author_a, scn_a, start_offset_hours=0)
    inst_b = launch_over_http(sapp, admin_b, scn_b, start_offset_hours=6)
    iid_a, res_a = inst_a["id"], inst_a["reservation_id"]

    # Attach one connected VPN session in ACME.
    gw = sapp.services.vpn_gateway
    assert isinstance(gw, SimulatedGateway)
    scope = sample_scope(res_a, tenant=TENANT, identities=("authora",)).evolve(
        tenant_prefixes={TENANT: ("10.20.0.0/16",)},
        client_pool="10.250.0.0/28",
    )
    grant = sapp.services.access.issue_grant(scope, scope.requested_grants[0], actor=root.login)
    gw.handshake(grant.public_key, since=sapp.clock.now())

    # Stream after launch for ACME has 1 coalesced instance update for iid_a (never inst_b).
    stream_launch = sapp.get("/dashboard/stream", admin_a, params={"after": seq0})
    assert stream_launch.status_code == 200
    assert stream_launch.headers["content-type"].startswith("text/event-stream")
    frames_launch = parse_sse(stream_launch.text)
    inst_frames = [f for f in frames_launch if f["event"] == "instance"]
    assert len(inst_frames) == 1
    assert inst_frames[0]["data"]["action"] == "instance.provision"
    assert inst_frames[0]["data"]["subject_id"] == iid_a
    last_id = frames_launch[-1]["id"]

    # Verify ACME tenant summary is strictly isolated to ACME.
    sum_a = sapp.get("/dashboard", admin_a).json()
    assert sum_a["scope"] == {
        "mode": "tenant",
        "tenant": TENANT,
        "available_tenants": [TENANT],
    }
    assert sum_a["scenarios"]["total"] == 1
    assert sum_a["instances"]["total"] == 1 and sum_a["instances"]["running"] == 1
    assert sum_a["vpn"]["total"] == 1 and sum_a["vpn"]["connected"] == 1
    assert sum_a["vpn"]["items"][0]["instance_id"] == iid_a
    assert sum_a["vpn"]["items"][0]["user"] == "authora"
    assert sum_a["active_users"]["total"] >= 3
    assert all(u["tenants"] == [TENANT] for u in sum_a["active_users"]["items"])
    assert sum_a["capacity_and_quota"]["sites"] == []
    assert [t["tenant"] for t in sum_a["capacity_and_quota"]["tenants"]] == [TENANT]
    assert sum_a["recent_activity"]["may_view"] is True
    assert all(ev["tenant"] == TENANT for ev in sum_a["recent_activity"]["items"])

    # Viewer without audit.view receives may_view=False and empty activity list.
    sum_viewer = sapp.get("/dashboard", viewer_a).json()
    assert sum_viewer["recent_activity"] == {"may_view": False, "total": 0, "items": []}

    # Platform admin sees all tenants + site capacity, and can filter with ?tenant=globex.
    sum_plat = sapp.get("/dashboard", root).json()
    assert sum_plat["scope"]["mode"] == "platform"
    assert set(sum_plat["scope"]["available_tenants"]) == {TENANT, OTHER_TENANT}
    assert sum_plat["scenarios"]["total"] == 2
    assert sum_plat["instances"]["total"] == 2
    assert len(sum_plat["capacity_and_quota"]["sites"]) >= 1

    sum_globex = sapp.get("/dashboard", root, params={"tenant": OTHER_TENANT}).json()
    assert sum_globex["scope"]["mode"] == "tenant"
    assert sum_globex["scope"]["tenant"] == OTHER_TENANT
    assert sum_globex["scenarios"]["total"] == 1
    assert sum_globex["instances"]["total"] == 1
    assert [t["tenant"] for t in sum_globex["capacity_and_quota"]["tenants"]] == [OTHER_TENANT]
    assert sum_globex["capacity_and_quota"]["sites"] == []
    assert inst_b["id"]

    # Suspend then teardown iid_a over HTTP; verify Last-Event-ID resumption yields 1 event each.
    sapp.clock.set(DEFAULT_EPOCH + timedelta(minutes=10))
    susp = sapp.post(f"/instances/{iid_a}/suspend", author_a)
    assert susp.status_code == 202, susp.text
    assert sapp.get("/dashboard", admin_a).json()["instances"]["suspended"] == 1

    resumed_susp = sapp.get("/dashboard/stream", admin_a, headers={"Last-Event-ID": str(last_id)})
    susp_frames = parse_sse(resumed_susp.text)
    assert len(susp_frames) == 1
    assert susp_frames[0]["data"]["action"] == "instance.suspend"
    last_id = susp_frames[0]["id"]

    td = sapp.post(f"/instances/{iid_a}/teardown", author_a, {})
    assert td.status_code == 202, td.text
    after_td = sapp.get("/dashboard", admin_a).json()["instances"]
    assert after_td["total"] == 0 and after_td["archived"] == 1

    resumed_td = sapp.get("/dashboard/stream", admin_a, headers={"Last-Event-ID": str(last_id)})
    td_frames = parse_sse(resumed_td.text)
    assert len(td_frames) == 1
    assert td_frames[0]["data"]["action"] == "instance.teardown"

    # Responses never expose WireGuard keys, private key refs, or client addresses.
    combined = init_resp.text + stream_launch.text + sapp.get("/dashboard", root).text
    for secret in (grant.public_key, grant.private_key_ref, grant.client_address, "secret://"):
        assert secret not in combined


def test_authentication_authorization_and_parameter_validation(
    sapp: SessionApp,
    root: Person,
) -> None:
    trainee = sapp.invite(root, "trainee1", "trainee")
    admin_a = sapp.invite(root, "admin1", "tenant_admin")

    # Unauthenticated -> 401
    assert sapp.get("/dashboard").status_code == 401
    assert sapp.get("/dashboard/stream").status_code == 401

    # Role without dashboard.view -> 403 policy_denied
    for path in ("/dashboard", "/dashboard/stream"):
        denied = sapp.get(path, trainee)
        assert denied.status_code == 403
        assert denied.json()["code"] == "policy_denied"

    # Non-platform-admin filtering another tenant -> 403 tenant_scope_violation
    for path in ("/dashboard", "/dashboard/stream"):
        cross = sapp.get(path, admin_a, params={"tenant": OTHER_TENANT})
        assert cross.status_code == 403
        assert cross.json()["code"] == "tenant_scope_violation"

    # Same-tenant explicit filter by non-admin is accepted and scoped to own tenant.
    own = sapp.get("/dashboard", admin_a, params={"tenant": TENANT})
    assert own.status_code == 200 and own.json()["scope"]["tenant"] == TENANT

    # Unknown query parameters -> 422 unknown_parameter
    bad_q1 = sapp.get("/dashboard", admin_a, params={"bogus": "1"})
    assert bad_q1.status_code == 422 and bad_q1.json()["code"] == "unknown_parameter"
    bad_q2 = sapp.get("/dashboard/stream", admin_a, params={"extra": "x"})
    assert bad_q2.status_code == 422 and bad_q2.json()["code"] == "unknown_parameter"

    # Malformed Last-Event-ID -> 422 last_event_id_invalid
    bad_hdr = sapp.get("/dashboard/stream", admin_a, headers={"Last-Event-ID": "not-an-int"})
    assert bad_hdr.status_code == 422 and bad_hdr.json()["code"] == "last_event_id_invalid"

    # Invalid tenant format on platform admin -> 422
    bad_tenant = sapp.get("/dashboard", root, params={"tenant": "BAD TENANT!"})
    assert bad_tenant.status_code == 422


def test_virtualization_capacity_provisioned_vms_and_poll_sse_over_http() -> None:
    vc_marker = "MARKER-HTTP-VCENTER-T77-SECRET-4410"
    clock = FixedClock(DEFAULT_EPOCH)
    roles = StaticRoleSource()
    settings = Settings(
        virtualization_monitor=True,
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1), max_failed_attempts=5),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant=TENANT, password_ref=BOOTSTRAP_REF
        ),
        tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
        job_executor="inline",
    )
    fastapi_app = create_app(
        settings,
        clock=clock,
        ids=SequentialIdFactory(),
        role_source=roles,
        environ={
            **BOOTSTRAP_ENV,
            "CR_SECRET_VCENTER_LAB_EAST_USERNAME": "svc-monitor@vsphere.local",
            "CR_SECRET_VCENTER_LAB_EAST_PASSWORD": vc_marker,
            "CR_SECRET_VCENTER_LAB_ADMIN_USERNAME": "svc-admin@vsphere.local",
            "CR_SECRET_VCENTER_LAB_ADMIN_PASSWORD": "admin-only-vc-secret-marker",
        },
    )
    client = TestClient(fastapi_app, base_url="https://testserver", raise_server_exceptions=False)
    app = SessionApp(client, fastapi_app.state.services, clock, roles)
    try:
        root = app.person(ROOT_LOGIN, ROOT_PASSWORD, TENANT)
        admin_a = app.invite(root, "admina", "tenant_admin", "range_operator")
        operator_a = app.invite(root, "operatora", "range_operator", "template_owner", "trainer")
        viewer_a = app.invite(root, "viewera", "viewer")
        admin_b = app.invite(
            root,
            "adminb",
            "tenant_admin",
            "range_operator",
            "template_owner",
            "trainer",
            tenants=[OTHER_TENANT],
            scope="platform",
        )

        # 1. Before first poll: explicit "no_data" status and null (never 0) measurements!
        pre_root = app.get("/dashboard", root).json()
        assert pre_root["virtualization_capacity"]["status"] == "no_data"
        assert pre_root["virtualization_capacity"]["has_data"] is False
        pre_mock_p = pre_root["virtualization_capacity"]["platforms"][0]
        assert pre_mock_p["hosts_total"] is None
        assert pre_mock_p["cpu_capacity_mhz"] is None
        assert pre_mock_p["reserved_vcpu"] is None
        assert pre_root["provisioned_vms"]["status"] == "no_data"
        assert pre_root["provisioned_vms"]["running"] is None
        assert pre_root["provisioned_vms"]["total"] is None

        pre_tenant = app.get("/dashboard", admin_a).json()
        assert pre_tenant["virtualization_capacity"] is None
        assert pre_tenant["provisioned_vms"]["status"] == "no_data"
        assert pre_tenant["provisioned_vms"]["running"] is None

        # Viewer without virtualization.view gets may_view=False and null capacity.
        pre_viewer = app.get("/dashboard", viewer_a).json()
        assert pre_viewer["virtualization_capacity"] is None
        assert pre_viewer["provisioned_vms"]["may_view"] is False
        assert pre_viewer["provisioned_vms"]["items"] == []

        # 2. Register a monitor-only vCenter via HTTP + a platform-admins-only vCenter.
        east_ep = "vc-http-east.lab.internal"
        priv_ep = "vc-http-priv.lab.internal"

        scn_a = create_approved_scenario(app, operator_a, title="ACME HTTP Range")
        scn_b = create_approved_scenario(app, admin_b, title="Globex HTTP Range")
        inst_a = launch_over_http(app, operator_a, scn_a, start_offset_hours=0)
        inst_b = launch_over_http(app, admin_b, scn_b, start_offset_hours=6)
        iid_a, res_a = inst_a["id"], inst_a["reservation_id"]
        iid_b, res_b = inst_b["id"], inst_b["reservation_id"]

        app.services.virtualization.readers.register_fake_reader(
            east_ep,
            FakeVSphereMonitorReader(
                endpoint=east_ep,
                clock=clock,
                datacenters=("dc-east",),
                hosts=(
                    MonitorHost(
                        name="esx-http-01",
                        datacenter="dc-east",
                        connection_state=HostConnectionState.CONNECTED,
                        maintenance_mode=False,
                        physical_cores=32,
                        cpu_capacity_mhz=76_800,
                        cpu_used_mhz=30_720,
                        cpu_usage_percent=40.0,
                        memory_total_mb=262_144,
                        memory_used_mb=131_072,
                        memory_usage_percent=50.0,
                        uptime_seconds=86_400,
                        running_vms=2,
                        total_vms=3,
                    ),
                ),
                vms=(
                    MonitorVm(
                        moid="vm-http-acme-run",
                        name="acme-web-01",
                        power_state=VmPowerState.POWERED_ON,
                        folder_path=f"/dc-east/vm/cyber-range/{res_a}",
                        datacenter="dc-east",
                        vcpu=4,
                        memory_mb=8_192,
                        storage_provisioned_bytes=40 * 1024**3,
                        storage_used_bytes=15 * 1024**3,
                        powered_on_since=DEFAULT_EPOCH,
                        running_seconds=3_600,
                        reservation_id=res_a,
                    ),
                    MonitorVm(
                        moid="vm-http-acme-off",
                        name="acme-standby-02",
                        power_state=VmPowerState.POWERED_OFF,
                        folder_path=f"/dc-east/vm/cyber-range/{res_a}",
                        datacenter="dc-east",
                        vcpu=2,
                        memory_mb=4_096,
                        storage_provisioned_bytes=20 * 1024**3,
                        storage_used_bytes=5 * 1024**3,
                        reservation_id=res_a,
                    ),
                    MonitorVm(
                        moid="vm-http-globex-run",
                        name="globex-db-01",
                        power_state=VmPowerState.POWERED_ON,
                        folder_path=f"/dc-east/vm/cyber-range/{res_b}",
                        datacenter="dc-east",
                        vcpu=8,
                        memory_mb=16_384,
                        storage_provisioned_bytes=100 * 1024**3,
                        storage_used_bytes=45 * 1024**3,
                        powered_on_since=DEFAULT_EPOCH,
                        running_seconds=7_200,
                        reservation_id=res_b,
                    ),
                ),
            ),
        )
        app.services.virtualization.readers.register_fake_reader(
            priv_ep, FakeVSphereMonitorReader(endpoint=priv_ep, clock=clock)
        )

        conn_east = app.post(
            "/connections",
            root,
            {
                "name": "http-east-vc-conn",
                "connection_type": "vcenter",
                "scope": "platform",
                "endpoint": east_ep,
                "settings": {"username": "svc-monitor@vsphere.local"},
                "credential_ref": "secret://vcenter/lab/east",
                "tls_verify": True,
            },
        )
        assert conn_east.status_code == 201, conn_east.text
        conn_priv = app.post(
            "/connections",
            root,
            {
                "name": "http-priv-vc-conn",
                "connection_type": "vcenter",
                "scope": "platform",
                "endpoint": priv_ep,
                "settings": {"username": "svc-admin@vsphere.local"},
                "credential_ref": "secret://vcenter/lab/admin",
                "tls_verify": True,
            },
        )
        assert conn_priv.status_code == 201, conn_priv.text

        plat_east = app.post(
            "/virtualization/platforms",
            root,
            {
                "name": "HTTP East vCenter",
                "kind": "vcenter",
                "connection_id": conn_east.json()["id"],
                "visibility": "all_tenants",
            },
        )
        assert plat_east.status_code == 201, plat_east.text
        east_id = plat_east.json()["id"]

        plat_priv = app.post(
            "/virtualization/platforms",
            root,
            {
                "name": "HTTP Private vCenter",
                "kind": "vcenter",
                "connection_id": conn_priv.json()["id"],
                "visibility": "platform_admins",
            },
        )
        assert plat_priv.status_code == 201, plat_priv.text
        priv_id = plat_priv.json()["id"]

        # Poll simulated mock platform first so all shared platforms are polled once east polls.
        mock_id = pre_mock_p["platform_id"]
        assert app.post(f"/virtualization/platforms/{mock_id}/poll", root, {}).status_code == 200

        # Record SSE cursor right before polling east_id over HTTP.
        seq_before_east_poll = app.get("/dashboard", root).json()["last_seq"]
        poll_resp = app.post(f"/virtualization/platforms/{east_id}/poll", root, {})
        assert poll_resp.status_code == 200, poll_resp.text

        # SSE stream delivers 1 virtualization.poll frame to root & admin_a, 0 to viewer_a!
        sse_root = parse_sse(
            app.get("/dashboard/stream", root, params={"after": seq_before_east_poll}).text
        )
        assert len(sse_root) == 1
        assert sse_root[0]["event"] == "virtualization"
        assert sse_root[0]["data"]["action"] == "virtualization.poll"
        assert sse_root[0]["data"]["subject_id"] == east_id

        sse_tenant = parse_sse(
            app.get("/dashboard/stream", admin_a, params={"after": seq_before_east_poll}).text
        )
        assert len(sse_tenant) == 1
        assert sse_tenant[0]["event"] == "virtualization"

        sse_viewer = parse_sse(
            app.get("/dashboard/stream", viewer_a, params={"after": seq_before_east_poll}).text
        )
        assert sse_viewer == []

        # Poll private platform: root receives 1 frame; tenant admin_a receives 0 frames!
        seq_before_priv_poll = app.get("/dashboard", root).json()["last_seq"]
        assert app.post(f"/virtualization/platforms/{priv_id}/poll", root, {}).status_code == 200
        assert (
            len(
                parse_sse(
                    app.get("/dashboard/stream", root, params={"after": seq_before_priv_poll}).text
                )
            )
            == 1
        )
        assert (
            parse_sse(
                app.get("/dashboard/stream", admin_a, params={"after": seq_before_priv_poll}).text
            )
            == []
        )

        # 3. Verify HTTP summary for root, ?tenant=globex, ?include_inactive_vms=false, & admin_a.
        full_root = app.get("/dashboard", root).json()
        assert full_root["virtualization_capacity"]["status"] == "ok"
        east_cap = next(
            p
            for p in full_root["virtualization_capacity"]["platforms"]
            if p["platform_id"] == east_id
        )
        assert east_cap["hosts_connected"] == 1 and east_cap["hosts_total"] == 1
        assert east_cap["hosts"][0]["name"] == "esx-http-01"
        assert full_root["provisioned_vms"]["status"] == "ok"
        assert full_root["provisioned_vms"]["powered_off"] == 1
        # First row is globex-db-01 (running_seconds=7200 > acme-web-01's 3600).
        assert full_root["provisioned_vms"]["items"][0]["name"] == "globex-db-01"
        assert full_root["provisioned_vms"]["items"][0]["instance_id"] == iid_b

        running_only_resp = app.get(
            "/dashboard", root, params={"include_inactive_vms": "false"}
        ).json()
        assert all(
            v["power_state"] == "powered_on" for v in running_only_resp["provisioned_vms"]["items"]
        )

        globex_root = app.get("/dashboard", root, params={"tenant": OTHER_TENANT}).json()
        assert globex_root["virtualization_capacity"] is not None
        assert all(v["tenant"] == OTHER_TENANT for v in globex_root["provisioned_vms"]["items"])

        acme_only = app.get("/dashboard", admin_a).json()
        assert acme_only["virtualization_capacity"] is None
        assert all(
            v["tenant"] == TENANT and v["instance_id"] == iid_a
            for v in acme_only["provisioned_vms"]["items"]
        )

        # 4. Teardown iid_a over HTTP -> removes ACME's VMs on next read & pushes 1 SSE frame.
        seq_before_td = acme_only["last_seq"]
        td_resp = app.post(f"/instances/{iid_a}/teardown", operator_a, {})
        assert td_resp.status_code == 202, td_resp.text

        acme_after_td = app.get("/dashboard", admin_a).json()
        assert acme_after_td["provisioned_vms"]["total"] == 0
        assert acme_after_td["provisioned_vms"]["items"] == []

        td_sse = parse_sse(
            app.get("/dashboard/stream", admin_a, params={"after": seq_before_td}).text
        )
        assert len(td_sse) == 1 and td_sse[0]["data"]["action"] == "instance.teardown"

        # 5. Marker secret never appears in any HTTP summary or SSE stream output.
        all_http_text = (
            json.dumps(full_root)
            + json.dumps(acme_only)
            + app.get("/dashboard/stream", root, params={"after": 0}).text
        )
        assert vc_marker not in all_http_text
        assert "secret://" not in all_http_text
    finally:
        client.close()
        app.services.close()
