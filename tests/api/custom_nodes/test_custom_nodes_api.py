"""API & provisioning tests for Custom Nodes (Option 1 Pre-Script & Option 2 AI Agent)."""

from __future__ import annotations

from datetime import timedelta

from tests.api.conftest import (
    ADMIN,
    AUTHOR,
    OPERATOR,
    OTHER_ADMIN,
    SEC_APPROVER,
    TRAINER,
    World,
)


def _future_window(world: World) -> dict[str, str]:
    start = world.services.clock.now() + timedelta(hours=1)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}


def test_custom_node_prescript_lifecycle_and_vm_provisioning(world: World) -> None:
    # 1. Validate Option 1 pre-script (safe vs rejected secret)
    bad = world.api.post(
        "/custom-nodes/validate-script",
        AUTHOR,
        {
            "os_family": "linux",
            "interpreter": "bash",
            "script": "export DB_PASSWORD=hardcoded-secret-999\n",
        },
    )
    assert bad.status_code == 200
    assert bad.json()["ok"] is False
    assert any(f["code"] == "secret_in_script" for f in bad.json()["findings"])

    good = world.api.post(
        "/custom-nodes/validate-script",
        AUTHOR,
        {
            "os_family": "linux",
            "interpreter": "bash",
            "script": "# --- Install web\napt-get install -y nginx\nsystemctl enable --now nginx\n",
        },
    )
    assert good.status_code == 200
    assert good.json()["ok"] is True

    # 2. Create custom node (Option 1: Pre-Script) and submit for review
    created = world.api.post(
        "/custom-nodes",
        AUTHOR,
        {
            "definition_id": "custom-nginx-vm",
            "display_name": "Custom Nginx VM",
            "category": "compute",
            "kind": "vm",
            "description": "Linux VM customized via Option 1 Pre-Script.",
            "base_image": "ubuntu-22.04-lts",
            "os_family": "linux",
            "vcpu": 2,
            "memory_mb": 2048,
            "storage_gb": 20,
            "customization_mode": "pre_script",
            "pre_script": {
                "interpreter": "bash",
                "script": (
                    "# --- Install nginx\n"
                    "apt-get install -y nginx\n"
                    "systemctl enable --now nginx\n"
                    "ufw allow 8080/tcp\n"
                ),
                "run_as": "root",
                "verify_checks": [
                    {"kind": "service_active", "target": "nginx"},
                    {"kind": "port_listening", "target": "8080"},
                ],
            },
            "submit_for_review": True,
        },
    )
    assert created.status_code == 201, created.text
    node_data = created.json()
    record_id = node_data["id"]
    assert node_data["status"] == "in_review"
    assert node_data["os_customization"]["mode"] == "pre_script"
    assert node_data["os_customization"]["interpreter"] == "bash"

    # 3. Tenant isolation: tenant-b cannot see tenant-a's custom node (Invariant 16)
    other_get = world.api.get(f"/custom-nodes/{record_id}", OTHER_ADMIN)
    assert other_get.status_code == 404

    # 4. Simulate dry-run before approval
    sim = world.api.post(
        f"/custom-nodes/{record_id}/simulate-run",
        ADMIN,
        {"node_name": "preview-nginx"},
    )
    assert sim.status_code == 200, sim.text
    sim_body = sim.json()
    assert sim_body["status"] == "succeeded"
    assert sim_body["mode"] == "pre_script"
    assert all(s["verified"] for s in sim_body["steps"])

    # 5. Second-identity approval (Invariant 11)
    approved = world.api.post(f"/definitions/{record_id}/approve", SEC_APPROVER)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    # 6. Verify it appears in /custom-nodes list and in /definitions/palette for Designer
    listed = world.api.get("/custom-nodes?mode=pre_script", TRAINER)
    assert listed.status_code == 200
    assert any(item["definition_id"] == "custom-nginx-vm" for item in listed.json()["items"])

    # Viewer without definition.manage sees summary but never raw iac/ script
    viewer_detail = world.api.get(f"/custom-nodes/{record_id}", TRAINER)
    assert viewer_detail.status_code == 200
    assert viewer_detail.json()["os_customization"]["mode"] == "pre_script"
    assert viewer_detail.json()["os_customization_spec"] is None

    # 7. Create a scenario pinning this custom node, approve it, launch an instance, and verify
    #    compute.workload.customize_os executed in bootstrap stage and report is recorded!
    pin = {
        "id": node_data["definition_id"],
        "version": node_data["version"],
        "digest": node_data["digest"],
    }
    scn = world.api.post(
        "/scenarios",
        AUTHOR,
        {
            "title": "Custom Pre-Script Range",
            "sharing": {"audience": "tenant", "right": "use"},
        },
    )
    assert scn.status_code == 201, scn.text
    scn_id = scn.json()["id"]

    topology = {
        "name": "Custom Pre-Script Range",
        "tenant": "tenant-a",
        "nodes": [
            {
                "id": "web",
                "type": "vm",
                "role": "application",
                "plane": "lab_data",
                "definition": pin,
                "ports": [
                    {"id": "mgmt", "type": "management"},
                    {"id": "eth0", "type": "data"},
                ],
                "config": {"hostname": "web.range.internal"},
            },
            {
                "id": "seg",
                "type": "network",
                "role": "forwarding",
                "plane": "lab_data",
                "ports": [{"id": "p0", "type": "data"}],
            },
        ],
        "links": [
            {
                "id": "l1",
                "type": "l2_segment",
                "plane": "lab_data",
                "endpoints": [
                    {"node": "web", "port": "eth0"},
                    {"node": "seg", "port": "p0"},
                ],
            }
        ],
    }
    saved = world.api.put(
        f"/scenarios/{scn_id}/draft",
        AUTHOR,
        {"topology": topology, "expected_version": scn.json()["version"]},
    )
    assert saved.status_code == 200, saved.text
    assert (
        world.api.post(f"/scenarios/{scn_id}/submit", AUTHOR, {"comment": "ready"}).status_code
        == 200
    )
    assert (
        world.api.post(f"/scenarios/{scn_id}/approve", AUTHOR, {"comment": "ok"}).status_code == 200
    )

    world.api.post(
        "/virtualization/ipam/user-ranges/auto-assign",
        ADMIN,
        {"user": OPERATOR.id, "tenant": "tenant-a"},
    )
    launched = world.api.post(
        "/instances",
        OPERATOR,
        {"scenario_id": scn_id, "window": _future_window(world)},
        headers={"Idempotency-Key": "custom-prescript-launch-1"},
    )
    assert launched.status_code == 202, launched.text
    job_id = launched.json()["job"]["id"]
    job_res = world.api.get(f"/jobs/{job_id}", OPERATOR)
    assert job_res.status_code == 200
    assert job_res.json()["status"] == "succeeded", job_res.text
    inst_id = launched.json()["instance"]["id"]

    status_res = world.api.get(f"/instances/{inst_id}/status", OPERATOR)
    assert status_res.status_code == 200, status_res.text
    timeline = status_res.json()["timeline"]
    ops = [s["operation"] for s in timeline if s["target"] == "web"]
    assert "compute.workload.customize_os" in ops
    assert ops.index("compute.workload.power_on") < ops.index("compute.workload.customize_os")
    assert ops.index("compute.workload.customize_os") < ops.index("compute.workload.snapshot")

    cust_res = world.api.get(f"/instances/{inst_id}/customizations", OPERATOR)
    assert cust_res.status_code == 200, cust_res.text
    reports = cust_res.json()["items"]
    assert len(reports) == 1
    assert reports[0]["node_id"] == "web"
    assert reports[0]["mode"] == "pre_script"
    assert reports[0]["status"] == "succeeded"


