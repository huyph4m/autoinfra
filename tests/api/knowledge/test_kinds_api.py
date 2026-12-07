"""T81 acceptance 1-9 through the HTTP API: asset kinds (scenario, blog, video_demo,
presentation), blocks, chapters, draft/publish/unpublish/republish lifecycle, visibility,
use/launch refusals on non-scenarios, related entries, search & per-kind counts, no-fetch
external links, quota & draft deletion, audit trail, and planted secret marker check."""

from __future__ import annotations

import logging
import socket
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.connections.secrets import secret_variable, tenant_segment
from cyberrange.domain import DEFAULT_EPOCH, SecretRef

from .conftest import (
    ADMIN,
    AUDITOR,
    AUTHOR,
    METADATA,
    MP4,
    OTHER_ADMIN,
    OTHER_TRAINER,
    PDF,
    PEER,
    PNG,
    TENANT,
    TRAINER,
    Env,
    expect_ok,
    publish,
    settings,
    upload_file,
)


def _window(days: int = 1) -> dict[str, str]:
    start = DEFAULT_EPOCH + timedelta(days=days)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}


def _create_draft(api: Any, kind: str, who: Any = AUTHOR, **extra: Any) -> dict[str, Any]:
    body = {**METADATA, "kind": kind, **extra}
    resp = api.post("/knowledge/entries", who, body)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ------------------------------------------- c1, c2: blog blocks, safe HTML, round-trip


