"""HTTP API tests for `/api/v1/virtualization/...`, list contract, RBAC & serve.py (T75)."""

from __future__ import annotations

import logging
import threading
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
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, Role, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.providers.esxi import (
    MONITOR_AUTH_FAILED,
    MONITOR_UNREACHABLE,
    FakeVSphereMonitorReader,
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorVm,
    VmPowerState,
)
from cyberrange.rbac import Assignment, AssignmentScope, RbacRoleSource, role_content_hash

API_MARKER_SECRET = "API-VC-MARKER-SECRET-T75-55419"

QUOTA = {
    "vcpu": 500,
    "memory_mb": 1_000_000,
    "storage_gb": 100_000,
    "physical_duts": 10,
    "generator_ports": 10,
    "licenses": 10,
    "access_grants": 10,
}


@pytest.fixture
def virt_api() -> Any:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    environ = {
        **BOOTSTRAP_ENV,
        "CR_SECRET_VCENTER_API_EAST_USERNAME": "svc-east@vsphere.local",
        "CR_SECRET_VCENTER_API_EAST_PASSWORD": API_MARKER_SECRET,
        "CR_SECRET_VCENTER_API_WEST_USERNAME": "svc-west@vsphere.local",
        "CR_SECRET_VCENTER_API_WEST_PASSWORD": "west-api-secret-marker-991",
    }
    settings = Settings(
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1), max_failed_attempts=5),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant="acme", password_ref=BOOTSTRAP_REF
        ),
        tenant_quotas={"acme": QUOTA, "globex": QUOTA},
        job_executor="inline",
    )
    app = create_app(
        settings,
        clock=clock,
        ids=ids,
        environ=environ,
    )
    with TestClient(app) as client:
        sapp = SessionApp(client, app.state.services, clock, StaticRoleSource())
        root = sapp.person(ROOT_LOGIN, ROOT_PASSWORD, "acme")
        rbac_source = app.state.services.role_source
        assert isinstance(rbac_source, RbacRoleSource)

        def _invite_with_role(login: str, role: str) -> Person:
            person = sapp.invite(root, login, tenants=["acme"])
            rbac_source.store.add_assignment(
                Assignment(
                    id=f"rol_seed_{login}",
                    user_id=person.id,
                    role=role,
                    scope=AssignmentScope.TENANT,
                    tenant="acme",
                    role_hash=role_content_hash(role, None, ()),
                    created_by="seed",
                    created_at=DEFAULT_EPOCH,
                )
            )
            return person

        tenant_admin = _invite_with_role("acme-admin", Role.TENANT_ADMIN.value)
        range_op = _invite_with_role("acme-op", Role.RANGE_OPERATOR.value)
        trainee = _invite_with_role("acme-trainee", Role.TRAINEE.value)
        yield (
            sapp,
            app,
            clock,
            {
                "platform_admin": root,
                "tenant_admin": tenant_admin,
                "range_operator": range_op,
                "trainee": trainee,
            },
        )


def _make_vcenter_connection(
    api: SessionApp,
    who: Person,
    *,
    name: str = "api-east-vc",
    endpoint: str = "vc-east.api.internal",
    credential_ref: str = "secret://vcenter/api/east",
) -> str:
    res = api.post(
        "/connections",
        who,
        {
            "name": name,
            "connection_type": "vcenter",
            "scope": "platform",
            "endpoint": endpoint,
            "settings": {"username": "svc-east@vsphere.local"},
            "credential_ref": credential_ref,
            "tls_verify": True,
        },
    )
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


def test_platform_types_and_list_contract(virt_api: Any) -> None:
    api, _app, clock, actors = virt_api
    admin = actors["platform_admin"]

    # Dynamic platform-types endpoint (D22): returns vcenter today.
    types_res = api.get("/virtualization/platform-types", admin)
    assert types_res.status_code == 200
    types = types_res.json()["types"]
    assert len(types) == 1
    assert types[0]["kind"] == "vcenter"
    assert types[0]["connection_type"] == "vcenter"
    assert types[0]["requires_credential"] is True

    # Register two additional vCenter platforms so list contract runs over >= 3 items.
    for slug, ref in (
        ("east", "secret://vcenter/api/east"),
        ("west", "secret://vcenter/api/west"),
    ):
        ep = f"vc-{slug}.api.internal"
        api.services.virtualization.readers.register_fake_reader(
            ep, FakeVSphereMonitorReader(endpoint=ep, clock=clock)
        )
        cid = _make_vcenter_connection(
            api, admin, name=f"conn-{slug}", endpoint=ep, credential_ref=ref
        )
        created = api.post(
            "/virtualization/platforms",
            admin,
            {"name": f"Platform {slug.upper()}", "connection_id": cid},
        )
        assert created.status_code == 201, created.text

    body = check_contract(api, admin, "/virtualization/platforms")  # type: ignore[arg-type]
    assert body["total"] == 3

    # Exact-match filters narrow results cleanly.
    only_vc = api.get("/virtualization/platforms", admin, params={"kind": "vcenter"}).json()
    assert only_vc["total"] == 2
    only_sim_source = api.get(
        "/virtualization/platforms", admin, params={"source": "inventory_site"}
    ).json()
    assert only_sim_source["total"] == 1


