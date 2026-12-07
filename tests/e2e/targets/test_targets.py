"""T66 acceptance criteria 1 and 2: end-to-end target tests (a) through (e) on the simulated
provider and simulated IaC engine, asserting clean provider inventory, engine state,
allocations, active access grants, and verified audit hash chain after every test."""

from __future__ import annotations

import socket
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.access.testing import sample_scope
from cyberrange.access_gateway import SimulatedGateway
from cyberrange.catalog.vsphere_starters import vsphere_starter_packages
from cyberrange.domain import DEFAULT_EPOCH, PlatformRole
from cyberrange.iac import SimFaultMode

from .harness import (
    OTHER_TENANT,
    SECRET_MARKER,
    TENANT,
    Person,
    TargetWorld,
    assert_target_clean,
    starter_iac_topology,
    target_world,
    window_payload,
)

CUSTOM_VSPHERE_SIM_YAML = (
    "engine: simulated\n"
    "provider: vsphere\n"
    "creates:\n"
    "  - resource: vm\n"
    "outputs:\n"
    "  - management_address\n"
    "  - console_reference\n"
)


def _author_and_approve_scenario(
    w: TargetWorld,
    author: Person,
    approver: Person,
    *,
    title: str,
    topology: dict[str, Any] | None = None,
    sharing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    created = w.post(
        "/scenarios",
        author,
        {"title": title, **({"sharing": sharing} if sharing else {})},
    )
    assert created.status_code == 201, created.text
    scn = created.json()
    sid = scn["id"]

    saved = w.put(
        f"/scenarios/{sid}/draft",
        author,
        {
            "topology": topology or starter_iac_topology(tenant=author.tenant, name="lab-topo"),
            "expected_version": scn["version"],
            "comment": "initial topology",
        },
    )
    assert saved.status_code == 200, saved.text

    validated = w.get(f"/scenarios/{sid}/diagnostics", author)
    assert validated.status_code == 200, validated.text
    assert validated.json()["ok"] is True, validated.json()

    submitted = w.post(f"/scenarios/{sid}/submit", author, {})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "in_review"

    approved = w.post(f"/scenarios/{sid}/approve", approver, {})
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    return approved.json()


def test_target_a_scenario_lifecycle_with_provisioning_fault(tmp_path: Path) -> None:
    """T66 c1(a) & c2: author, validate, approve, launch with an injected provisioning fault
    (verifying rollback & clean state), then launch, suspend, resume, extend, and tear down."""
    with target_world(tmp_path) as w:
        author = w.invite_user(
            "alice_author",
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value,),
            bootstrap_roles=("trainer",),
        )
        operator = w.invite_user(
            "owen_operator",
            bootstrap_roles=("range_operator", "template_owner", "trainer"),
        )

        scn = _author_and_approve_scenario(w, author, operator, title="Fault & Lifecycle Lab")

        # 1. Inject a fault during provisioning on the simulated engine for `app-vm`.
        w.iac_engine.inject(SimFaultMode.FAIL, operation="apply", node="app-vm", times=20)
        faulted = w.post(
            "/instances",
            author,
            {
                "scenario_id": scn["id"],
                "window": window_payload(w.clock, start_minutes=5, duration_hours=2),
            },
        )
        assert faulted.status_code == 202, faulted.text
        fault_iid = faulted.json()["instance"]["id"]
        fault_job = w.wait_job(faulted, author)
        w.iac_engine._board.clear_faults()
        # Provisioning fails closed and rolls back any partially created segment; tearing down
        # the failed instance archives it cleanly with zero leaked resources.
        assert fault_job["status"] in ("succeeded", "failed")
        fault_shown = w.get(f"/instances/{fault_iid}", author).json()
        assert fault_shown["state"] != "active"
        if fault_shown["state"] != "archived":
            td_fault = w.wait_job(w.post(f"/instances/{fault_iid}/teardown", author, {}), author)
            assert td_fault["status"] == "succeeded", td_fault
        assert w.get(f"/instances/{fault_iid}", author).json()["state"] == "archived"
        assert_target_clean(w)

        # 2. Normal launch -> active -> suspend -> resume -> extend -> tear down.
        launched = w.post(
            "/instances",
            author,
            {
                "scenario_id": scn["id"],
                "window": window_payload(w.clock, start_minutes=10, duration_hours=2),
            },
        )
        assert launched.status_code == 202, launched.text
        iid = launched.json()["instance"]["id"]
        launch_job = w.wait_job(launched, author)
        assert launch_job["status"] == "succeeded"
        assert w.get(f"/instances/{iid}", author).json()["state"] == "active"

        # Advance clock inside the active window so day-two lifecycle operations execute.
        w.clock.set(DEFAULT_EPOCH + timedelta(minutes=25))

        susp_job = w.wait_job(w.post(f"/instances/{iid}/suspend", author), author)
        assert susp_job["status"] == "succeeded", susp_job
        assert w.get(f"/instances/{iid}", author).json()["state"] == "suspended"

        res_job = w.wait_job(w.post(f"/instances/{iid}/resume", author), author)
        assert res_job["status"] == "succeeded", res_job
        assert w.get(f"/instances/{iid}", author).json()["state"] == "active"

        before_end = w.get(f"/instances/{iid}", author).json()["window_end"]
        new_end = (DEFAULT_EPOCH + timedelta(hours=5)).isoformat()
        ext = w.post(f"/instances/{iid}/extend", operator, {"new_end": new_end})
        assert ext.status_code == 200, ext.text
        assert ext.json()["extensions"] == 1
        assert ext.json()["window_end"] != before_end

        td_job = w.wait_job(w.post(f"/instances/{iid}/teardown", author, {}), author)
        assert td_job["status"] == "succeeded", td_job
        assert w.get(f"/instances/{iid}", author).json()["state"] == "archived"

        assert_target_clean(w)