def test_blog_lifecycle_blocks_safe_html_and_asset_checks_over_api(env: Env) -> None:
    api = env.api
    # Default create without kind is still a scenario entry
    scn_entry = publish(api)
    assert scn_entry["kind"] == "scenario" and scn_entry["status"] == "published"

    draft = _create_draft(
        api,
        "blog",
        title="Segmented WAF Tuning",
        sharing={"audience": "tenant", "right": "view", "users": []},
    )
    eid = draft["id"]
    assert draft["kind"] == "blog" and draft["status"] == "draft" and draft["version"] == 0
    assert draft["published_at"] is None and draft["revision_digest"] is None

    cover = expect_ok(
        upload_file(api, AUTHOR, eid, PNG, kind="image", name="cover.png", declared="image/png"),
        201,
    )
    vid = expect_ok(
        upload_file(api, AUTHOR, eid, MP4, kind="video", name="demo.mp4", declared="video/mp4"),
        201,
    )
    doc = expect_ok(
        upload_file(
            api, AUTHOR, eid, PDF, kind="document", name="guide.pdf", declared="application/pdf"
        ),
        201,
    )
    img = expect_ok(
        upload_file(
            api, AUTHOR, eid, PNG + b"\x05", kind="image", name="fig.png", declared="image/png"
        ),
        201,
    )

    # Foreign asset (from scn_entry) is rejected on blog block
    scn_pdf = expect_ok(upload_file(api, AUTHOR, scn_entry["id"], PDF, name="other.pdf"), 201)
    bad_ref = api.put(
        f"/knowledge/entries/{eid}/draft",
        AUTHOR,
        {
            **METADATA,
            "blog": {"blocks": [{"kind": "document", "asset_id": scn_pdf["id"]}]},
        },
    )
    assert bad_ref.status_code == 422 and bad_ref.json()["code"] == "asset_not_in_entry"

    # Over-limit block count & text size rejected with stable codes
    too_many = api.put(
        f"/knowledge/entries/{eid}/draft",
        AUTHOR,
        {
            **METADATA,
            "blog": {"blocks": [{"kind": "text", "markdown": "hi"} for _ in range(101)]},
        },
    )
    assert too_many.status_code == 422 and too_many.json()["code"] == "too_many_blocks"

    too_big_block = api.put(
        f"/knowledge/entries/{eid}/draft",
        AUTHOR,
        {
            **METADATA,
            "blog": {"blocks": [{"kind": "text", "markdown": "x" * 70_000}]},
        },
    )
    assert too_big_block.status_code == 422
    assert too_big_block.json()["code"] == "block_text_too_large"

    # Save blocks with hostile Markdown + uploaded video + external video + document + image
    hostile_md = (
        "# Tuning\n\n<script>alert(1)</script>\n\n"
        "[bad](javascript:evil) and [bad2](javascript:alert(2)) "
        "and [safe](https://example.org/waf)\n"
    )
    saved = expect_ok(
        api.put(
            f"/knowledge/entries/{eid}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "Segmented WAF Tuning",
                "blog": {
                    "cover_asset_id": cover["id"],
                    "blocks": [
                        {"id": "b1", "kind": "text", "markdown": hostile_md},
                        {
                            "id": "b2",
                            "kind": "video",
                            "video": {"kind": "asset", "asset_id": vid["id"]},
                            "caption": "Recorded lab",
                        },
                        {
                            "id": "b3",
                            "kind": "video",
                            "video": {"kind": "link", "url": "https://videos.example.org/ext"},
                        },
                        {"id": "b4", "kind": "document", "asset_id": doc["id"], "title": "PDF"},
                        {"id": "b5", "kind": "image", "asset_id": img["id"], "alt": "Arch"},
                    ],
                },
            },
        )
    )
    html = saved["blog"]["blocks"][0]["html"].lower()
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert 'href="javascript' not in html and '<a href="javascript' not in html
    assert "javascript:evil" not in html
    assert 'href="https://example.org/waf"' in html

    # Reorder and remove b3, add b6 -> round-trip
    reordered = expect_ok(
        api.put(
            f"/knowledge/entries/{eid}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "Segmented WAF Tuning",
                "blog": {
                    "cover_asset_id": cover["id"],
                    "blocks": [
                        {"id": "b5", "kind": "image", "asset_id": img["id"], "alt": "Arch"},
                        {"id": "b1", "kind": "text", "markdown": hostile_md},
                        {"id": "b4", "kind": "document", "asset_id": doc["id"], "title": "PDF"},
                        {
                            "id": "b2",
                            "kind": "video",
                            "video": {"kind": "asset", "asset_id": vid["id"]},
                        },
                        {"id": "b6", "kind": "text", "markdown": "Closing paragraph."},
                    ],
                },
            },
        )
    )
    assert [b["id"] for b in reordered["blog"]["blocks"]] == ["b5", "b1", "b4", "b2", "b6"]

    # Draft is invisible to PEER (same tenant) and OTHER_ADMIN (zero hint: identical 404)
    peer_404 = api.get(f"/knowledge/entries/{eid}", PEER)
    missing_404 = api.get("/knowledge/entries/lib_999999", PEER)
    assert peer_404.status_code == missing_404.status_code == 404
    assert peer_404.json()["details"] == missing_404.json()["details"] == {}
    assert api.get(f"/knowledge/entries/{eid}/assets/{doc['id']}", PEER).status_code == 404
    # Tenant curator (ADMIN) CAN view the draft
    assert api.get(f"/knowledge/entries/{eid}", ADMIN).status_code == 200

    # Publish v1 (idempotent!)
    pub1 = expect_ok(
        api.post(
            f"/knowledge/entries/{eid}/publish",
            AUTHOR,
            {"change_note": "v1"},
            headers={"Idempotency-Key": "pub-blog-1"},
        )
    )
    pub1_again = expect_ok(
        api.post(
            f"/knowledge/entries/{eid}/publish",
            AUTHOR,
            {"change_note": "v1"},
            headers={"Idempotency-Key": "pub-blog-1"},
        )
    )
    assert pub1["version"] == pub1_again["version"] == 1
    assert pub1["status"] == "published" and pub1["has_video"] is True

    # PEER can now read v1 and download the block's document asset
    peer_got = expect_ok(api.get(f"/knowledge/entries/{eid}", PEER))
    assert [b["id"] for b in peer_got["blog"]["blocks"]] == ["b5", "b1", "b4", "b2", "b6"]
    dl = api.get(f"/knowledge/entries/{eid}/assets/{doc['id']}", PEER)
    assert dl.status_code == 200 and dl.content == PDF
    assert dl.headers["x-content-type-options"] == "nosniff"

    # Edit published blog -> v1 stays immutable for PEER; publishing again makes v2
    staged = expect_ok(
        api.put(
            f"/knowledge/entries/{eid}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "Segmented WAF Tuning v2",
                "blog": {"blocks": [{"id": "b1", "kind": "text", "markdown": "Updated v2 body."}]},
            },
        )
    )
    assert staged["has_unpublished_draft"] is True
    assert staged["title"] == "Segmented WAF Tuning"  # live v1 unchanged!
    assert staged["draft"]["title"] == "Segmented WAF Tuning v2"
    peer_during_edit = expect_ok(api.get(f"/knowledge/entries/{eid}", PEER))
    assert peer_during_edit["title"] == "Segmented WAF Tuning"
    assert peer_during_edit["draft"] is None and peer_during_edit["has_unpublished_draft"] is False

    pub2 = expect_ok(api.post(f"/knowledge/entries/{eid}/publish", AUTHOR, {"change_note": "v2"}))
    assert pub2["version"] == 2 and pub2["title"] == "Segmented WAF Tuning v2"
    versions = expect_ok(api.get(f"/knowledge/entries/{eid}/versions", PEER))["items"]
    assert [v["number"] for v in versions] == [1, 2]
    assert versions[0]["title"] == "Segmented WAF Tuning"
    assert len(versions[0]["blog"]["blocks"]) == 5
    assert len(versions[1]["blog"]["blocks"]) == 1

    # Unpublish and republish work for blog too
    expect_ok(api.post(f"/knowledge/entries/{eid}/unpublish", AUTHOR, {}))
    assert api.get(f"/knowledge/entries/{eid}", PEER).status_code == 404
    expect_ok(api.post(f"/knowledge/entries/{eid}/republish", AUTHOR, {}))
    assert api.get(f"/knowledge/entries/{eid}", PEER).status_code == 200


