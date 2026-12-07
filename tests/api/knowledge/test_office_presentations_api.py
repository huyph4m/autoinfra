"""T82 acceptance 1-7 through the HTTP API: .pptx / .docx uploads, table-driven container
refusals, live presentation/document size limits, outline extraction & T81 searchability, zero
subprocess / zero network assertions, full presentation v1 -> v2 lifecycle with historical v1 deck
download, attachment + X-Content-Type-Options: nosniff + per-request auth + HTTP Range support,
and planted secret marker leak check."""

from __future__ import annotations

import hashlib
import logging
import os
import socket
import subprocess
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from cyberrange.connections.secrets import secret_variable, tenant_segment
from cyberrange.domain import Principal, SecretRef
from cyberrange.knowledge import OOXML_DOCX_TYPE, OOXML_PPTX_TYPE

from ...knowledge.office_fixtures import (
    JPEG_TINY,
    PNG_TINY,
    make_docx,
    make_encrypted_ole2_package,
    make_pptx,
    make_zip,
)
from .conftest import (
    ADMIN,
    AUDITOR,
    AUTHOR,
    METADATA,
    OTHER_ADMIN,
    OTHER_TRAINER,
    PDF,
    PEER,
    TENANT,
    TRAINER,
    Env,
    expect_ok,
    settings,
    share,
    upload_file,
)


