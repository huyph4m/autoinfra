"""T86 acceptance criteria 1, 2, and 4: Revision 3 end-to-end target tests (f), (g), and (h) on
the simulated provider and fake vCenter monitoring reader, asserting clean provider inventory,
engine state, allocations, active access grants, and verified audit hash chain after every test,
plus catalog-generated configuration reference completeness."""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.knowledge.office_fixtures import PNG_TINY, make_docx, make_pptx

from cyberrange.domain import DEFAULT_EPOCH, PlatformRole, SettingApply
from cyberrange.knowledge import OOXML_DOCX_TYPE, OOXML_PPTX_TYPE
from cyberrange.platform_settings import SETTINGS_CATALOG
from cyberrange.providers.esxi import FakeVSphereMonitorReader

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

ROOT = Path(__file__).resolve().parents[3]
CONFIG_REFERENCE = ROOT / "docs" / "operations" / "configuration.md"

TINY_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + bytes(range(256)) * 4
TINY_PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"


def _author_and_approve_scenario(
    w: TargetWorld,
    author: Person,
    approver: Person,
    *,
    title: str,
    topology: dict[str, Any] | None = None,
) -> dict[str, Any]:
    created = w.post("/scenarios", author, {"title": title})
    assert created.status_code == 201, created.text
    scn = created.json()
    sid = scn["id"]

    saved = w.put(
        f"/scenarios/{sid}/draft",
        author,
        {
            "topology": topology or starter_iac_topology(tenant=author.tenant, name="r3-lab-topo"),
            "expected_version": scn["version"],
            "comment": "revision 3 target topology",
        },
    )
    assert saved.status_code == 200, saved.text

    diag = w.get(f"/scenarios/{sid}/diagnostics", author)
    assert diag.status_code == 200 and diag.json()["ok"] is True, diag.text

    sub = w.post(f"/scenarios/{sid}/submit", author, {})
    assert sub.status_code == 200 and sub.json()["status"] == "in_review", sub.text

    app = w.post(f"/scenarios/{sid}/approve", approver, {})
    assert app.status_code == 200 and app.json()["status"] == "approved", app.text
    return app.json()


def _upload_entry_asset(
    w: TargetWorld,
    who: Person,
    entry_id: str,
    payload: bytes,
    *,
    kind: str,
    name: str,
    declared_type: str,
    chunk_size: int = 1024,
) -> Any:
    begun = w.post(
        f"/knowledge/entries/{entry_id}/uploads",
        who,
        {"kind": kind, "name": name, "declared_type": declared_type, "size": len(payload)},
    )
    if begun.status_code != 201:
        return begun
    upload_id = begun.json()["id"]
    for offset in range(0, len(payload), chunk_size):
        part = w.call(
            "PUT",
            f"/knowledge/uploads/{upload_id}",
            who,
            content=payload[offset : offset + chunk_size],
            params={"offset": offset},
            headers={"Content-Type": "application/octet-stream"},
        )
        if part.status_code != 200:
            return part
    return w.post(f"/knowledge/uploads/{upload_id}/complete", who, {})