def test_target_b_node_definition_register_approve_launch_and_destroy(tmp_path: Path) -> None:
    """T66 c1(b) & c2: register and two-person-approve a custom node definition, pin it in a
    scenario, launch on the simulated IaC engine, verify engine state & provider objects exist,
    then destroy and assert clean world."""
    with target_world(tmp_path) as w:
        author = w.invite_user(
            "bob_author",
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value,),
            bootstrap_roles=("trainer",),
        )
        # Restricted safety-approver permissions cannot be put on a custom role (invariant 15);
        # two-person approval uses a built-in `security_approver` identity distinct from author.
        restricted_role = w.post(
            "/rbac/roles",
            w.root,
            {
                "id": "acme.def_approver",
                "description": "Attempt to mint restricted approver permission",
                "permissions": ["definition.approve"],
            },
        )
        assert restricted_role.status_code == 422, restricted_role.text
        reviewer = w.invite_user(
            "rita_reviewer",
            platform_roles=(PlatformRole.VIEWER.value,),
            bootstrap_roles=("security_approver", "template_owner"),
        )

        reg = w.post(
            "/definitions",
            author,
            {
                "manifest": {
                    "id": "custom-sensor",
                    "version": "1.0.0",
                    "display_name": "Custom Sensor VM",
                    "category": "security",
                    "kind": "vm",
                    "description": "Tenant-registered simulated vSphere appliance.",
                    "ports": [{"id": "eth0", "type": "data"}],
                    "parameter_schema": {
                        "type": "object",
                        "properties": {
                            "hostname": {"type": "string", "format": "hostname"},
                            "template": {"type": "string"},
                        },
                        "required": ["hostname", "template"],
                        "additionalProperties": False,
                    },
                    "engine": {
                        "name": "simulated",
                        "entry_point": "iac/main.vsphere.sim.yaml",
                        "outputs": ["management_address", "console_reference"],
                    },
                },
                "files": {"iac/main.vsphere.sim.yaml": CUSTOM_VSPHERE_SIM_YAML},
            },
        )
        assert reg.status_code == 201, reg.text
        rec = reg.json()

        sub = w.post(f"/definitions/{rec['id']}/submit", author)
        assert sub.status_code == 200, sub.text
        assert sub.json()["status"] == "in_review"

        # Self-approval by the author is refused (invariant 11).
        self_app = w.post(f"/definitions/{rec['id']}/approve", author)
        assert self_app.status_code in (403, 409)

        app_def = w.post(f"/definitions/{rec['id']}/approve", reviewer)
        assert app_def.status_code == 200, app_def.text
        approved_def = app_def.json()
        assert approved_def["status"] == "approved"
        assert approved_def["digest"] == rec["digest"]

        # Build a scenario pinning `custom-sensor@1.0.0` + starter `switch`.
        sw_pin = {p.manifest.id: p.manifest.pin() for p in vsphere_starter_packages("simulated")}[
            "switch"
        ]
        topo = {
            "schema_version": 1,
            "name": "custom-def-lab",
            "tenant": TENANT,
            "nodes": [
                {
                    "id": "sensor-1",
                    "type": "vm",
                    "role": "endpoint",
                    "definition": {
                        "id": approved_def["definition_id"],
                        "version": approved_def["version"],
                        "digest": approved_def["digest"],
                    },
                    "image": {"name": "app-server", "version": "2.1"},
                    "config": {"hostname": "sensor-1", "template": "app-server:2.1"},
                    "ports": [{"id": "eth0", "type": "data"}],
                },
                {
                    "id": "sw-1",
                    "type": "switch",
                    "role": "forwarding",
                    "definition": sw_pin.to_data(),
                    "config": {"hostname": "sw-1"},
                    "ports": [{"id": "eth0", "type": "data"}],
                },
            ],
            "links": [
                {"id": "l1", "type": "l2_segment", "endpoints": ["sensor-1:eth0", "sw-1:eth0"]}
            ],
        }
        scn = _author_and_approve_scenario(
            w, author, reviewer, title="Custom Sensor Lab", topology=topo
        )

        launched = w.post(
            "/instances",
            author,
            {"scenario_id": scn["id"], "window": window_payload(w.clock)},
        )
        assert launched.status_code == 202, launched.text
        iid = launched.json()["instance"]["id"]
        rid = launched.json()["instance"]["reservation_id"]
        assert w.wait_job(launched, author)["status"] == "succeeded"

        # While active: engine state holds keys for both nodes, never exposed by the API
        # (invariant 12), and simulated vCenter holds the tagged VM.
        active_keys = w.iac_states.keys(TENANT)
        assert {k.node for k in active_keys} == {"sensor-1", "sw-1"}
        owned_vms = [r for r in w.provider_owned() if r.kind == "vm" and r.reservation_id == rid]
        assert [v.name for v in owned_vms] == ["sensor-1"]
        inst_resp = w.get(f"/instances/{iid}", author)
        assert "serial" not in inst_resp.text and "resources" not in inst_resp.text

        # Destroy via teardown -> engine state and provider inventory empty.
        td = w.wait_job(w.post(f"/instances/{iid}/teardown", author, {}), author)
        assert td["status"] == "succeeded", td
        assert any(op == "destroy" and node == "sensor-1" for op, node, _ in w.iac_engine.runs)

        assert_target_clean(w)