# ------------------------------------ c3, c5: video_demo, presentation & use refusals


def test_video_demo_chapters_and_non_scenario_use_launch_refusals(env: Env) -> None:
    api = env.api
    draft = _create_draft(
        api,
        "video_demo",
        title="EDR Containment Demo",
        sharing={"audience": "tenant", "right": "view", "users": []},
    )
    eid = draft["id"]

    # Publishing before setting video fails with video_required
    no_vid = api.post(f"/knowledge/entries/{eid}/publish", AUTHOR, {})
    assert no_vid.status_code == 422 and no_vid.json()["code"] == "video_required"

    # Non-strictly-increasing chapters fail with chapters_not_increasing
    bad_chap = api.put(
        f"/knowledge/entries/{eid}/draft",
        AUTHOR,
        {
            **METADATA,
            "video_demo": {
                "video": {"kind": "link", "url": "https://videos.example.org/edr"},
                "chapters": [
                    {"title": "Part 1", "timestamp_seconds": 30},
                    {"title": "Part 2", "timestamp_seconds": 30},
                ],
            },
        },
    )
    assert bad_chap.status_code == 422
    assert bad_chap.json()["code"] == "chapters_not_increasing"

    poster = expect_ok(
        upload_file(api, AUTHOR, eid, PNG, kind="image", name="poster.png", declared="image/png"),
        201,
    )
    expect_ok(
        api.put(
            f"/knowledge/entries/{eid}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "EDR Containment Demo",
                "video_demo": {
                    "video": {"kind": "link", "url": "https://videos.example.org/edr"},
                    "poster_asset_id": poster["id"],
                    "description": "# EDR\n\n<script>bad()</script> [ref](https://example.org/edr)",
                    "chapters": [
                        {"title": "Alert triage", "timestamp_seconds": 0},
                        {"title": "Host isolation", "timestamp_seconds": 75},
                    ],
                },
            },
        )
    )
    published = expect_ok(api.post(f"/knowledge/entries/{eid}/publish", AUTHOR, {}))
    assert published["kind"] == "video_demo" and published["version"] == 1
    assert published["video_demo"]["poster_asset_id"] == poster["id"]
    assert "<script>" not in published["video_demo"]["description_html"].lower()
    assert [c["timestamp_seconds"] for c in published["video_demo"]["chapters"]] == [0, 75]

    # Non-scenario entries refuse right="use", /use, /launch, and POST /scenarios library copy
    bad_share = api.put(
        f"/knowledge/entries/{eid}/sharing",
        AUTHOR,
        {"audience": "tenant", "right": "use", "users": []},
    )
    assert bad_share.status_code == 422
    assert bad_share.json()["code"] == "use_not_supported_for_kind"

    plat_edit = api.put(
        f"/knowledge/entries/{eid}/sharing",
        ADMIN,
        {"audience": "platform", "right": "edit", "users": []},
    )
    assert plat_edit.status_code == 422
    assert plat_edit.json()["code"] == "platform_edit_forbidden"

    for caller in (AUTHOR, PEER):
        use_res = api.post(f"/knowledge/entries/{eid}/use", caller, {})
        assert use_res.status_code == 409
        assert use_res.json()["code"] == "use_not_supported_for_kind"
        launch_res = api.post(f"/knowledge/entries/{eid}/launch", caller, {"window": _window()})
        assert launch_res.status_code == 409
        assert launch_res.json()["code"] == "use_not_supported_for_kind"

    # Cross-tenant caller still gets 404 (no hint!) on /use and /launch
    assert api.post(f"/knowledge/entries/{eid}/use", OTHER_TRAINER, {}).status_code == 404
    assert (
        api.post(
            f"/knowledge/entries/{eid}/launch", OTHER_TRAINER, {"window": _window()}
        ).status_code
        == 404
    )

    # Presentation kind is declared and obeys the same rules
    pres = _create_draft(api, "presentation", title="Architecture Deck")
    assert pres["kind"] == "presentation" and pres["status"] == "draft"
    pres_pub = api.post(f"/knowledge/entries/{pres['id']}/publish", AUTHOR, {})
    assert pres_pub.status_code == 422
    assert pres_pub.json()["code"] == "presentation_deck_required"