def test_target_f_settings_live_and_restart_apply_status_and_audit(tmp_path: Path) -> None:
    """T86 c1(f) & c2: change a ``SettingApply.LIVE`` setting and a ``SettingApply.RESTART``
    setting through the API, verify immediate live effect without restart, verify
    ``GET /settings/status`` lists only the restart-class item in ``pending_restarts``, verify
    both audit entries, reset cleanly, and assert clean world."""
    assert SETTINGS_CATALOG["knowledge_max_attachment_bytes"].apply is SettingApply.LIVE
    assert SETTINGS_CATALOG["job_workers"].apply is SettingApply.RESTART

    with target_world(tmp_path) as w:
        publisher = w.invite_user(
            "fiona_publisher",
            platform_roles=(
                PlatformRole.SCENARIO_AUTHOR.value,
                PlatformRole.KNOWLEDGE_CURATOR.value,
            ),
            bootstrap_roles=("template_owner", "trainer"),
        )
        scn = _author_and_approve_scenario(w, publisher, publisher, title="Live Settings Check")
        published = w.post(
            "/knowledge/entries",
            publisher,
            {
                "scenario_id": scn["id"],
                "title": "Attachment Limit Probe Entry",
                "summary": "Verifies live upload size limit enforcement.",
                "category": "operations",
                "tags": ["settings"],
                "products": [],
                "difficulty": "beginner",
                "estimated_duration_minutes": 15,
                "estimated_resources": {"vcpu": 2, "memory_mb": 2048, "storage_gb": 20},
                "change_note": "v1",
                "script": "# Probe\n",
                "sharing": {"audience": "private", "right": "view", "users": []},
            },
        )
        assert published.status_code == 201, published.text
        entry_id = published.json()["id"]

        # 1. Change a LIVE setting (`knowledge_max_attachment_bytes` -> 2048 bytes).
        before_live = w.get("/settings/knowledge_max_attachment_bytes", w.root).json()
        default_att_limit = before_live["effective_value"]
        assert before_live["apply"] == "live" and before_live["revision"] == 0

        put_live = w.put(
            "/settings/knowledge_max_attachment_bytes",
            w.root,
            {"value": 2048, "revision": 0},
        )
        assert put_live.status_code == 200, put_live.text
        live_body = put_live.json()
        assert live_body["effective_value"] == 2048
        assert live_body["stored_value"] == 2048
        assert live_body["source"] == "settings"
        assert live_body["pending_restart"] is False
        assert live_body["pending_value"] is None
        assert live_body["revision"] == 1

        # Verify live effect immediately without restarting: 3000-byte PDF is refused before write,
        # whereas 1500-byte PDF succeeds immediately.
        oversized_pdf = TINY_PDF + (b"%pad\n" * 600)
        assert len(oversized_pdf) > 2048
        refused_up = _upload_entry_asset(
            w,
            publisher,
            entry_id,
            oversized_pdf,
            kind="attachment",
            name="too-big.pdf",
            declared_type="application/pdf",
        )
        assert refused_up.status_code == 422, refused_up.text
        assert refused_up.json()["code"] == "upload_too_large"

        small_pdf = TINY_PDF + (b"%ok\n" * 300)
        assert 1024 <= len(small_pdf) <= 2048
        accepted_up = _upload_entry_asset(
            w,
            publisher,
            entry_id,
            small_pdf,
            kind="attachment",
            name="within-live-limit.pdf",
            declared_type="application/pdf",
        )
        assert accepted_up.status_code == 201, accepted_up.text

        # 2. Change a RESTART setting (`job_workers` -> 12).
        before_restart = w.get("/settings/job_workers", w.root).json()
        assert before_restart["effective_value"] == 4
        assert before_restart["apply"] == "restart" and before_restart["revision"] == 0

        put_restart = w.put(
            "/settings/job_workers",
            w.root,
            {"value": 12, "revision": 0},
        )
        assert put_restart.status_code == 200, put_restart.text
        restart_body = put_restart.json()
        assert restart_body["effective_value"] == 4
        assert restart_body["stored_value"] == 12
        assert restart_body["pending_value"] == 12
        assert restart_body["pending_restart"] is True
        assert restart_body["revision"] == 1

        # 3. Verify GET /settings/status lists ONLY the restart-class item in pending_restarts.
        status_resp = w.get("/settings/status", w.root)
        assert status_resp.status_code == 200, status_resp.text
        status_body = status_resp.json()
        assert [item["key"] for item in status_body["pending_restarts"]] == ["job_workers"]
        assert status_body["pending_restarts"][0]["effective_value"] == 4
        assert status_body["pending_restarts"][0]["pending_value"] == 12
        assert SECRET_MARKER not in status_resp.text

        # 4. Verify audit trail records `settings.update` for both keys with actor, old, and new.
        audit_resp = w.get("/audit", w.root, params={"limit": 500})
        assert audit_resp.status_code == 200, audit_resp.text
        updates = {
            item["event"]["subject_id"]: item["event"]
            for item in audit_resp.json()["items"]
            if item["event"]["action"] == "settings.update"
        }
        assert set(updates) == {"knowledge_max_attachment_bytes", "job_workers"}
        assert updates["knowledge_max_attachment_bytes"]["actor"] == w.root.id
        assert (
            updates["knowledge_max_attachment_bytes"]["details"]["old_value"] == default_att_limit
        )
        assert updates["knowledge_max_attachment_bytes"]["details"]["new_value"] == 2048
        assert updates["job_workers"]["actor"] == w.root.id
        assert updates["job_workers"]["details"]["old_value"] == 4
        assert updates["job_workers"]["details"]["new_value"] == 12

        # 5. Reset both settings cleanly and verify `settings.reset` audit entries + clean world.
        reset_live = w.delete(
            "/settings/knowledge_max_attachment_bytes", w.root, params={"revision": 1}
        )
        assert reset_live.status_code == 200, reset_live.text
        assert reset_live.json()["effective_value"] == default_att_limit
        assert reset_live.json()["has_stored_value"] is False

        reset_restart = w.delete("/settings/job_workers", w.root, params={"revision": 1})
        assert reset_restart.status_code == 200, reset_restart.text
        assert reset_restart.json()["has_stored_value"] is False
        assert reset_restart.json()["pending_restart"] is False

        after_status = w.get("/settings/status", w.root).json()
        assert after_status["pending_restarts"] == []

        audit_after = w.get("/audit", w.root, params={"limit": 500}).json()["items"]
        resets = {
            item["event"]["subject_id"]
            for item in audit_after
            if item["event"]["action"] == "settings.reset"
        }
        assert resets == {"knowledge_max_attachment_bytes", "job_workers"}

        assert_target_clean(w)