def _create_draft(api: Any, kind: str, who: Any = AUTHOR, **extra: Any) -> dict[str, Any]:
    body = {**METADATA, "kind": kind, **extra}
    resp = api.post("/knowledge/entries", who, body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _semi_compressible(n: int) -> bytes:
    chunks = [
        hashlib.sha256(i.to_bytes(4, "big")).digest()[:4] + (b"A" * 96)
        for i in range((n // 100) + 1)
    ]
    return b"".join(chunks)[:n]


# ----------------------- c1: table-driven container refusals over HTTP


@pytest.mark.parametrize(
    ("case_name", "declared_type", "payload", "expected_code"),
    [
        (
            "renamed_zip",
            OOXML_PPTX_TYPE,
            make_zip([("notes.txt", b"not an office file")]),
            "office_missing_required_part",
        ),
        (
            "macro_enabled_deck",
            OOXML_PPTX_TYPE,
            make_pptx(extra_entries=[("ppt/vbaProject.bin", b"STUB-NO-MACRO")]),
            "office_macro_forbidden",
        ),
        (
            "embedded_ole_object",
            OOXML_PPTX_TYPE,
            make_pptx(extra_entries=[("ppt/embeddings/oleObject1.bin", b"STUB-OLE")]),
            "office_embedded_object_forbidden",
        ),
        (
            "non_hyperlink_external_relationship",
            OOXML_PPTX_TYPE,
            make_pptx(
                extra_slide1_rels=[
                    (
                        "rIdExt",
                        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                        "https://evil.invalid/track.png",
                        "External",
                    )
                ]
            ),
            "office_external_relationship_forbidden",
        ),
        (
            "doctype_or_entity_declaration",
            OOXML_PPTX_TYPE,
            make_pptx(
                extra_entries=[
                    (
                        "docProps/custom.xml",
                        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e "1">]><x/>',
                    )
                ]
            ),
            "office_xml_dtd_forbidden",
        ),
        (
            "encrypted_office_file",
            OOXML_PPTX_TYPE,
            make_encrypted_ole2_package(),
            "office_encrypted",
        ),
        (
            "over_uncompressed_size_limit",
            OOXML_PPTX_TYPE,
            make_pptx(extra_entries=[("ppt/media/big.bin", _semi_compressible(200_000))]),
            "office_uncompressed_too_large",
        ),
        (
            "over_compression_ratio_limit",
            OOXML_PPTX_TYPE,
            make_pptx(extra_entries=[("ppt/media/bomb.bin", b"A" * 200_000)]),
            "office_compression_ratio_exceeded",
        ),
        (
            "path_escaping_entry_name",
            OOXML_DOCX_TYPE,
            make_docx(extra_entries=[("../escape.xml", b"<x/>")]),
            "office_unsafe_entry_name",
        ),
        (
            "declared_type_disagrees_with_content",
            OOXML_DOCX_TYPE,
            make_pptx([("Slide 1", "Notes")]),
            "type_mismatch",
        ),
    ],
)
def test_api_refuses_forbidden_or_mismatched_office_uploads_before_storing(
    make_env: Any,
    tmp_path: Path,
    case_name: str,
    declared_type: str,
    payload: bytes,
    expected_code: str,
) -> None:
    kc_dir = tmp_path / "kc"
    small_env: Env = make_env(
        settings=settings(
            knowledge_dir=kc_dir,
            knowledge_max_presentation_bytes=16 * 1024,
            knowledge_max_document_bytes=16 * 1024,
        )
    )
    api = small_env.api
    pres = _create_draft(api, "presentation", title="Container Gate Check")
    eid = pres["id"]

    res = upload_file(
        api, AUTHOR, eid, payload, kind="document", name="candidate.pptx", declared=declared_type
    )
    assert res.status_code == 422, (case_name, res.text)
    assert res.json()["code"] == expected_code, (case_name, res.json())
    assert expect_ok(api.get(f"/knowledge/entries/{eid}/assets", AUTHOR))["items"] == []
    assert [p for p in kc_dir.rglob("*") if p.is_file()] == []


# ----------------------- c2, c3, c4, c5, c6: full presentation API & live settings


def test_presentation_and_docx_end_to_end_lifecycle_search_range_headers_and_no_proc_or_net(
    make_env: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    marker = "CR-PLANTED-OFFICE-SECRET-99f1c4b8"
    ref_str = f"secret://tenants/{tenant_segment(TENANT)}/vcenter"
    var_name = secret_variable(SecretRef.parse({"ref": ref_str}))

    deck_v1 = make_pptx(
        [
            ("Zero Trust Segmentation", "Verify micro-perimeter East-West controls."),
            ("Packet Capture Triage", "Inspect Zeek & Suricata flow logs."),
        ],
        external_hyperlink="https://docs.example.org/zt-guide",
        thumbnail=("docProps/thumbnail.png", PNG_TINY),
    )
    pdf_v1 = PDF + b"%pdf-rendition-v1\n"
    deck_v2 = make_pptx(
        [
            ("Zero Trust Segmentation v2", "Updated micro-perimeter rules."),
            ("Packet Capture Triage v2", "Updated flow correlation."),
            ("Containment Automation", "Trigger WireGuard quarantine playbook."),
        ],
        thumbnail=("docProps/thumbnail.jpeg", JPEG_TINY),
    )
    docx_doc = make_docx(
        ["Incident Response SOP", "Step-by-step containment verification."],
        external_hyperlink="https://docs.example.org/sop",
    )

    quota_limit = (
        len(deck_v1)
        + len(PNG_TINY)
        + len(pdf_v1)
        + len(deck_v2)
        + len(JPEG_TINY)
        + len(docx_doc)
        + 40
    )
    env: Env = make_env(
        settings=settings(
            storage="sqlite",
            data_dir=tmp_path / "state",
            knowledge_dir=tmp_path / "kc",
            knowledge_max_presentation_bytes=64 * 1024,
            knowledge_max_document_bytes=32 * 1024,
            knowledge_tenant_quota_bytes=quota_limit,
        ),
        environ={var_name: marker},
    )
    api = env.api
    caplog.set_level(logging.DEBUG)

    # Criterion 4: assert zero subprocesses and zero network calls during all Office operations
    def forbid_proc(*args: object, **kwargs: object) -> None:
        raise AssertionError("server must never spawn a subprocess while handling documents")

    def forbid_net(*args: object, **kwargs: object) -> None:
        raise AssertionError("server must never open a network connection while handling documents")

    monkeypatch.setattr(subprocess, "Popen", forbid_proc)
    monkeypatch.setattr(subprocess, "run", forbid_proc)
    monkeypatch.setattr(os, "system", forbid_proc)
    monkeypatch.setattr(socket, "getaddrinfo", forbid_net)
    monkeypatch.setattr(socket, "create_connection", forbid_net)
    monkeypatch.setattr(socket.socket, "connect", forbid_net)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_net)

    # Plant secret marker in a saved connection and reject a deck smuggling the marker in notes
    conn = api.post(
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
    assert conn.status_code == 201, conn.text

    pres = _create_draft(
        api,
        "presentation",
        title="Zero Trust POC Deck",
        sharing={"audience": "tenant", "right": "view", "users": []},
    )
    eid = pres["id"]
    assert pres["kind"] == "presentation" and pres["status"] == "draft"
    assert pres["slide_count"] == 0

    # Smuggling credential-looking marker in slide notes is rejected before storing
    leaked_deck = make_pptx([("Title", f"password={marker}")])
    bad_secret = upload_file(
        api, AUTHOR, eid, leaked_deck, kind="document", name="leak.pptx", declared=OOXML_PPTX_TYPE
    )
    assert bad_secret.status_code == 422
    assert bad_secret.json()["code"] == "secret_value_forbidden"

    # Criterion 2: live settings limit check before parsing via T71 live settings service
    plat_admin = Principal(id="root", tenant=TENANT, roles=("platform_admin",))
    env.services.platform_settings.set_setting(plat_admin, "knowledge_max_presentation_bytes", 1024)
    over_pres = upload_file(
        api, AUTHOR, eid, deck_v1, kind="document", name="v1.pptx", declared=OOXML_PPTX_TYPE
    )
    assert over_pres.status_code == 422 and over_pres.json()["code"] == "upload_too_large"
    env.services.platform_settings.set_setting(
        plat_admin, "knowledge_max_presentation_bytes", 64 * 1024
    )

    # Upload valid .docx onto a blog entry and verify checksum + attachment download
    blog = _create_draft(
        api,
        "blog",
        title="SOP Blog With DOCX",
        sharing={"audience": "tenant", "right": "view", "users": []},
    )
    docx_asset = expect_ok(
        upload_file(
            api,
            AUTHOR,
            blog["id"],
            docx_doc,
            kind="document",
            name="ir-sop.docx",
            declared=OOXML_DOCX_TYPE,
            chunk=257,
        ),
        201,
    )
    assert docx_asset["media_type"] == OOXML_DOCX_TYPE
    assert docx_asset["digest"] == "sha256:" + hashlib.sha256(docx_doc).hexdigest()
    expect_ok(
        api.put(
            f"/knowledge/entries/{blog['id']}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "SOP Blog With DOCX",
                "blog": {
                    "blocks": [
                        {
                            "id": "b1",
                            "kind": "document",
                            "asset_id": docx_asset["id"],
                            "title": "SOP",
                        }
                    ]
                },
            },
        )
    )
    expect_ok(api.post(f"/knowledge/entries/{blog['id']}/publish", AUTHOR, {}))
    docx_dl = api.get(f"/knowledge/entries/{blog['id']}/assets/{docx_asset['id']}", PEER)
    assert docx_dl.status_code == 200 and docx_dl.content == docx_doc
    assert docx_dl.headers["content-type"].startswith(OOXML_DOCX_TYPE)
    assert docx_dl.headers["x-content-type-options"] == "nosniff"
    assert docx_dl.headers["content-disposition"] == 'attachment; filename="ir-sop.docx"'

    # Criterion 3 & 5: Upload .pptx deck v1 -> auto-extracted outline -> optional PDF -> publish v1
    up_v1 = expect_ok(
        upload_file(
            api,
            AUTHOR,
            eid,
            deck_v1,
            kind="document",
            name="zt-poc-v1.pptx",
            declared=OOXML_PPTX_TYPE,
            chunk=311,
        ),
        201,
    )
    assert up_v1["media_type"] == OOXML_PPTX_TYPE
    assert up_v1["digest"] == "sha256:" + hashlib.sha256(deck_v1).hexdigest()
    assert up_v1["outline"]["slide_count"] == 2
    assert [s["title"] for s in up_v1["outline"]["slides"]] == [
        "Zero Trust Segmentation",
        "Packet Capture Triage",
    ]
    thumb_v1_id = up_v1["outline"]["thumbnail_asset_id"]
    assert thumb_v1_id is not None

    up_pdf = expect_ok(
        upload_file(
            api,
            AUTHOR,
            eid,
            pdf_v1,
            kind="document",
            name="zt-poc-v1.pdf",
            declared="application/pdf",
        ),
        201,
    )

    saved_v1 = expect_ok(
        api.put(
            f"/knowledge/entries/{eid}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "Zero Trust POC Deck",
                "presentation": {
                    "deck_asset_id": up_v1["id"],
                    "pdf_asset_id": up_pdf["id"],
                },
            },
        )
    )
    assert saved_v1["draft"]["presentation"]["outline"]["slide_count"] == 2
    assert saved_v1["draft"]["presentation"]["outline"]["thumbnail_asset_id"] == thumb_v1_id

    pub1 = expect_ok(api.post(f"/knowledge/entries/{eid}/publish", AUTHOR, {"change_note": "v1"}))
    assert pub1["version"] == 1 and pub1["status"] == "published"
    assert pub1["slide_count"] == 2
    assert pub1["presentation"]["deck_asset_id"] == up_v1["id"]
    assert pub1["presentation"]["pdf_asset_id"] == up_pdf["id"]

    # Searchable through T81 GET /knowledge/entries?q=... by extracted slide titles & speaker notes
    by_title = expect_ok(api.get("/knowledge/entries?q=packet+capture+triage", PEER))
    assert [i["id"] for i in by_title["items"]] == [eid]
    assert by_title["items"][0]["slide_count"] == 2
    by_notes = expect_ok(api.get("/knowledge/entries?q=suricata+flow+logs", PEER))
    assert [i["id"] for i in by_notes["items"]] == [eid]
    assert expect_ok(api.get("/knowledge/entries?q=suricata+flow+logs", OTHER_ADMIN))["items"] == []

    # Criterion 6: download headers (attachment, stored Content-Type, nosniff), auth & HTTP Range
    v1_path = f"/knowledge/entries/{eid}/assets/{up_v1['id']}"
    dl_full = api.get(v1_path, PEER)
    assert dl_full.status_code == 200 and dl_full.content == deck_v1
    assert dl_full.headers["content-type"].startswith(OOXML_PPTX_TYPE)
    assert dl_full.headers["content-disposition"] == 'attachment; filename="zt-poc-v1.pptx"'
    assert dl_full.headers["x-content-type-options"] == "nosniff"
    assert dl_full.headers["accept-ranges"] == "bytes"

    dl_range = api.get(v1_path, PEER, headers={"Range": "bytes=10-49"})
    assert dl_range.status_code == 206 and dl_range.content == deck_v1[10:50]
    assert dl_range.headers["content-range"] == f"bytes 10-49/{len(deck_v1)}"
    assert dl_range.headers["x-content-type-options"] == "nosniff"
    assert dl_range.headers["content-disposition"] == 'attachment; filename="zt-poc-v1.pptx"'

    dl_tail = api.get(v1_path, PEER, headers={"Range": "bytes=-20"})
    assert dl_tail.status_code == 206 and dl_tail.content == deck_v1[-20:]
    assert api.get(v1_path, PEER, headers={"Range": f"bytes={len(deck_v1)}-"}).status_code == 416

    # Authorized on every request (full and ranged)
    assert api.get(v1_path, OTHER_TRAINER, headers={"Range": "bytes=0-15"}).status_code == 404
    assert api.get(v1_path, AUDITOR, headers={"Range": "bytes=0-15"}).status_code == 403
    share(api, eid, audience="private", right="view", users=[])
    assert api.get(v1_path, PEER).status_code == 404
    assert api.get(v1_path, PEER, headers={"Range": "bytes=0-15"}).status_code == 404
    share(api, eid, audience="tenant", right="view", users=[])
    assert api.get(v1_path, PEER).status_code == 200

    # Criterion 5: Replace deck -> publish v2 -> earlier v1 deck stays downloadable to audience!
    up_v2 = expect_ok(
        upload_file(
            api,
            AUTHOR,
            eid,
            deck_v2,
            kind="document",
            name="zt-poc-v2.pptx",
            declared=OOXML_PPTX_TYPE,
        ),
        201,
    )
    assert up_v2["outline"]["slide_count"] == 3
    expect_ok(
        api.put(
            f"/knowledge/entries/{eid}/draft",
            AUTHOR,
            {
                **METADATA,
                "title": "Zero Trust POC Deck",
                "presentation": {
                    "deck_asset_id": up_v2["id"],
                    "pdf_asset_id": None,
                },
            },
        )
    )
    # While v2 is an unpublished draft, PEER cannot download v2 deck yet
    v2_path = f"/knowledge/entries/{eid}/assets/{up_v2['id']}"
    assert api.get(v2_path, PEER).status_code == 404

    pub2 = expect_ok(api.post(f"/knowledge/entries/{eid}/publish", AUTHOR, {"change_note": "v2"}))
    assert pub2["version"] == 2 and pub2["slide_count"] == 3

    ver_list = expect_ok(api.get(f"/knowledge/entries/{eid}/versions", TRAINER))["items"]
    assert [v["number"] for v in ver_list] == [1, 2]
    assert ver_list[0]["presentation"]["deck_asset_id"] == up_v1["id"]
    assert ver_list[0]["presentation"]["outline"]["slide_count"] == 2
    assert ver_list[1]["presentation"]["deck_asset_id"] == up_v2["id"]
    assert ver_list[1]["presentation"]["outline"]["slide_count"] == 3

    # Both v1 (earlier deck) and v2 are downloadable by callers permitted to see them
    assert api.get(v1_path, TRAINER).content == deck_v1
    assert api.get(v2_path, TRAINER).content == deck_v2
    assert api.get(f"/knowledge/entries/{eid}/assets/{up_pdf['id']}", TRAINER).content == pdf_v1

    # Quota is accounted across decks, thumbnails, PDF renditions, and DOCX
    over_quota = upload_file(
        api, AUTHOR, eid, deck_v1, kind="document", name="extra.pptx", declared=OOXML_PPTX_TYPE
    )
    assert over_quota.status_code == 409
    assert over_quota.json()["code"] == "knowledge_quota_exceeded"

    # Planted secret marker appears nowhere in logs, audit events, or SQLite files
    audit_dump = repr([r.event.to_data() for r in env.services.audit.query()])
    assert marker not in audit_dump
    assert marker not in caplog.text
    for db_file in (tmp_path / "state").rglob("*"):
        if db_file.is_file():
            assert marker.encode("utf-8") not in db_file.read_bytes()