# ------------------------------------ c6, c7: search, counts, list contract & related


def test_search_counts_related_entries_and_list_contract_across_kinds(env: Env) -> None:
    from ..core.test_list_conventions import check_contract

    api = env.api
    scn = publish(
        api,
        title="Charlie Scenario",
        category="network",
        products=["p-fw"],
        script="ospf adjacency lab",
    )
    b_draft = _create_draft(
        api,
        "blog",
        title="Alpha Blog",
        category="detection",
        products=["p-ips"],
        summary="deep packet inspection",
        sharing={"audience": "tenant", "right": "view", "users": []},
        blog={"blocks": [{"kind": "text", "markdown": "suricata rule profiling"}]},
    )
    blog = expect_ok(api.post(f"/knowledge/entries/{b_draft['id']}/publish", AUTHOR, {}))

    v_draft = _create_draft(
        api,
        "video_demo",
        title="Bravo Video",
        category="detection",
        products=["p-edr"],
        sharing={"audience": "users", "right": "view", "users": [PEER.id]},
        video_demo={
            "video": {"kind": "link", "url": "https://videos.example.org/bravo"},
            "description": "kernel sensor telemetry",
            "chapters": [{"title": "Syscall trace", "timestamp_seconds": 0}],
        },
    )
    vid = expect_ok(api.post(f"/knowledge/entries/{v_draft['id']}/publish", AUTHOR, {}))

    priv_draft = _create_draft(
        api,
        "blog",
        title="Delta Private Blog",
        category="detection",
        sharing={"audience": "private", "right": "view", "users": []},
        blog={"blocks": [{"kind": "text", "markdown": "suricata private"}]},
    )
    priv = expect_ok(api.post(f"/knowledge/entries/{priv_draft['id']}/publish", AUTHOR, {}))
    unpub_pres = _create_draft(api, "presentation", title="Unpublished Deck")

    # Link related entries on blog: scn (tenant), vid (PEER), priv (AUTHOR), unpub_pres (draft)
    expect_ok(
        api.put(
            f"/knowledge/entries/{blog['id']}/related",
            AUTHOR,
            {"related_entry_ids": [scn["id"], vid["id"], priv["id"], unpub_pres["id"]]},
        )
    )
    assert [
        r["id"]
        for r in expect_ok(api.get(f"/knowledge/entries/{blog['id']}", AUTHOR))["related_entries"]
    ] == [scn["id"], vid["id"], priv["id"], unpub_pres["id"]]
    assert [
        r["id"]
        for r in expect_ok(api.get(f"/knowledge/entries/{blog['id']}", PEER))["related_entries"]
    ] == [scn["id"], vid["id"]]
    assert [
        r["id"]
        for r in expect_ok(api.get(f"/knowledge/entries/{blog['id']}", TRAINER))["related_entries"]
    ] == [scn["id"]]

    # Search & filters in deterministic order
    peer_all = expect_ok(api.get("/knowledge/entries", PEER))
    assert [i["id"] for i in peer_all["items"]] == [blog["id"], vid["id"], scn["id"]]
    assert peer_all["counts_by_kind"] == {
        "scenario": 1,
        "blog": 1,
        "presentation": 0,
        "video_demo": 1,
    }
    assert expect_ok(api.get("/knowledge/entries?kind=blog", PEER))["items"][0]["id"] == blog["id"]
    assert [
        i["id"] for i in expect_ok(api.get("/knowledge/entries?q=suricata", PEER))["items"]
    ] == [blog["id"]]
    assert [i["id"] for i in expect_ok(api.get("/knowledge/entries?q=syscall", PEER))["items"]] == [
        vid["id"]
    ]
    assert [
        i["id"]
        for i in expect_ok(api.get("/knowledge/entries?category=detection&product=p-edr", PEER))[
            "items"
        ]
    ] == [vid["id"]]

    # Dedicated counts endpoint reflects ONLY caller's visible entries
    assert expect_ok(api.get("/knowledge/entries/counts", TRAINER)) == {
        "total": 2,
        "by_kind": {"scenario": 1, "blog": 1, "presentation": 0, "video_demo": 0},
    }
    assert expect_ok(api.get("/knowledge/entries/counts", OTHER_ADMIN)) == {
        "total": 0,
        "by_kind": {"scenario": 0, "blog": 0, "presentation": 0, "video_demo": 0},
    }
    assert api.get("/knowledge/entries/counts", AUDITOR).status_code == 403

    # List contract still passes with mixed kinds & draft entries present
    contract = check_contract(api, AUTHOR, "/knowledge/entries")
    assert contract["total"] == 4