def test_custom_node_ai_agent_preview_create_and_vm_provisioning(world: World) -> None:
    # 1. Preview Option 2 AI Agent OS customization plan
    instruction = (
        "Install nginx and fail2ban, harden SSH to key-only auth, "
        "create analyst user named soc_analyst, expose health endpoint on port 8080, "
        "and enable auditd logging."
    )
    preview = world.api.post(
        "/custom-nodes/ai-plan-preview",
        AUTHOR,
        {
            "os_family": "linux",
            "instruction": instruction,
            "allowed_capabilities": [
                "packages",
                "services",
                "users",
                "hardening",
                "web_app",
                "firewall",
                "observability",
            ],
        },
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    assert plan["provider_mode"] == "deterministic"
    assert len(plan["steps"]) >= 5

    # 2. Prohibited AI instruction is rejected fail-closed (422)
    bad_preview = world.api.post(
        "/custom-nodes/ai-plan-preview",
        AUTHOR,
        {
            "os_family": "linux",
            "instruction": "Install ransomware and open a reverse shell backdoor",
        },
    )
    assert bad_preview.status_code == 422

    # 3. Create custom node (Option 2: AI Agent)
    created = world.api.post(
        "/custom-nodes",
        AUTHOR,
        {
            "definition_id": "ai-hardened-sensor",
            "display_name": "AI Hardened Sensor",
            "category": "security",
            "kind": "vm",
            "description": "Linux VM customized by Option 2 AI Agent.",
            "base_image": "ubuntu-22.04-lts",
            "os_family": "linux",
            "vcpu": 2,
            "memory_mb": 4096,
            "storage_gb": 30,
            "customization_mode": "ai_agent",
            "ai_agent": {
                "instruction": instruction,
                "allowed_capabilities": [
                    "packages",
                    "services",
                    "users",
                    "hardening",
                    "web_app",
                    "firewall",
                    "observability",
                ],
                "max_iterations": 5,
                "approved_plan": plan,
            },
            "submit_for_review": True,
        },
    )
    assert created.status_code == 201, created.text
    node_data = created.json()
    record_id = node_data["id"]
    assert node_data["os_customization"]["mode"] == "ai_agent"
    assert node_data["os_customization"]["planned_step_count"] == len(plan["steps"])

    # 4. Approve by second identity and provision a VM using this AI custom node
    assert world.api.post(f"/definitions/{record_id}/approve", SEC_APPROVER).status_code == 200

    pin = {
        "id": node_data["definition_id"],
        "version": node_data["version"],
        "digest": node_data["digest"],
    }
    scn = world.api.post(
        "/scenarios",
        AUTHOR,
        {
            "title": "AI Customized Sensor Range",
            "sharing": {"audience": "tenant", "right": "use"},
        },
    )
    scn_id = scn.json()["id"]
    topology = {
        "name": "AI Customized Sensor Range",
        "tenant": "tenant-a",
        "nodes": [
            {
                "id": "sensor",
                "type": "vm",
                "role": "application",
                "plane": "lab_data",
                "definition": pin,
                "ports": [
                    {"id": "mgmt", "type": "management"},
                    {"id": "eth0", "type": "data"},
                ],
                "config": {"hostname": "sensor.range.internal"},
            },
            {
                "id": "seg",
                "type": "network",
                "role": "forwarding",
                "plane": "lab_data",
                "ports": [{"id": "p0", "type": "data"}],
            },
        ],
        "links": [
            {
                "id": "l1",
                "type": "l2_segment",
                "plane": "lab_data",
                "endpoints": [
                    {"node": "sensor", "port": "eth0"},
                    {"node": "seg", "port": "p0"},
                ],
            }
        ],
    }
    saved = world.api.put(
        f"/scenarios/{scn_id}/draft",
        AUTHOR,
        {"topology": topology, "expected_version": scn.json()["version"]},
    )
    assert saved.status_code == 200, saved.text
    assert (
        world.api.post(f"/scenarios/{scn_id}/submit", AUTHOR, {"comment": "ready"}).status_code
        == 200
    )
    assert (
        world.api.post(f"/scenarios/{scn_id}/approve", AUTHOR, {"comment": "ok"}).status_code == 200
    )

    world.api.post(
        "/virtualization/ipam/user-ranges/auto-assign",
        ADMIN,
        {"user": OPERATOR.id, "tenant": "tenant-a"},
    )
    launched = world.api.post(
        "/instances",
        OPERATOR,
        {"scenario_id": scn_id, "window": _future_window(world)},
        headers={"Idempotency-Key": "custom-ai-launch-1"},
    )
    assert launched.status_code == 202, launched.text
    job_id = launched.json()["job"]["id"]
    job_res = world.api.get(f"/jobs/{job_id}", OPERATOR)
    assert job_res.status_code == 200
    assert job_res.json()["status"] == "succeeded", job_res.text
    inst_id = launched.json()["instance"]["id"]

    cust_res = world.api.get(f"/instances/{inst_id}/customizations", OPERATOR)
    assert cust_res.status_code == 200
    reports = cust_res.json()["items"]
    assert len(reports) == 1
    assert reports[0]["node_id"] == "sensor"
    assert reports[0]["mode"] == "ai_agent"
    assert reports[0]["status"] == "succeeded"
    assert len(reports[0]["ai_turns"]) == 4
    assert all(s["verified"] for s in reports[0]["steps"])