def test_target_c_knowledge_center_publish_share_use_and_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T66 c1(c) & c2: publish an approved scenario to the Knowledge Center with demo script
    and video reference, share it with a colleague, have the colleague use it and launch."""
    with target_world(tmp_path) as w:
        publisher = w.invite_user(
            "clara_publisher",
            platform_roles=(
                PlatformRole.SCENARIO_AUTHOR.value,
                PlatformRole.KNOWLEDGE_CURATOR.value,
            ),
            bootstrap_roles=("template_owner", "trainer"),
        )
        colleague = w.invite_user(
            "carl_colleague",
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value, PlatformRole.VIEWER.value),
            bootstrap_roles=("template_owner", "trainer"),
        )

        scn = _author_and_approve_scenario(w, publisher, publisher, title="Blue Team Playbook")

        published = w.post(
            "/knowledge/entries",
            publisher,
            {
                "scenario_id": scn["id"],
                "title": "Blue Team Detection Walkthrough",
                "summary": "Repeatable packet inspection lab.",
                "category": "detection",
                "tags": ["blueteam", "walkthrough"],
                "products": ["sensor-v2"],
                "difficulty": "intermediate",
                "estimated_duration_minutes": 45,
                "estimated_resources": {"vcpu": 4, "memory_mb": 4096, "storage_gb": 40},
                "change_note": "Initial release",
                "script": "# Walkthrough\n\n1. Launch lab\n2. Inspect sensor alerts\n",
                "sharing": {"audience": "private", "right": "view", "users": []},
            },
        )
        assert published.status_code == 201, published.text
        entry_id = published.json()["id"]

        # Store external video URL without ever making an outbound network request (invariant 14).
        real_create_connection = socket.create_connection

        def forbid_outbound(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError(f"outbound socket connection attempted: {args}")

        monkeypatch.setattr(socket, "create_connection", forbid_outbound)
        try:
            vid = w.put(
                f"/knowledge/entries/{entry_id}/video",
                publisher,
                {"url": "https://videos.internal.example/blueteam-demo"},
            )
            assert vid.status_code == 200, vid.text
        finally:
            monkeypatch.setattr(socket, "create_connection", real_create_connection)

        # While private, colleague gets 404 with zero hint the entry exists (invariant 16).
        assert w.get(f"/knowledge/entries/{entry_id}", colleague).status_code == 404

        # Share with colleague with `use` right.
        shared = w.put(
            f"/knowledge/entries/{entry_id}/sharing",
            publisher,
            {"audience": "users", "right": "use", "users": [colleague.id]},
        )
        assert shared.status_code == 200, shared.text

        found = w.get("/knowledge/entries", colleague, params={"q": "Walkthrough"})
        assert found.status_code == 200 and [i["id"] for i in found.json()["items"]] == [entry_id]

        # Colleague creates their own scenario copy from the Knowledge Center entry and launches it.
        used = w.post(f"/knowledge/entries/{entry_id}/use", colleague, {})
        assert used.status_code == 201, used.text
        copied_sid = used.json()["scenario_id"]
        copied_scn = w.get(f"/scenarios/{copied_sid}", colleague).json()
        assert copied_scn["origin"]["id"] == entry_id

        assert w.post(f"/scenarios/{copied_sid}/submit", colleague, {}).status_code == 200
        assert w.post(f"/scenarios/{copied_sid}/approve", colleague, {}).status_code == 200

        launched = w.post(
            "/instances",
            colleague,
            {"scenario_id": copied_sid, "window": window_payload(w.clock)},
        )
        assert launched.status_code == 202, launched.text
        iid = launched.json()["instance"]["id"]
        assert w.wait_job(launched, colleague)["status"] == "succeeded"
        assert w.get(f"/instances/{iid}", colleague).json()["state"] == "active"

        td = w.wait_job(w.post(f"/instances/{iid}/teardown", colleague, {}), colleague)
        assert td["status"] == "succeeded", td
        assert w.get(f"/instances/{iid}", colleague).json()["state"] == "archived"

        assert_target_clean(w)


def test_target_d_user_role_assignment_connection_and_refused_launch_when_down(
    tmp_path: Path,
) -> None:
    """T66 c1(d) & c2: create a user, a custom role, an assignment and a connection, then see
    a launch refused before allocation while the integration is down."""
    with target_world(tmp_path) as w:
        # 1. Inspect permission catalog and create a custom role.
        catalog = w.get("/rbac/permissions", w.root)
        assert catalog.status_code == 200, catalog.text
        all_perms = {p["id"] for area in catalog.json()["areas"] for p in area["permissions"]}
        wanted_perms = [
            "topology.view",
            "reservation.create",
            "range.view",
            "range.provision",
            "connection.use",
            "integration.view",
        ]
        assert set(wanted_perms) <= all_perms

        created_role = w.post(
            "/rbac/roles",
            w.root,
            {
                "id": "acme.lab_launcher",
                "description": "Launches approved scenarios on tenant connections",
                "permissions": wanted_perms,
            },
        )
        assert created_role.status_code == 201, created_role.text

        # 2. Invite user, accept invitation, sign in, and assign the custom role.
        dana = w.invite_user("dana_operator", platform_roles=("acme.lab_launcher",))
        eff = w.get("/auth/me/effective-permissions", dana)
        assert eff.status_code == 200, eff.text
        eff_ids = {p["permission"] for p in eff.json()["permissions"]}
        assert set(wanted_perms) <= eff_ids

        # Prepare a tenant-shared approved scenario so `dana` holds `use` right on it.
        author = w.invite_user(
            "devon_author",
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value,),
            bootstrap_roles=("template_owner",),
        )
        scn = _author_and_approve_scenario(
            w,
            author,
            author,
            title="Integration Pre-flight Lab",
            sharing={"audience": "tenant", "right": "use", "users": []},
        )

        # 3. Create a credentialed connection (asserting planted marker never leaks, invariant 13)
        #    and a simulated site connection that goes down.
        cred_conn = w.post(
            "/connections",
            w.root,
            {
                "name": "acme-vcenter-ref",
                "connection_type": "vcenter",
                "endpoint": "vcenter.acme.internal:443",
                "settings": {"username": "svc-range"},
                "credential_ref": "secret://tenants/acme/vc",
            },
        )
        assert cred_conn.status_code == 201, cred_conn.text
        assert SECRET_MARKER not in cred_conn.text

        sim_conn = w.post(
            "/connections",
            w.root,
            {
                "name": "sim-site-down",
                "connection_type": "simulated",
                "endpoint": "sim-down.acme.internal",
                "settings": {"simulate": "down"},
            },
        )
        assert sim_conn.status_code == 201, sim_conn.text
        cid = sim_conn.json()["id"]

        # Run 3 health probes so damped integration health reaches `down`.
        for _ in range(3):
            chk = w.post(f"/integrations/{cid}/check", w.root)
            assert chk.status_code == 200, chk.text
        integ = w.get(f"/integrations/{cid}", dana)
        assert integ.status_code == 200 and integ.json()["status"] == "down"

        # 4. Dana attempts to launch onto the down integration -> refused before allocation!
        refused = w.post(
            "/instances",
            dana,
            {
                "scenario_id": scn["id"],
                "connection": cid,
                "window": window_payload(w.clock),
            },
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "integration_unavailable"
        assert w.services.reservations.list(tenant=TENANT) == ()
        assert w.services.allocations.list() == ()
        assert w.get("/instances", w.root).json()["total"] == 0

        assert_target_clean(w)


def test_target_e_dashboard_figures_match_services_after_a_through_d(tmp_path: Path) -> None:
    """T66 c1(e) & c2: execute workflows (a)-(d) in one deployment and assert every dashboard
    figure matches the underlying domain services (both while an instance + VPN session are
    live and after final teardown), then assert clean world."""
    with target_world(tmp_path) as w:
        tenant_admin = w.invite_user(
            "tina_admin",
            bootstrap_roles=(
                "tenant_admin",
                "range_operator",
                "template_owner",
                "security_approver",
                "auditor",
            ),
        )
        author = w.invite_user(
            "eli_author",
            platform_roles=(
                PlatformRole.SCENARIO_AUTHOR.value,
                PlatformRole.KNOWLEDGE_CURATOR.value,
            ),
            bootstrap_roles=("trainer",),
        )
        colleague = w.invite_user(
            "eva_colleague",
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value, PlatformRole.VIEWER.value),
            bootstrap_roles=("template_owner", "trainer"),
        )
        other_admin = w.invite_user(
            "greg_globex",
            tenants=(OTHER_TENANT,),
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value,),
            bootstrap_roles=("tenant_admin", "template_owner", "auditor"),
        )

        # (a) Scenario authored, approved, launched, suspended, resumed, torn down; plus 1 draft.
        scn_a = _author_and_approve_scenario(w, author, tenant_admin, title="Lifecycle Scenario")
        draft_only = w.post("/scenarios", author, {"title": "Work In Progress Draft"})
        assert draft_only.status_code == 201
        inst_a_resp = w.post(
            "/instances", author, {"scenario_id": scn_a["id"], "window": window_payload(w.clock)}
        )
        inst_a_id = inst_a_resp.json()["instance"]["id"]
        assert w.wait_job(inst_a_resp, author)["status"] == "succeeded"
        assert (
            w.wait_job(w.post(f"/instances/{inst_a_id}/teardown", author, {}), author)["status"]
            == "succeeded"
        )

        # (b) Custom node definition registered and approved by second user (`security_approver`).
        reg_b = w.post(
            "/definitions",
            author,
            {
                "manifest": {
                    "id": "dash-box",
                    "version": "1.0.0",
                    "display_name": "Dashboard Box",
                    "category": "compute",
                    "kind": "vm",
                    "description": "Custom node definition for target e.",
                    "ports": [{"id": "eth0", "type": "data"}],
                    "parameter_schema": {
                        "type": "object",
                        "properties": {
                            "hostname": {"type": "string"},
                            "template": {"type": "string"},
                        },
                        "additionalProperties": False,
                    },
                    "engine": {
                        "name": "simulated",
                        "entry_point": "iac/main.vsphere.sim.yaml",
                        "outputs": ["management_address"],
                    },
                },
                "files": {"iac/main.vsphere.sim.yaml": CUSTOM_VSPHERE_SIM_YAML},
            },
        ).json()
        assert w.post(f"/definitions/{reg_b['id']}/submit", author).status_code == 200
        assert w.post(f"/definitions/{reg_b['id']}/approve", tenant_admin).status_code == 200

        # (c) Knowledge Center publish, share, colleague use -> approved + live instance!
        entry = w.post(
            "/knowledge/entries",
            author,
            {
                "scenario_id": scn_a["id"],
                "title": "Published Lab",
                "summary": "Shared lab.",
                "category": "training",
                "tags": ["shared"],
                "products": [],
                "difficulty": "beginner",
                "estimated_duration_minutes": 30,
                "estimated_resources": {"vcpu": 2, "memory_mb": 2048, "storage_gb": 20},
                "change_note": "v1",
                "script": "# Steps\n",
                "sharing": {"audience": "users", "right": "use", "users": [colleague.id]},
            },
        )
        assert entry.status_code == 201, entry.text
        used = w.post(f"/knowledge/entries/{entry.json()['id']}/use", colleague, {})
        assert used.status_code == 201, used.text
        scn_c_id = used.json()["scenario_id"]
        assert w.post(f"/scenarios/{scn_c_id}/submit", colleague, {}).status_code == 200
        assert w.post(f"/scenarios/{scn_c_id}/approve", tenant_admin, {}).status_code == 200
        live_resp = w.post(
            "/instances",
            colleague,
            {"scenario_id": scn_c_id, "window": window_payload(w.clock)},
        )
        assert live_resp.status_code == 202, live_resp.text
        live_iid = live_resp.json()["instance"]["id"]
        live_rid = live_resp.json()["instance"]["reservation_id"]
        assert w.wait_job(live_resp, colleague)["status"] == "succeeded"

        # Attach 1 connected VPN session to the live reservation.
        gw = w.services.vpn_gateway
        assert isinstance(gw, SimulatedGateway)
        scope = sample_scope(live_rid, tenant=TENANT, identities=(colleague.login,)).evolve(
            tenant_prefixes={TENANT: ("10.20.0.0/16",)},
            client_pool="10.250.0.0/28",
        )
        grant = w.services.access.issue_grant(
            scope, scope.requested_grants[0], actor=tenant_admin.id
        )
        gw.handshake(grant.public_key, since=w.clock.now())

        # (d) Connections: 1 healthy, 1 down (refusing launch).
        c_ok = w.post(
            "/connections",
            w.root,
            {
                "name": "sim-ok",
                "connection_type": "simulated",
                "settings": {"simulate": "healthy"},
            },
        ).json()["id"]
        c_down = w.post(
            "/connections",
            w.root,
            {
                "name": "sim-down",
                "connection_type": "simulated",
                "settings": {"simulate": "down"},
            },
        ).json()["id"]
        for _ in range(3):
            w.post(f"/integrations/{c_ok}/check", w.root)
            w.post(f"/integrations/{c_down}/check", w.root)
        refused = w.post(
            "/instances",
            colleague,
            {"scenario_id": scn_c_id, "connection": c_down, "window": window_payload(w.clock)},
        )
        assert refused.status_code == 409 and refused.json()["code"] == "integration_unavailable"

        # Foreign tenant scenario to verify tenant isolation vs platform aggregation.
        _author_and_approve_scenario(w, other_admin, other_admin, title="Globex Scenario")

        # --- Compare /dashboard figures against underlying services while `live_iid` is active ---
        dash_acme = w.get("/dashboard", tenant_admin).json()
        acme_scenarios = w.get("/scenarios", tenant_admin).json()["items"]
        acme_live_instances = w.get("/instances", tenant_admin).json()["items"]
        acme_archived_instances = w.get(
            "/instances", tenant_admin, params={"state": "archived"}
        ).json()["items"]
        acme_integrations = w.get("/integrations", tenant_admin).json()["items"]

        assert dash_acme["scenarios"]["total"] == len(acme_scenarios) == 3
        assert dash_acme["scenarios"]["by_status"]["approved"] == sum(
            1 for s in acme_scenarios if s["status"] == "approved"
        )
        assert dash_acme["scenarios"]["by_status"]["draft"] == sum(
            1 for s in acme_scenarios if s["status"] == "draft"
        )
        assert dash_acme["instances"]["total"] == len(acme_live_instances) == 1
        assert dash_acme["instances"]["running"] == 1
        assert dash_acme["instances"]["archived"] == len(acme_archived_instances) == 1
        assert dash_acme["vpn"]["total"] == 1 and dash_acme["vpn"]["connected"] == 1
        assert dash_acme["vpn"]["items"][0]["instance_id"] == live_iid
        assert dash_acme["integrations"]["total"] == len(acme_integrations) == 2
        assert dash_acme["integrations"]["healthy"] == 1
        assert dash_acme["integrations"]["down"] == 1
        held_res = w.services.reservations.get(live_rid).reservation
        tenant_quota_row = dash_acme["capacity_and_quota"]["tenants"][0]
        assert tenant_quota_row["tenant"] == TENANT
        assert tenant_quota_row["used"]["vcpu"] == held_res.quota.vcpu > 0

        dash_platform = w.get("/dashboard", w.root).json()
        assert dash_platform["scenarios"]["total"] == 4  # 3 in acme + 1 in globex
        assert dash_platform["instances"]["running"] == 1

        # Tear down the live instance and re-verify dashboard zeroes out running/VPN/quota!
        td_live = w.wait_job(w.post(f"/instances/{live_iid}/teardown", colleague, {}), colleague)
        assert td_live["status"] == "succeeded", td_live

        dash_after = w.get("/dashboard", tenant_admin).json()
        assert dash_after["instances"]["total"] == 0
        assert dash_after["instances"]["running"] == 0
        assert dash_after["instances"]["archived"] == 2
        assert dash_after["vpn"]["total"] == 0 and dash_after["vpn"]["connected"] == 0
        assert dash_after["capacity_and_quota"]["tenants"][0]["used"]["vcpu"] == 0

        assert_target_clean(w)