# ------------------------ c8, c9: draft deletion quota & planted secret marker test


def test_draft_deletion_frees_quota_and_no_external_fetch_or_secret_leak(
    make_env: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    marker = "CR-PLANTED-SECRET-MARKER-81a9f0c3e2"
    ref_str = f"secret://tenants/{tenant_segment(TENANT)}/vcenter"
    var_name = secret_variable(SecretRef.parse({"ref": ref_str}))
    small_env = make_env(
        settings=settings(
            storage="sqlite",
            data_dir=tmp_path / "state",
            knowledge_dir=tmp_path / "kc",
            knowledge_max_video_bytes=4096,
            knowledge_max_attachment_bytes=2048,
            knowledge_tenant_quota_bytes=len(MP4) + len(PNG) + 20,
        ),
        environ={var_name: marker},
    )
    api = small_env.api

    def forbid_fetch(*args: object, **kwargs: object) -> None:
        raise AssertionError("server must never fetch external links")

    monkeypatch.setattr(socket, "getaddrinfo", forbid_fetch)
    monkeypatch.setattr(socket.socket, "connect", forbid_fetch)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_fetch)

    caplog.set_level(logging.DEBUG)
    responses: list[str] = []

    def track(resp: Any) -> Any:
        responses.append(resp.text)
        return resp

    # Create connection holding secret:// reference to the planted marker
    conn = track(
        api.post(
            "/connections",
            ADMIN,
            {
                "name": "lab-vc",
                "connection_type": "vcenter",
                "endpoint": "vcenter.lab.internal:443",
                "settings": {"username": "svc-cyberrange"},
                "credential_ref": ref_str,
            },
        )
    )
    assert conn.status_code == 201, conn.text

    # Attempt smuggling the planted marker into URLs and text fields across kinds -> all rejected!
    draft = _create_draft(api, "blog", title="Quota & Secret Check")
    did = draft["id"]
    for bad_payload in (
        {
            **METADATA,
            "blog": {
                "blocks": [
                    {
                        "kind": "video",
                        "video": {
                            "kind": "link",
                            "url": f"https://admin:{marker}@videos.example.org/x.mp4",
                        },
                    }
                ]
            },
        },
        {
            **METADATA,
            "blog": {
                "blocks": [
                    {
                        "kind": "text",
                        "markdown": f"password={marker}\n-----BEGIN RSA PRIVATE KEY-----",
                    }
                ]
            },
        },
        {
            **METADATA,
            "summary": f"https://user:{marker}@internal.example.org/",
            "blog": {"blocks": []},
        },
    ):
        r = track(api.put(f"/knowledge/entries/{did}/draft", AUTHOR, bad_payload))
        assert r.status_code == 422

    # Upload video + image to draft, filling tenant quota
    track(upload_file(api, AUTHOR, did, MP4, kind="video", name="v.mp4", declared="video/mp4"))
    track(upload_file(api, AUTHOR, did, PNG, kind="image", name="i.png", declared="image/png"))
    over = track(
        upload_file(api, AUTHOR, did, MP4, kind="video", name="v2.mp4", declared="video/mp4")
    )
    assert over.status_code == 409 and over.json()["code"] == "knowledge_quota_exceeded"

    # Delete draft -> 204, assets & blobs removed, quota freed!
    deleted = track(api.delete(f"/knowledge/entries/{did}", AUTHOR))
    assert deleted.status_code == 204
    assert track(api.get(f"/knowledge/entries/{did}", AUTHOR)).status_code == 404
    assert [p for p in (tmp_path / "kc" / "blobs").rglob("*") if p.is_file()] == []

    # Quota is free again on a new video_demo draft
    vd = _create_draft(api, "video_demo", title="Fresh Video Demo")
    again = track(
        upload_file(api, AUTHOR, vd["id"], MP4, kind="video", name="ok.mp4", declared="video/mp4")
    )
    assert again.status_code == 201

    # Search every response, audit event, log line, and sqlite file on disk for the planted marker
    for text in responses:
        assert marker not in text
    audit_dump = repr([r.event.to_data() for r in small_env.services.audit.query()])
    assert marker not in audit_dump
    assert marker not in caplog.text
    for db_file in (tmp_path / "state").rglob("*"):
        if db_file.is_file():
            assert marker.encode("utf-8") not in db_file.read_bytes()