def test_setup_lifecycle_probe_idempotency_poll_and_delete(
    virt_api: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api, _app, clock, actors = virt_api
    admin = actors["platform_admin"]

    ep = "vc-wizard.api.internal"
    fake = FakeVSphereMonitorReader(
        endpoint=ep,
        clock=clock,
        product_version="8.0.2",
        datacenters=("dc-wiz",),
        clusters=(
            MonitorCluster(name="cl-wiz", datacenter="dc-wiz", host_count=1, physical_cores=16),
        ),
        hosts=(
            MonitorHost(
                name="esx-wiz-01", datacenter="dc-wiz", cluster="cl-wiz", physical_cores=16
            ),
        ),
        datastores=(
            MonitorDatastore(
                name="ds-wiz-01",
                datacenter="dc-wiz",
                datastore_type="vsan",
                capacity_bytes=500 * 1024**3,
                free_bytes=300 * 1024**3,
                used_bytes=200 * 1024**3,
                used_percent=40.0,
            ),
        ),
        vms=(
            MonitorVm(
                moid="vm-wiz-01",
                name="appliance-01",
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-wiz/vm/infra",
                datacenter="dc-wiz",
                vcpu=4,
                memory_mb=8192,
            ),
        ),
    )
    api.services.virtualization.readers.register_fake_reader(ep, fake)

    # 1. Step 2 stateless pre-creation probe creates zero connections or platforms.
    before_conns = api.get("/connections", admin).json()["total"]
    before_plats = api.get("/virtualization/platforms", admin).json()["total"]

    probe_ok = api.post(
        "/virtualization/probe",
        admin,
        {
            "kind": "vcenter",
            "endpoint": ep,
            "credential_ref": "secret://vcenter/api/east",
            "username": "svc-east@vsphere.local",
            "tls_verify": True,
        },
    )
    assert probe_ok.status_code == 200, probe_ok.text
    assert probe_ok.json()["ok"] is True
    assert probe_ok.json()["product_version"] == "8.0.2"
    assert api.get("/connections", admin).json()["total"] == before_conns
    assert api.get("/virtualization/platforms", admin).json()["total"] == before_plats

    # Bad unresolved credential returns ok=False with stable reason code.
    probe_missing = api.post(
        "/virtualization/probe",
        admin,
        {
            "kind": "vcenter",
            "endpoint": ep,
            "credential_ref": "secret://vcenter/api/missing",
            "username": "svc-east@vsphere.local",
        },
    )
    assert probe_missing.status_code == 200
    assert probe_missing.json()["ok"] is False
    assert probe_missing.json()["reason"] == "credential_unresolved"

    # 2. Create connection + platform with Idempotency-Key replay & payload mismatch conflict.
    cid = _make_vcenter_connection(api, admin, name="wiz-conn", endpoint=ep)
    create_payload = {
        "name": "Wizard East vCenter",
        "kind": "vcenter",
        "connection_id": cid,
        "polling_interval_seconds": 180,
        "visibility": "shared",
        "shared_with": ["acme"],
        "metric_groups": {
            "capacity": True,
            "vm_inventory": True,
            "utilization_history": True,
            "alarms_and_events": True,
        },
        "real_vcenter_opted_in": True,
        "confirm_endpoint": ep,
    }
    first = api.post(
        "/virtualization/platforms",
        admin,
        create_payload,
        headers={"Idempotency-Key": "idem-virt-create-1"},
    )
    assert first.status_code == 201, first.text
    pid = first.json()["id"]
    assert first.headers["Location"] == f"/api/v1/virtualization/platforms/{pid}"
    assert first.json()["enabled"] is True
    assert first.json()["status"] == "no_data"
    assert first.json()["uses_default_interval"] is False

    replay = api.post(
        "/virtualization/platforms",
        admin,
        create_payload,
        headers={"Idempotency-Key": "idem-virt-create-1"},
    )
    assert replay.status_code == 201
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == pid

    mismatch = api.post(
        "/virtualization/platforms",
        admin,
        {**create_payload, "name": "Different Name"},
        headers={"Idempotency-Key": "idem-virt-create-1"},
    )
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "idempotency_conflict"

    # 3. Immediate poll returns discovered clusters, hosts, datastores, VMs.
    polled = api.post(f"/virtualization/platforms/{pid}/poll", admin, {})
    assert polled.status_code == 200, polled.text
    pbody = polled.json()
    assert pbody["succeeded"] is True
    assert pbody["cluster_count"] == 1
    assert pbody["host_count"] == 1
    assert pbody["datastore_count"] == 1
    assert pbody["vm_count"] == 1
    assert pbody["running_vm_count"] == 1
    assert pbody["platform"]["status"] == "ok"

    # 4. PATCH configuration, disable, test failure blocks enable, test recovery allows enable.
    patched = api.patch(
        f"/virtualization/platforms/{pid}",
        admin,
        {"name": "Wizard East vCenter Renamed", "polling_interval_seconds": 240},
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "Wizard East vCenter Renamed"
    assert patched.json()["polling_interval_seconds"] == 240

    disabled = api.post(f"/virtualization/platforms/{pid}/disable", admin, {})
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False
    assert disabled.json()["status"] == "disabled"

    # Polling while disabled returns 409 platform_disabled.
    poll_disabled = api.post(f"/virtualization/platforms/{pid}/poll", admin, {})
    assert poll_disabled.status_code == 409
    assert poll_disabled.json()["code"] == "platform_disabled"

    # Inject auth failure -> test reports auth_failed -> enable returns 409 platform_probe_failed.
    fake.fail_connect(MONITOR_AUTH_FAILED)
    tested_bad = api.post(f"/virtualization/platforms/{pid}/test", admin, {})
    assert tested_bad.status_code == 200
    assert tested_bad.json()["ok"] is False
    assert tested_bad.json()["reason"] == MONITOR_AUTH_FAILED

    enable_bad = api.post(f"/virtualization/platforms/{pid}/enable", admin, {})
    assert enable_bad.status_code == 409
    assert enable_bad.json()["code"] == "platform_probe_failed"

    fake.fail_connect(None)
    tested_good = api.post(f"/virtualization/platforms/{pid}/test", admin, {})
    assert tested_good.status_code == 200 and tested_good.json()["ok"] is True

    enabled = api.post(f"/virtualization/platforms/{pid}/enable", admin, {})
    assert enabled.status_code == 200 and enabled.json()["enabled"] is True

    # Two failed polls via API mark platform stale while keeping previous counts.
    fake.fail_snapshot(MONITOR_UNREACHABLE)
    p_fail1 = api.post(f"/virtualization/platforms/{pid}/poll", admin, {}).json()
    assert p_fail1["succeeded"] is False
    assert p_fail1["platform"]["status"] == "unreachable"
    assert p_fail1["vm_count"] == 1

    p_fail2 = api.post(f"/virtualization/platforms/{pid}/poll", admin, {}).json()
    assert p_fail2["succeeded"] is False
    assert p_fail2["platform"]["status"] == "stale"
    assert p_fail2["vm_count"] == 1

    # 5. Delete removes platform and its snapshot.
    deleted = api.delete(f"/virtualization/platforms/{pid}", admin)
    assert deleted.status_code == 204
    remaining_ids = [
        item["id"] for item in api.get("/virtualization/platforms", admin).json()["items"]
    ]
    assert pid not in remaining_ids

    # Marker secret appears in zero HTTP responses, audit records, or logs.
    audit_res = api.get("/audit", admin, params={"limit": 500})
    assert API_MARKER_SECRET not in audit_res.text
    assert API_MARKER_SECRET not in caplog.text


def test_rbac_and_tenant_visibility_on_virtualization_endpoints(virt_api: Any) -> None:
    api, _app, _clock, actors = virt_api
    admin = actors["platform_admin"]
    tenant_admin = actors["tenant_admin"]
    range_operator = actors["range_operator"]
    trainee = actors["trainee"]

    # Trainee lacks virtualization.view -> 403 policy_denied everywhere.
    assert api.get("/virtualization/platform-types", trainee).status_code == 403
    assert api.get("/virtualization/platforms", trainee).status_code == 403

    # Tenant admin and range operator hold virtualization.view, NOT virtualization.manage:
    # - GET /virtualization/platforms returns 200 with 0 items (no platform figures leaked!)
    # - All write/probe/test/enable/disable/poll/delete routes return 403 policy_denied
    for viewer in (tenant_admin, range_operator):
        types_r = api.get("/virtualization/platform-types", viewer)
        assert types_r.status_code == 200

        list_r = api.get("/virtualization/platforms", viewer)
        assert list_r.status_code == 200
        assert list_r.json()["items"] == []
        assert list_r.json()["total"] == 0

        for method, path, body in (
            (
                "POST",
                "/virtualization/probe",
                {"endpoint": "vc.api.internal", "credential_ref": "secret://vcenter/api/east"},
            ),
            ("POST", "/virtualization/platforms", {"name": "X", "connection_id": "con_000001"}),
            ("PATCH", "/virtualization/platforms/vpl_000001", {"name": "Y"}),
            ("POST", "/virtualization/platforms/vpl_000001/test", {}),
            ("POST", "/virtualization/platforms/vpl_000001/enable", {}),
            ("POST", "/virtualization/platforms/vpl_000001/disable", {}),
            ("POST", "/virtualization/platforms/vpl_000001/poll", {}),
            ("DELETE", "/virtualization/platforms/vpl_000001", None),
        ):
            denied = api.call(method, path, viewer, json=body)
            assert denied.status_code == 403, (viewer.login, method, path, denied.text)
            assert denied.json()["code"] == "policy_denied"

    # virtualization.manage is approver-grade and cannot be added to a custom role.
    bad_role = api.post(
        "/rbac/roles",
        admin,
        {"id": "acme.illegal_virt_mgr", "permissions": ["virtualization.manage"]},
    )
    assert bad_role.status_code == 422


def test_lifespan_collector_thread_starts_and_stops_live_without_leaking_threads(
    virt_api: Any,
) -> None:
    api, app, _clock, actors = virt_api
    admin = actors["platform_admin"]

    baseline_threads = len(threading.enumerate())
    assert not hasattr(app.state, "virtualization_collector_thread")

    for _ in range(15):
        on_res = api.call("PUT", "/settings/virtualization_monitor", admin, json={"value": True})
        assert on_res.status_code == 200, on_res.text
        assert hasattr(app.state, "virtualization_collector_thread")
        assert app.state.virtualization_collector_thread.alive is True

        off_res = api.call("PUT", "/settings/virtualization_monitor", admin, json={"value": False})
        assert off_res.status_code == 200, off_res.text
        assert not hasattr(app.state, "virtualization_collector_thread")

    assert len(threading.enumerate()) == baseline_threads


def test_e2e_serve_seeds_fake_virtualization_platform_without_touching_startup_scenarios() -> None:
    import importlib.util
    from pathlib import Path

    serve_path = Path(__file__).resolve().parents[3] / "frontend" / "e2e" / "serve.py"
    spec = importlib.util.spec_from_file_location("e2e_serve_mod", serve_path)
    assert spec is not None and spec.loader is not None
    serve_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(serve_mod)

    app = serve_mod.build_session_e2e_app()
    with TestClient(app) as client:
        sign_in = client.post(
            "/api/v1/auth/sign-in",
            json={
                "login": serve_mod.ADMIN_LOGIN,
                "password": serve_mod.ADMIN_PASS,
                "delivery": "bearer",
            },
        )
        assert sign_in.status_code == 200
        token = sign_in.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}

        # Existing T64 dashboard expectation: 0 startup scenarios & 0 startup instances!
        dash = client.get("/api/v1/dashboard", headers=headers).json()
        assert dash["scenarios"]["total"] == 0
        assert dash["instances"]["total"] == 0

        # Both the simulated mock site and lab-east vCenter are seeded and polled (`status: ok`).
        platforms = client.get("/api/v1/virtualization/platforms", headers=headers).json()["items"]
        by_name = {p["name"]: p for p in platforms}
        assert "lab-east vCenter" in by_name
        east = by_name["lab-east vCenter"]
        assert east["status"] == "ok"
        assert east["simulated"] is True
        assert east["cluster_count"] == 2
        assert east["host_count"] == 3
        assert east["datastore_count"] == 2
        assert east["vm_count"] == 2

    # Optional --seed-virtualization-instances mode seeds active instances in acme & globex
    # linked directly to provisioned VMs on lab-east vCenter.
    seeded_app = serve_mod.build_session_e2e_app(seed_virtualization_instances=True)
    with TestClient(seeded_app) as client:
        op_sign_in = client.post(
            "/api/v1/auth/sign-in",
            json={
                "login": "operator",
                "password": serve_mod.USER_PASS,
                "delivery": "bearer",
            },
        )
        assert op_sign_in.status_code == 200
        from cyberrange.domain import Principal, PrincipalKind, Role

        op_principal = Principal(
            id=op_sign_in.json()["user"]["id"],
            tenant="acme",
            kind=PrincipalKind.USER,
            roles=(Role.RANGE_OPERATOR.value,),
        )
        acme_vms = seeded_app.state.services.virtualization.list_vms(op_principal)
        assert len(acme_vms) >= 2
        assert all(v.managed and v.tenant == "acme" for v in acme_vms)
        assert any(v.platform_name == "lab-east vCenter" for v in acme_vms)