def test_target_g_virtualization_platform_poll_launch_dashboard_and_teardown(
    tmp_path: Path,
) -> None:
    """T86 c1(g) & c2: register a monitor-only virtualization platform on the fake reader, poll
    it, launch an instance, poll again, find the instance's VMs with folder, vCPU, RAM, storage,
    running time, and owning instance in both ``/virtualization/vms`` and ``/dashboard``
    (``virtualization_capacity`` and ``provisioned_vms``), then tear down, poll again, verify
    the VMs are gone, remove the monitor platform, and assert clean world."""
    with target_world(tmp_path) as w:
        operator = w.invite_user(
            "gavin_operator",
            platform_roles=(PlatformRole.SCENARIO_AUTHOR.value,),
            bootstrap_roles=("range_operator", "template_owner", "trainer"),
        )
        tenant_admin = w.invite_user(
            "grace_tenant_admin",
            bootstrap_roles=("tenant_admin",),
        )

        # Build a fake vCenter monitor reader mirroring the site's FakeVSphereClient on a
        # dedicated monitor endpoint so polls observe live range VM creation and teardown.
        monitor_endpoint = "vc-monitor.acme.internal"
        site_mirror = FakeVSphereMonitorReader.from_fake_client(w.vcenter_client, clock=w.clock)
        monitor_reader = FakeVSphereMonitorReader(
            endpoint=monitor_endpoint,
            clock=w.clock,
            product_version="8.0.2",
            datacenters=tuple(site_mirror._datacenters),
            resource_pool_count=1,
            clusters=tuple(site_mirror._clusters),
            hosts=tuple(site_mirror._hosts),
            datastores=tuple(site_mirror._datastores),
            fake_client=w.vcenter_client,
        )
        w.services.virtualization.readers.register_fake_reader(monitor_endpoint, monitor_reader)

        # 1. Pre-flight wizard probe, connection creation, and platform registration.
        probe = w.post(
            "/virtualization/probe",
            w.root,
            {
                "kind": "vcenter",
                "endpoint": monitor_endpoint,
                "credential_ref": "secret://vcenter/lab/monitor",
                "username": "svc-monitor@vsphere.local",
                "tls_verify": True,
            },
        )
        assert probe.status_code == 200 and probe.json()["ok"] is True, probe.text
        assert SECRET_MARKER not in probe.text

        conn_resp = w.post(
            "/connections",
            w.root,
            {
                "name": "lab-monitor-vcenter-conn",
                "connection_type": "vcenter",
                "scope": "platform",
                "endpoint": monitor_endpoint,
                "settings": {"username": "svc-monitor@vsphere.local"},
                "credential_ref": "secret://vcenter/lab/monitor",
                "tls_verify": True,
            },
        )
        assert conn_resp.status_code == 201, conn_resp.text
        conn_id = conn_resp.json()["id"]

        plat_resp = w.post(
            "/virtualization/platforms",
            w.root,
            {
                "name": "Lab East Monitor vCenter",
                "kind": "vcenter",
                "connection_id": conn_id,
                "visibility": "all_tenants",
                "polling_interval_seconds": 180,
                "real_vcenter_opted_in": True,
                "confirm_endpoint": monitor_endpoint,
            },
        )
        assert plat_resp.status_code == 201, plat_resp.text
        platform_id = plat_resp.json()["id"]
        assert plat_resp.json()["simulated"] is True

        # 2. Initial poll before any instance is launched: 0 provisioned VMs.
        poll1 = w.post(f"/virtualization/platforms/{platform_id}/poll", w.root, {})
        assert poll1.status_code == 200 and poll1.json()["succeeded"] is True, poll1.text
        assert (
            w.get(
                "/virtualization/vms",
                w.root,
                params={"platform_id": platform_id},
            ).json()["total"]
            == 0
        )

        # 3. Author, approve, and launch an instance on the simulated vSphere IaC engine.
        scn = _author_and_approve_scenario(
            w, operator, operator, title="Monitored Segmentation Lab"
        )
        launched = w.post(
            "/instances",
            operator,
            {
                "scenario_id": scn["id"],
                "title": "Monitored Active Instance",
                "window": window_payload(w.clock, start_minutes=5, duration_hours=3),
            },
        )
        assert launched.status_code == 202, launched.text
        instance_id = launched.json()["instance"]["id"]
        assert w.wait_job(launched, operator)["status"] == "succeeded"

        # Advance clock inside active window and poll the monitor platform again.
        w.clock.set(DEFAULT_EPOCH + timedelta(minutes=20))
        poll2 = w.post(f"/virtualization/platforms/{platform_id}/poll", w.root, {})
        assert poll2.status_code == 200 and poll2.json()["succeeded"] is True, poll2.text

        # 4. Verify the instance's VM appears in /virtualization/vms with folder, vCPU, RAM,
        #    storage, running time, and owning instance.
        vms_resp = w.get("/virtualization/vms", w.root, params={"platform_id": platform_id})
        assert vms_resp.status_code == 200, vms_resp.text
        vms = vms_resp.json()["items"]
        assert len(vms) == 1
        vm_row = vms[0]
        assert vm_row["name"] == "app-vm"
        assert vm_row["managed"] is True
        assert vm_row["power_state"] == "powered_on"
        assert vm_row["folder_path"].startswith("/dc-east/vm/cyber-range")
        assert vm_row["vcpu"] == 2
        assert vm_row["memory_mb"] == 2048
        assert vm_row["storage_provisioned_bytes"] == 20 * 1024**3
        assert vm_row["storage_used_bytes"] > 0
        assert vm_row["powered_on_since"] is not None
        assert isinstance(vm_row["running_seconds"], int) and vm_row["running_seconds"] >= 0
        assert vm_row["instance_id"] == instance_id
        assert vm_row["instance_title"] == "Monitored Active Instance"
        assert vm_row["tenant"] == TENANT
        assert vm_row["scenario_id"] == scn["id"]

        # 5. Verify BOTH dashboard widgets (`virtualization_capacity` + `provisioned_vms`) for
        #    platform admin AND tenant scoping (invariant 16: tenant admin gets no capacity totals).
        dash_root = w.get("/dashboard", w.root)
        assert dash_root.status_code == 200, dash_root.text
        dash_body = dash_root.json()
        assert SECRET_MARKER not in dash_root.text

        cap_platforms = {
            p["platform_id"]: p for p in dash_body["virtualization_capacity"]["platforms"]
        }
        assert platform_id in cap_platforms
        mon_cap = cap_platforms[platform_id]
        assert mon_cap["status"] == "ok"
        assert mon_cap["hosts_connected"] >= 1 and mon_cap["hosts_total"] >= 1
        assert mon_cap["vms_running"] == 1 and mon_cap["vms_total"] == 1
        assert mon_cap["cpu_capacity_mhz"] > 0 and mon_cap["memory_capacity_mb"] > 0
        assert mon_cap["storage_capacity_bytes"] > 0

        dash_vms = [
            v for v in dash_body["provisioned_vms"]["items"] if v["platform_id"] == platform_id
        ]
        assert len(dash_vms) == 1
        dvm = dash_vms[0]
        assert dvm["name"] == "app-vm"
        assert dvm["instance_id"] == instance_id
        assert dvm["instance_title"] == "Monitored Active Instance"
        assert dvm["tenant"] == TENANT
        assert dvm["folder_path"] == vm_row["folder_path"]
        assert dvm["vcpu"] == 2
        assert dvm["memory_mb"] == 2048
        assert dvm["storage_provisioned_bytes"] == 20 * 1024**3
        assert dvm["storage_used_bytes"] > 0
        assert dvm["powered_on_since"] is not None
        assert isinstance(dvm["running_seconds"], int) and dvm["running_seconds"] >= 0

        dash_tenant = w.get("/dashboard", tenant_admin).json()
        assert dash_tenant["virtualization_capacity"] is None
        assert any(
            v["instance_id"] == instance_id and v["platform_id"] == platform_id
            for v in dash_tenant["provisioned_vms"]["items"]
        )

        # 6. Tear down the instance, poll again, and verify the VMs are gone from both endpoints.
        td_job = w.wait_job(w.post(f"/instances/{instance_id}/teardown", operator, {}), operator)
        assert td_job["status"] == "succeeded", td_job

        w.clock.set(DEFAULT_EPOCH + timedelta(minutes=25))
        poll3 = w.post(f"/virtualization/platforms/{platform_id}/poll", w.root, {})
        assert poll3.status_code == 200 and poll3.json()["succeeded"] is True, poll3.text

        assert (
            w.get(
                "/virtualization/vms",
                w.root,
                params={"platform_id": platform_id},
            ).json()["items"]
            == []
        )
        dash_after = w.get("/dashboard", w.root).json()
        assert [
            v for v in dash_after["provisioned_vms"]["items"] if v["platform_id"] == platform_id
        ] == []
        cap_after = next(
            p
            for p in dash_after["virtualization_capacity"]["platforms"]
            if p["platform_id"] == platform_id
        )
        assert cap_after["vms_running"] == 0 and cap_after["vms_total"] == 0

        # Delete the monitor-only platform record and assert clean world.
        del_plat = w.delete(f"/virtualization/platforms/{platform_id}", w.root)
        assert del_plat.status_code in (200, 204), del_plat.text

        assert_target_clean(w)


