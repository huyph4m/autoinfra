"""HTTP API tests for Virtualization Networking, Core IPAM, Tagging, Conflicts, and Strict
Per-User IP Range Enforcement during Instance Provisioning."""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from tests.api.core.harness import Person, SessionApp

from cyberrange.api import Settings, create_app
from cyberrange.api.roles import StaticRoleSource
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, PlatformRole, Role, SequentialIdFactory
from cyberrange.rbac import Assignment, AssignmentScope, RbacRoleSource, role_content_hash

from ..conftest import BIG_QUOTA, FAST_IDENTITY

ROOT_LOGIN = "ipam-root"
ROOT_PASSWORD = "Root-Password-99!"
BOOTSTRAP_REF = "secret://bootstrap/ipam-root"


def _make_session_app() -> tuple[SessionApp, Person, Person, Person]:
    clock = FixedClock(DEFAULT_EPOCH)
    settings = Settings(
        identity_config=FAST_IDENTITY,
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN,
            display_name="Platform Admin",
            tenant="acme",
            password_ref=BOOTSTRAP_REF,
        ),
        tenant_quotas={"acme": BIG_QUOTA, "globex": BIG_QUOTA},
        job_executor="inline",
    )
    app = create_app(
        settings,
        clock=clock,
        ids=SequentialIdFactory(),
        environ={"CR_SECRET_BOOTSTRAP_IPAM_ROOT_PASSWORD": ROOT_PASSWORD},
    )
    client = TestClient(app)
    sapp = SessionApp(client, app.state.services, clock, StaticRoleSource())
    root = sapp.person(ROOT_LOGIN, ROOT_PASSWORD, "acme")
    rbac_source = app.state.services.role_source
    assert isinstance(rbac_source, RbacRoleSource)

    def _invite(login: str, tenant: str, roles: tuple[str, ...]) -> Person:
        person = sapp.invite(root, login, tenants=[tenant], scope="platform")
        for idx, role in enumerate(roles):
            rbac_source.store.add_assignment(
                Assignment(
                    id=f"rol_seed_{login}_{idx}",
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

    fresh_op = _invite(
        "fresh-op",
        "acme",
        (
            PlatformRole.SCENARIO_AUTHOR.value,
            Role.TEMPLATE_OWNER.value,
            Role.TRAINER.value,
            Role.RANGE_OPERATOR.value,
        ),
    )
    other_viewer = _invite("globex-viewer", "globex", (PlatformRole.VIEWER.value,))
    return sapp, root, fresh_op, other_viewer


def test_virtual_networks_ipam_crud_calculator_scan_and_strict_provisioning_flow() -> None:
    sapp, root, fresh_op, other_viewer = _make_session_app()
    try:
        # 1. Poll default simulated platform so virtual switches/dSwitches/portgroups/VLANs exist
        plats = sapp.get("/virtualization/platforms", root).json()["items"]
        assert plats
        pid = plats[0]["id"]
        poll = sapp.post(f"/virtualization/platforms/{pid}/poll", root, {})
        assert poll.status_code == 200, poll.text

        # 2. Virtual Networks endpoint reports vSwitch, dSwitch, PortGroups, and VLANs
        vnets = sapp.get("/virtualization/networks", root)
        assert vnets.status_code == 200, vnets.text
        vb = vnets.json()
        assert vb["standard_switch_count"] >= 1
        assert vb["distributed_switch_count"] >= 1
        assert vb["portgroup_count"] >= 2
        assert vb["vlan_count"] >= 1
        assert any(s["name"] == "vSwitch0" for s in vb["switches"])
        assert any(s["switch_type"] == "distributed" for s in vb["switches"])

        # 3. IPAM Scan discovers host VMkernel IPs & portgroup subnets
        scan = sapp.post("/virtualization/ipam/scan", root, {})
        assert scan.status_code == 200, scan.text
        assert scan.json()["platforms_scanned"] >= 1
        assert scan.json()["ips_scanned"] >= 1

        # 4. CIDR Subnetting & Planning Calculator
        calc = sapp.post(
            "/virtualization/ipam/calculator",
            root,
            {"cidr": "10.99.0.0/22", "split_prefix": 24},
        )
        assert calc.status_code == 200, calc.text
        cb = calc.json()
        assert cb["calculation"]["usable_hosts"] == 1022
        assert len(cb["planned_blocks"]) == 4
        assert all(b["available"] for b in cb["planned_blocks"])

        # 5. Create supernet, split it, tag and assign a child range
        created = sapp.post(
            "/virtualization/ipam/subnets",
            root,
            {
                "name": "Cyber Lab Supernet",
                "cidr": "10.99.0.0/23",
                "tenant": "acme",
                "is_supernet": True,
                "plane": "lab_data",
                "vlan_id": 155,
                "tags": ["env:lab"],
            },
        )
        assert created.status_code == 201, created.text
        supernet_id = created.json()["id"]

        split = sapp.post(
            f"/virtualization/ipam/subnets/{supernet_id}/split",
            root,
            {"target_prefix": 24, "tags": ["pool:training"]},
        )
        assert split.status_code == 201, split.text
        assert split.json()["total"] == 2
        child_id = split.json()["items"][0]["id"]

        patched = sapp.patch(
            f"/virtualization/ipam/subnets/{child_id}",
            root,
            {"assigned_user": "alice-tag", "tags": ["team:blue", "vlan:155"]},
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["assigned_user"] == "alice-tag"
        assert "user:alice-tag" in patched.json()["tags"]
        assert "team:blue" in patched.json()["tags"]

        # 6. STRICT PROVISIONING ENFORCEMENT (Decision A1):
        # Create an approved scenario for `fresh-op` (who has NO assigned IP range yet)
        made = sapp.post(
            "/templates/trainee-sandbox/scenarios",
            fresh_op,
            {"title": "Strict IPAM Lab", "variables": {"cohort_size": 1}},
        )
        assert made.status_code == 201, made.text
        sid = made.json()["id"]
        assert sapp.post(f"/scenarios/{sid}/submit", fresh_op, {}).status_code == 200
        assert sapp.post(f"/scenarios/{sid}/approve", fresh_op, {}).status_code == 200

        start = DEFAULT_EPOCH + timedelta(hours=1)
        win = {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}

        # Unassigned user is REFUSED before any allocation!
        refused = sapp.post("/instances", fresh_op, {"scenario_id": sid, "window": win})
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "user_ip_range_required"

        # Platform Admin assigns tagged IP ranges to `fresh-op` via IPAM auto-assign API
        assigned = sapp.post(
            "/virtualization/ipam/user-ranges/auto-assign",
            root,
            {
                "user": fresh_op.id,
                "tenant": "acme",
                "tags": ["cohort:2026", "team:purple"],
            },
        )
        assert assigned.status_code == 201, assigned.text
        assert assigned.json()["total"] >= 1

        # Now `fresh-op` launches the exact same scenario and SUCCEEDS inside their tagged range!
        ok_launch = sapp.post("/instances", fresh_op, {"scenario_id": sid, "window": win})
        assert ok_launch.status_code == 202, ok_launch.text

        # Tracked component IPs appear in IP Address Tracker tagged with fresh_op & cohort:2026
        tracked = sapp.get(
            "/virtualization/ipam/addresses",
            root,
            params={"assigned_user": fresh_op.id, "tag": "cohort:2026"},
        )
        assert tracked.status_code == 200, tracked.text
        assert tracked.json()["total"] >= 1
        assert all(a["assigned_user"] == fresh_op.id for a in tracked.json()["items"])
        assert all("cohort:2026" in a["tags"] for a in tracked.json()["items"])

        # Non-admin user in another tenant cannot see platform switches or acme ranges (Inv. 16)
        other_vnets = sapp.get("/virtualization/networks", other_viewer)
        assert other_vnets.status_code in (200, 403)
        if other_vnets.status_code == 200:
            assert other_vnets.json()["switches"] == []

        # IPAM Summary reflects subnets, user ranges, tracked IPs, switches, dSwitches, VLANs
        summary = sapp.get("/virtualization/ipam/summary", root)
        assert summary.status_code == 200, summary.text
        sb = summary.json()
        assert sb["user_range_count"] >= 1
        assert sb["tracked_ips"] >= 1
        assert sb["switches"] >= 1
        assert sb["dswitches"] >= 1
    finally:
        sapp.client.close()
        sapp.services.close()