def test_target_h_knowledge_center_four_kinds_share_read_and_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T86 c1(h) & c2: create and publish one entry of each of the four Knowledge Center kinds
    (``scenario``, ``blog``, ``presentation`` with an in-memory generated ``.pptx``, and
    ``video_demo``), share each with a colleague, read and download each as that colleague,
    verify users outside the audience get zero results and 404 on every read path, and assert
    clean world."""
    with target_world(tmp_path) as w:
        author = w.invite_user(
            "hannah_author",
            platform_roles=(
                PlatformRole.SCENARIO_AUTHOR.value,
                PlatformRole.KNOWLEDGE_CURATOR.value,
            ),
            bootstrap_roles=("template_owner", "trainer"),
        )
        reader = w.invite_user(
            "henry_reader",
            platform_roles=(PlatformRole.VIEWER.value,),
        )
        unshared_peer = w.invite_user(
            "holly_unshared",
            platform_roles=(PlatformRole.VIEWER.value,),
        )
        outsider = w.invite_user(
            "oscar_outsider",
            tenants=(OTHER_TENANT,),
            platform_roles=(
                PlatformRole.SCENARIO_AUTHOR.value,
                PlatformRole.KNOWLEDGE_CURATOR.value,
                PlatformRole.VIEWER.value,
            ),
        )

        # Enforce invariant 14: zero subprocesses and zero outbound network calls while handling
        # Office containers and external video links.
        real_create_conn = socket.create_connection

        def forbid_proc(*args: object, **kwargs: object) -> None:
            raise AssertionError(f"unexpected subprocess execution: {args}")

        def forbid_net(*args: object, **kwargs: object) -> None:
            raise AssertionError(f"unexpected outbound network connection: {args}")

        monkeypatch.setattr(subprocess, "Popen", forbid_proc)
        monkeypatch.setattr(subprocess, "run", forbid_proc)
        monkeypatch.setattr(os, "system", forbid_proc)
        monkeypatch.setattr(socket, "create_connection", forbid_net)
        monkeypatch.setattr(urllib.request, "urlopen", forbid_net)

        try:
            base_meta = {
                "category": "detection",
                "tags": ["revision3", "curated"],
                "products": ["ngfw-x"],
                "difficulty": "intermediate",
                "change_note": "Initial v1 publication",
            }
            private_sharing = {"audience": "private", "right": "view", "users": []}
            reader_sharing = {"audience": "users", "right": "view", "users": [reader.id]}

            # --- 1. Kind `scenario` ---
            scn = _author_and_approve_scenario(w, author, author, title="R3 Segmented Sensor Lab")
            scn_entry_resp = w.post(
                "/knowledge/entries",
                author,
                {
                    **base_meta,
                    "scenario_id": scn["id"],
                    "title": "R3 Scenario Entry",
                    "summary": "Immutable approved scenario snapshot.",
                    "estimated_duration_minutes": 45,
                    "estimated_resources": {"vcpu": 4, "memory_mb": 4096, "storage_gb": 40},
                    "script": "# Scenario Runbook\n\nInspect eastwestspan alerts.\n",
                    "sharing": private_sharing,
                },
            )
            assert scn_entry_resp.status_code == 201, scn_entry_resp.text
            scn_eid = scn_entry_resp.json()["id"]
            scn_att = _upload_entry_asset(
                w,
                author,
                scn_eid,
                TINY_PDF,
                kind="attachment",
                name="topology-notes.pdf",
                declared_type="application/pdf",
            )
            assert scn_att.status_code == 201, scn_att.text
            scn_att_id = scn_att.json()["id"]

            # --- 2. Kind `blog` (text + video + uploaded .docx document + cover image) ---
            blog_draft = w.post(
                "/knowledge/entries",
                author,
                {
                    **base_meta,
                    "kind": "blog",
                    "title": "R3 Blog Entry",
                    "summary": "Deep-dive article on threshold tuning.",
                    "sharing": private_sharing,
                },
            )
            assert blog_draft.status_code == 201, blog_draft.text
            blog_eid = blog_draft.json()["id"]

            docx_bytes = make_docx(
                ["Threshold Tuning Playbook", "Calibrate baseline packet rates before alert mode."],
                external_hyperlink="https://docs.example.org/tuning",
            )
            blog_cover = _upload_entry_asset(
                w,
                author,
                blog_eid,
                PNG_TINY,
                kind="image",
                name="cover.png",
                declared_type="image/png",
            )
            assert blog_cover.status_code == 201, blog_cover.text
            blog_doc = _upload_entry_asset(
                w,
                author,
                blog_eid,
                docx_bytes,
                kind="document",
                name="tuning-playbook.docx",
                declared_type=OOXML_DOCX_TYPE,
            )
            assert blog_doc.status_code == 201, blog_doc.text
            blog_doc_id = blog_doc.json()["id"]

            blog_saved = w.put(
                f"/knowledge/entries/{blog_eid}/draft",
                author,
                {
                    **base_meta,
                    "title": "R3 Blog Entry",
                    "summary": "Deep-dive article on threshold tuning.",
                    "blog": {
                        "cover_asset_id": blog_cover.json()["id"],
                        "blocks": [
                            {
                                "id": "b1",
                                "kind": "text",
                                "markdown": (
                                    "## Baseline Capture\n\nMeasure microburstbeacons safely."
                                ),
                            },
                            {
                                "id": "b2",
                                "kind": "video",
                                "video": {
                                    "kind": "link",
                                    "url": "https://videos.internal.example/blog-walkthrough",
                                },
                                "caption": "Walkthrough stream",
                            },
                            {
                                "id": "b3",
                                "kind": "document",
                                "asset_id": blog_doc_id,
                                "title": "Tuning Playbook DOCX",
                            },
                        ],
                    },
                },
            )
            assert blog_saved.status_code == 200, blog_saved.text
            blog_pub = w.post(
                f"/knowledge/entries/{blog_eid}/publish",
                author,
                {"change_note": "Publish blog v1"},
            )
            assert blog_pub.status_code == 200 and blog_pub.json()["version"] == 1, blog_pub.text

            # --- 3. Kind `presentation` (in-memory generated .pptx + outline + optional PDF) ---
            pres_draft = w.post(
                "/knowledge/entries",
                author,
                {
                    **base_meta,
                    "kind": "presentation",
                    "title": "R3 Presentation Entry",
                    "summary": "Architecture deck with slide outline.",
                    "sharing": private_sharing,
                },
            )
            assert pres_draft.status_code == 201, pres_draft.text
            pres_eid = pres_draft.json()["id"]

            pptx_bytes = make_pptx(
                [
                    ("Zero Trust Microsegmentation", "Enforce east-west distributed port groups."),
                    ("Telemetry Verification", "Correlate zeekflowmarkers across sensors."),
                ],
                thumbnail=("docProps/thumbnail.png", PNG_TINY),
            )
            pres_deck = _upload_entry_asset(
                w,
                author,
                pres_eid,
                pptx_bytes,
                kind="document",
                name="architecture-deck.pptx",
                declared_type=OOXML_PPTX_TYPE,
            )
            assert pres_deck.status_code == 201, pres_deck.text
            pres_deck_id = pres_deck.json()["id"]
            assert pres_deck.json()["outline"]["slide_count"] == 2

            pres_pdf = _upload_entry_asset(
                w,
                author,
                pres_eid,
                TINY_PDF,
                kind="document",
                name="architecture-deck.pdf",
                declared_type="application/pdf",
            )
            assert pres_pdf.status_code == 201, pres_pdf.text

            pres_saved = w.put(
                f"/knowledge/entries/{pres_eid}/draft",
                author,
                {
                    **base_meta,
                    "title": "R3 Presentation Entry",
                    "summary": "Architecture deck with slide outline.",
                    "presentation": {
                        "deck_asset_id": pres_deck_id,
                        "pdf_asset_id": pres_pdf.json()["id"],
                    },
                },
            )
            assert pres_saved.status_code == 200, pres_saved.text
            pres_pub = w.post(
                f"/knowledge/entries/{pres_eid}/publish",
                author,
                {"change_note": "Publish presentation v1"},
            )
            assert pres_pub.status_code == 200 and pres_pub.json()["slide_count"] == 2

            # --- 4. Kind `video_demo` (uploaded MP4 + poster + chapters + transcript) ---
            vid_draft = w.post(
                "/knowledge/entries",
                author,
                {
                    **base_meta,
                    "kind": "video_demo",
                    "title": "R3 Video Demo Entry",
                    "summary": "Chaptered EDR containment demonstration.",
                    "sharing": private_sharing,
                },
            )
            assert vid_draft.status_code == 201, vid_draft.text
            vid_eid = vid_draft.json()["id"]

            vid_asset = _upload_entry_asset(
                w,
                author,
                vid_eid,
                TINY_MP4,
                kind="video",
                name="edr-containment.mp4",
                declared_type="video/mp4",
            )
            assert vid_asset.status_code == 201, vid_asset.text
            vid_asset_id = vid_asset.json()["id"]
            poster_asset = _upload_entry_asset(
                w,
                author,
                vid_eid,
                PNG_TINY,
                kind="image",
                name="poster.png",
                declared_type="image/png",
            )
            assert poster_asset.status_code == 201, poster_asset.text

            vid_saved = w.put(
                f"/knowledge/entries/{vid_eid}/draft",
                author,
                {
                    **base_meta,
                    "title": "R3 Video Demo Entry",
                    "summary": "Chaptered EDR containment demonstration.",
                    "video_demo": {
                        "video": {"kind": "asset", "asset_id": vid_asset_id},
                        "poster_asset_id": poster_asset.json()["id"],
                        "description": "# Containment\n\nObserve quarantinehandshakes live.",
                        "chapters": [
                            {"title": "Initial alert triage", "timestamp_seconds": 0},
                            {"title": "Endpoint quarantine", "timestamp_seconds": 45},
                        ],
                    },
                },
            )
            assert vid_saved.status_code == 200, vid_saved.text
            vid_pub = w.post(
                f"/knowledge/entries/{vid_eid}/publish",
                author,
                {"change_note": "Publish video demo v1"},
            )
            assert vid_pub.status_code == 200 and vid_pub.json()["version"] == 1

            entries_and_assets = (
                ("scenario", scn_eid, scn_att_id, TINY_PDF, "eastwestspan"),
                ("blog", blog_eid, blog_doc_id, docx_bytes, "microburstbeacons"),
                ("presentation", pres_eid, pres_deck_id, pptx_bytes, "zeekflowmarkers"),
                ("video_demo", vid_eid, vid_asset_id, TINY_MP4, "quarantinehandshakes"),
            )

            # Share all four entries explicitly with `reader` (`audience="users"`).
            for kind_name, eid, _, _, _ in entries_and_assets:
                shared = w.put(
                    f"/knowledge/entries/{eid}/sharing",
                    author,
                    {
                        **reader_sharing,
                        "right": "use" if kind_name == "scenario" else "view",
                    },
                )
                assert shared.status_code == 200, shared.text

            # 5. `reader` (inside audience) lists all 4 kinds, searches each by body/outline text,
            #    reads each detail payload, and downloads each asset with checksum & nosniff.
            listed_reader = w.get("/knowledge/entries", reader)
            assert listed_reader.status_code == 200, listed_reader.text
            listed_body = listed_reader.json()
            assert listed_body["total"] == 4
            assert listed_body["counts_by_kind"] == {
                "scenario": 1,
                "blog": 1,
                "presentation": 1,
                "video_demo": 1,
            }

            for kind_name, eid, asset_id, expected_bytes, search_term in entries_and_assets:
                searched = w.get("/knowledge/entries", reader, params={"q": search_term}).json()
                assert [i["id"] for i in searched["items"]] == [eid], (kind_name, searched)

                detail = w.get(f"/knowledge/entries/{eid}", reader)
                assert detail.status_code == 200, detail.text
                assert detail.json()["kind"] == kind_name

                dl = w.get(f"/knowledge/entries/{eid}/assets/{asset_id}", reader)
                assert dl.status_code == 200, (kind_name, dl.status_code)
                assert dl.content == expected_bytes
                assert dl.headers["x-content-type-options"] == "nosniff"
                assert (
                    hashlib.sha256(dl.content).hexdigest()
                    == hashlib.sha256(expected_bytes).hexdigest()
                )

            # 6. Both `unshared_peer` (same tenant, outside named-user audience) and `outsider`
            #    (other tenant) see zero entries in list/counts/search and get identical 404s on
            #    detail, versions, and asset downloads (invariant 16: zero existence leak).
            for excluded in (unshared_peer, outsider):
                empty_list = w.get("/knowledge/entries", excluded).json()
                assert empty_list["total"] == 0
                assert empty_list["items"] == []
                assert all(v == 0 for v in empty_list["counts_by_kind"].values())

                missing_baseline = w.get("/knowledge/entries/lib_999999", excluded)
                assert missing_baseline.status_code == 404

                for _, eid, asset_id, _, search_term in entries_and_assets:
                    assert (
                        w.get("/knowledge/entries", excluded, params={"q": search_term}).json()[
                            "items"
                        ]
                        == []
                    )
                    not_found = w.get(f"/knowledge/entries/{eid}", excluded)
                    assert not_found.status_code == 404
                    assert not_found.json()["details"] == missing_baseline.json()["details"] == {}
                    assert w.get(f"/knowledge/entries/{eid}/versions", excluded).status_code == 404
                    assert (
                        w.get(f"/knowledge/entries/{eid}/assets/{asset_id}", excluded).status_code
                        == 404
                    )
        finally:
            monkeypatch.setattr(socket, "create_connection", real_create_conn)

        assert_target_clean(w)


def test_configuration_reference_describes_settings_area_d19_precedence_and_deployment_items() -> (
    None
):
    """T86 c4: ``docs/operations/configuration.md`` is generated from T70's ``SETTINGS_CATALOG``
    and documents the Settings area, D19 precedence, every catalog key, and deployment-only
    items."""
    text = CONFIG_REFERENCE.read_text(encoding="utf-8")
    assert "GENERATED by deploy/render_configuration.py from SETTINGS_CATALOG" in text
    assert "Settings" in text
    assert "## How a value is chosen (decision D19)" in text
    assert "## Deployment-only items" in text

    deployment_section = text.split("## Deployment-only items", 1)[1]
    for entry in SETTINGS_CATALOG.values():
        assert f"`{entry.key}`" in text, f"catalog key {entry.key} missing from configuration.md"
        if entry.apply is SettingApply.DEPLOYMENT or not entry.editable:
            assert f"`{entry.key}`" in deployment_section, (
                f"non-editable/deployment key {entry.key} missing from Deployment-only items"
            )
