"""T82 criteria 1-7 at the service and container-validator levels (parametrized over in-memory
and sqlite stores): safe OOXML (.pptx / .docx) container validation, size-limit-before-parsing &
bounded memory/time at the limit, PPTX outline & thumbnail extraction + text screening + T81
searchability, zero subprocess & zero network guarantees, full presentation lifecycle & versioning
with tenant quota accounting, and unchanged legacy allow-list behaviour."""

from __future__ import annotations

import hashlib
import os
import socket
import subprocess
import time
import tracemalloc
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest

from cyberrange.domain import AuditOutcome, DomainValidationError, KnowledgeKind
from cyberrange.knowledge import (
    OOXML_DOCX_TYPE,
    OOXML_PPTX_TYPE,
    AssetNotFoundError,
    EntryAudience,
    EntryNotFoundError,
    EntrySharing,
    EntryStateError,
    EntryStatus,
    KnowledgeQuotaError,
    Limits,
    OoxmlLimits,
    PresentationSlide,
    UploadRejectedError,
    inspect_ooxml,
    sniff,
)
from cyberrange.knowledge.sniff import check_declared
from cyberrange.scenarios import Right

from .conftest import (
    ALICE,
    BOB,
    CAROL,
    CURATOR,
    METADATA,
    PDF,
    PNG,
    ZED,
    World,
    build,
    upload,
)
from .office_fixtures import (
    JPEG_TINY,
    PNG_TINY,
    make_docx,
    make_encrypted_ole2_package,
    make_pptx,
    make_zip,
    set_zip_encrypted_flag,
    spoof_zip_uncompressed_sizes,
)


def _blobs(world: World) -> list[Path]:
    return [p for p in (world.root / "kc" / "blobs").rglob("*") if p.is_file()]


def _staged(world: World) -> list[Path]:
    return list((world.root / "kc" / "staging").iterdir())


def _semi_compressible_payload(target_uncompressed: int) -> bytes:
    """Deterministic payload with ~20:1 deflate ratio (exceeds uncompressed cap without hitting
    the 100:1 compression-ratio cap)."""
    chunks = [
        hashlib.sha256(i.to_bytes(4, "big")).digest()[:4] + (b"A" * 96)
        for i in range((target_uncompressed // 100) + 1)
    ]
    return b"".join(chunks)[:target_uncompressed]


# ----------------------- c1 & c7: sniffing, declared match, table-driven refusals


def test_valid_pptx_and_docx_are_sniffed_accepted_checksummed_and_checked_against_declared(
    world: World,
) -> None:
    pptx = make_pptx(
        [("Architecture", "Zero-trust segment"), ("Operations", "Telemetry flow")],
        external_hyperlink="https://docs.example.org/architecture",
    )
    docx = make_docx(
        ["Executive Summary", "Detailed threat model."],
        external_hyperlink="https://docs.example.org/spec",
    )

    assert sniff(pptx) == OOXML_PPTX_TYPE
    assert sniff(docx) == OOXML_DOCX_TYPE
    assert check_declared(OOXML_PPTX_TYPE, OOXML_PPTX_TYPE)
    assert check_declared(OOXML_DOCX_TYPE, OOXML_DOCX_TYPE)
    assert not check_declared(OOXML_DOCX_TYPE, OOXML_PPTX_TYPE)
    assert not check_declared(OOXML_PPTX_TYPE, OOXML_DOCX_TYPE)
    assert not check_declared("application/pdf", OOXML_PPTX_TYPE)

    blog = world.service.create_draft(ALICE, kind=KnowledgeKind.BLOG, metadata=METADATA)
    eid = blog.entry.id

    # Multi-chunk upload (small 137-byte chunks) verifies chunked ZIP handling
    pptx_asset = upload(
        world,
        ALICE,
        eid,
        pptx,
        kind="document",
        name="Deck.pptx",
        declared=OOXML_PPTX_TYPE,
        chunk=137,
    )
    docx_asset = upload(
        world,
        ALICE,
        eid,
        docx,
        kind="document",
        name="Runbook.docx",
        declared=OOXML_DOCX_TYPE,
        chunk=113,
    )

    assert pptx_asset.media_type == OOXML_PPTX_TYPE
    assert pptx_asset.digest == "sha256:" + hashlib.sha256(pptx).hexdigest()
    assert pptx_asset.size == len(pptx)
    assert docx_asset.media_type == OOXML_DOCX_TYPE
    assert docx_asset.digest == "sha256:" + hashlib.sha256(docx).hexdigest()
    assert docx_asset.size == len(docx)

    # Declared-vs-content mismatches are refused before storing anything extra
    before_blobs = set(_blobs(world))
    before_bytes = world.store.tenant_bytes(ALICE.tenant)
    for bad_declared, payload in (
        (OOXML_DOCX_TYPE, pptx),
        (OOXML_PPTX_TYPE, docx),
        ("application/pdf", pptx),
        (OOXML_PPTX_TYPE, PDF),
        (OOXML_DOCX_TYPE, PNG),
    ):
        with pytest.raises(UploadRejectedError) as mismatch:
            upload(world, ALICE, eid, payload, kind="document", declared=bad_declared)
        assert mismatch.value.code == "type_mismatch"

    assert set(_blobs(world)) == before_blobs
    assert _staged(world) == []
    assert world.store.tenant_bytes(ALICE.tenant) == before_bytes


def _build_forbidden_cases() -> list[tuple[str, str, Callable[[], bytes], str]]:
    return [
        (
            "renamed_plain_zip",
            OOXML_PPTX_TYPE,
            lambda: make_zip([("readme.txt", b"just a renamed zip archive\n")]),
            "office_missing_required_part",
        ),
        (
            "macro_vba_project_part",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(extra_entries=[("ppt/vbaProject.bin", b"NO-REAL-MACRO-STUB")]),
            "office_macro_forbidden",
        ),
        (
            "macro_enabled_content_type",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                main_content_type=(
                    "application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml"
                )
            ),
            "office_macro_forbidden",
        ),
        (
            "embedded_ole_object_part",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                extra_entries=[("ppt/embeddings/oleObject1.bin", b"OLE-STUB")],
                extra_slide1_rels=[
                    (
                        "rIdOle1",
                        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject",
                        "../embeddings/oleObject1.bin",
                        None,
                    )
                ],
            ),
            "office_embedded_object_forbidden",
        ),
        (
            "embedded_activex_control",
            OOXML_DOCX_TYPE,
            lambda: make_docx(extra_entries=[("word/activeX/activeX1.xml", b"<ax/>")]),
            "office_embedded_object_forbidden",
        ),
        (
            "external_non_hyperlink_relationship_pptx",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                extra_slide1_rels=[
                    (
                        "rIdExtImg",
                        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                        "https://evil.invalid/pixel.png",
                        "External",
                    )
                ]
            ),
            "office_external_relationship_forbidden",
        ),
        (
            "external_attached_template_relationship_docx",
            OOXML_DOCX_TYPE,
            lambda: make_docx(
                extra_doc_rels=[
                    (
                        "rIdTpl",
                        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/attachedTemplate",
                        "https://evil.invalid/template.dotm",
                        "External",
                    )
                ]
            ),
            "office_external_relationship_forbidden",
        ),
        (
            "xml_doctype_declaration",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                override_entries={
                    "docProps/core.xml": (
                        b'<?xml version="1.0" encoding="UTF-8"?>'
                        b'<!DOCTYPE coreProperties SYSTEM "http://evil.invalid/xxe.dtd">'
                        b"<coreProperties/>"
                    )
                }
            ),
            "office_xml_dtd_forbidden",
        ),
        (
            "xml_entity_billion_laughs",
            OOXML_DOCX_TYPE,
            lambda: make_docx(
                extra_entries=[
                    (
                        "docProps/custom.xml",
                        (
                            b'<?xml version="1.0"?>'
                            b'<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;">]>'
                            b"<props>&lol2;</props>"
                        ),
                    )
                ]
            ),
            "office_xml_dtd_forbidden",
        ),
        (
            "xml_utf16_doctype_smuggle",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                extra_entries=[
                    (
                        "docProps/custom.xml",
                        (
                            '<?xml version="1.0" encoding="UTF-16"?>'
                            '<!DOCTYPE x [<!ENTITY xxe "boom">]><x/>'
                        ).encode("utf-16"),
                    )
                ]
            ),
            "office_xml_dtd_forbidden",
        ),
        (
            "encrypted_ole2_package",
            OOXML_PPTX_TYPE,
            make_encrypted_ole2_package,
            "office_encrypted",
        ),
        (
            "encrypted_zip_entry_flag",
            OOXML_DOCX_TYPE,
            lambda: set_zip_encrypted_flag(make_docx()),
            "office_encrypted",
        ),
        (
            "over_entry_count_limit",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(extra_entries=[(f"ppt/media/f{i}.bin", b"x") for i in range(35)]),
            "office_too_many_entries",
        ),
        (
            "over_archive_file_size_limit",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(stored_entries=[("ppt/media/big.bin", b"X" * 35_000)]),
            "upload_too_large",
        ),
        (
            "over_uncompressed_size_limit",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                extra_entries=[("ppt/media/expanded.bin", _semi_compressible_payload(300_000))]
            ),
            "office_uncompressed_too_large",
        ),
        (
            "over_compression_ratio_limit",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(extra_entries=[("ppt/media/bomb.bin", b"Z" * 220_000)]),
            "office_compression_ratio_exceeded",
        ),
        (
            "spoofed_zip_header_corrupt_archive",
            OOXML_PPTX_TYPE,
            lambda: spoof_zip_uncompressed_sizes(
                make_pptx(extra_entries=[("ppt/media/bomb.bin", b"Q" * 40_000)]),
                fake_size=32,
            ),
            "office_invalid_archive",
        ),
        (
            "path_escaping_dotdot_entry",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(extra_entries=[("../../outside.xml", b"<x/>")]),
            "office_unsafe_entry_name",
        ),
        (
            "path_backslash_entry",
            OOXML_DOCX_TYPE,
            lambda: make_docx(extra_entries=[("word\\evil.xml", b"<x/>")]),
            "office_unsafe_entry_name",
        ),
        (
            "path_leading_slash_entry",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(extra_entries=[("/ppt/evil.xml", b"<x/>")]),
            "office_unsafe_entry_name",
        ),
        (
            "relationship_target_escaping_package_root",
            OOXML_PPTX_TYPE,
            lambda: make_pptx(
                extra_slide1_rels=[
                    (
                        "rIdEsc",
                        "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
                        "../../../etc/passwd",
                        None,
                    )
                ]
            ),
            "office_unsafe_entry_name",
        ),
    ]


@pytest.mark.parametrize(
    ("case_name", "declared_type", "factory", "expected_code"),
    _build_forbidden_cases(),
    ids=[c[0] for c in _build_forbidden_cases()],
)
def test_forbidden_office_containers_are_refused_before_anything_is_stored(
    tmp_path: Path,
    case_name: str,
    declared_type: str,
    factory: Callable[[], bytes],
    expected_code: str,
) -> None:
    # Tight limits (32 KiB presentation/document, 30 max entries) keep every table case sub-ms
    w = build(
        tmp_path,
        "sqlite",
        limits=Limits(
            max_presentation_bytes=32 * 1024,
            max_document_bytes=32 * 1024,
            max_ooxml_entries=30,
        ),
    )
    try:
        draft = w.service.create_draft(ALICE, kind=KnowledgeKind.PRESENTATION, metadata=METADATA)
        eid = draft.entry.id
        payload = factory()

        # Content sniffer also refuses every forbidden container (except custom tight-limit
        # cases that only trip the custom 30-entry / 32-KiB operator limits).
        if case_name not in (
            "over_entry_count_limit",
            "over_archive_file_size_limit",
            "over_uncompressed_size_limit",
        ):
            assert sniff(payload) is None

        with pytest.raises(UploadRejectedError) as exc:
            upload(w, ALICE, eid, payload, kind="document", name="bad.pptx", declared=declared_type)
        assert exc.value.code == expected_code, (case_name, exc.value.code, exc.value.message)

        # Nothing stored, nothing staged, zero tenant quota held, rejection audited with stable code
        assert w.service.assets(ALICE, eid) == ()
        assert _blobs(w) == []
        assert _staged(w) == []
        assert w.store.tenant_bytes(ALICE.tenant) == 0
        reject_events = [e for e in w.audit.events if e.action == "knowledge.upload.reject"]
        assert reject_events[-1].outcome is AuditOutcome.FAILURE
        assert reject_events[-1].details == {"reason": expected_code}
    finally:
        close = getattr(w.store, "close", None)
        if close:
            close()


def test_default_2500_entry_limit_refuses_archive_with_2501_entries() -> None:
    archive = make_pptx(extra_entries=[(f"ppt/media/e{i}.bin", b"1") for i in range(2500)])
    with pytest.raises(UploadRejectedError) as exc:
        inspect_ooxml(archive, max_bytes=10 * 1024 * 1024, limits=OoxmlLimits())
    assert exc.value.code == "office_too_many_entries"


# ----------------------- c2: size limit before parsing & bounded memory/time


def test_size_limit_is_checked_before_parsing_and_follows_live_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = {"pptx": 2048, "docx": 1536}
    clock_world = build(tmp_path, "memory")
    svc = clock_world.service
    # Inject live Limits callable (T71 pattern)
    svc._limits_provider = lambda: Limits(  # type: ignore[misc]
        max_presentation_bytes=live["pptx"],
        max_document_bytes=live["docx"],
    )
    eid = svc.create_draft(ALICE, kind=KnowledgeKind.BLOG, metadata=METADATA).entry.id

    def forbid_zipfile(*args: object, **kwargs: object) -> None:
        raise AssertionError("zipfile.ZipFile must never be opened when size exceeds limit")

    monkeypatch.setattr(zipfile, "ZipFile", forbid_zipfile)

    # Direct validator checks byte length / stat size BEFORE touching ZipFile
    oversize_bytes = b"PK\x03\x04" + b"\x00" * 3000
    with pytest.raises(UploadRejectedError) as direct_err:
        inspect_ooxml(oversize_bytes, max_bytes=2048)
    assert direct_err.value.code == "upload_too_large"

    oversize_file = tmp_path / "oversize.pptx"
    oversize_file.write_bytes(oversize_bytes)
    with pytest.raises(UploadRejectedError) as path_err:
        inspect_ooxml(oversize_file, max_bytes=2048)
    assert path_err.value.code == "upload_too_large"

    # Service upload rejects oversize .pptx and .docx before staging or parsing
    with pytest.raises(UploadRejectedError) as pptx_over:
        svc.begin_upload(
            ALICE, eid, kind="document", name="big.pptx", declared_type=OOXML_PPTX_TYPE, size=2049
        )
    assert pptx_over.value.code == "upload_too_large"

    with pytest.raises(UploadRejectedError) as docx_over:
        svc.begin_upload(
            ALICE, eid, kind="document", name="big.docx", declared_type=OOXML_DOCX_TYPE, size=1537
        )
    assert docx_over.value.code == "upload_too_large"

    # Raising live limits takes effect immediately without restart
    live["pptx"] = 16_384
    live["docx"] = 16_384
    up_ok = svc.begin_upload(
        ALICE, eid, kind="document", name="ok.pptx", declared_type=OOXML_PPTX_TYPE, size=4096
    )
    svc.abort_upload(ALICE, up_ok.id)


def test_at_limit_pptx_has_bounded_memory_and_execution_time(tmp_path: Path) -> None:
    limit_bytes = 4 * 1024 * 1024  # 4 MiB limit
    slides = [(f"Slide {i}: Segment Architecture", f"Notes for slide {i}.") for i in range(1, 13)]
    base_deck = make_pptx(slides, thumbnail=("docProps/thumbnail.png", PNG_TINY))
    # Stored binary media entry brings the archive right up to the 4 MiB limit
    pad_len = limit_bytes - len(base_deck) - 160
    at_limit_deck = make_pptx(
        slides,
        thumbnail=("docProps/thumbnail.png", PNG_TINY),
        stored_entries=[("ppt/media/diagram.bin", b"\x89" * pad_len)],
    )
    assert limit_bytes - 2048 <= len(at_limit_deck) <= limit_bytes

    staged_file = tmp_path / "at_limit.pptx"
    staged_file.write_bytes(at_limit_deck)

    del base_deck
    del at_limit_deck

    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        t0 = time.perf_counter()
        result = inspect_ooxml(staged_file, max_bytes=limit_bytes)
        elapsed = time.perf_counter() - t0
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result.media_type == OOXML_PPTX_TYPE
    assert result.outline is not None and result.outline.slide_count == 12
    # Streaming validator does NOT buffer binary media parts in RAM: peak < 2 MiB for a 4 MiB file
    assert peak_bytes < 2 * 1024 * 1024, f"peak memory {peak_bytes} exceeded 2 MiB bound"
    assert elapsed < 2.0, f"inspection took {elapsed:.3f}s (bound: 2.0s)"


# ----------------------- c3: PPTX outline, thumbnail, screening & T81 search


def test_pptx_outline_slide_order_notes_thumbnail_screening_and_t81_search(
    world: World,
) -> None:
    svc = world.service
    # Create 3 slides in files slide1..slide3, but order them [2, 1, 3] in <p:sldIdLst>
    deck = make_pptx(
        [
            ("Lateral Movement Analysis", "Inspect east-west SMB & Kerberos telemetry."),
            ("Executive Cover & Scope", "Welcome notes\nSecond line of cover notes."),
            ("Containment Playbook", "Isolate compromised hypervisor port-group."),
        ],
        slide_order=[2, 1, 3],
        title_ph_types={1: "title", 2: "ctrTitle", 3: None},
        thumbnail=("docProps/thumbnail.png", PNG_TINY),
    )

    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.PRESENTATION,
        metadata={**METADATA, "title": "IR Architecture Briefing"},
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
    )
    eid = draft.entry.id

    deck_asset = upload(
        world, ALICE, eid, deck, kind="document", name="briefing.pptx", declared=OOXML_PPTX_TYPE
    )
    assert deck_asset.outline is not None
    assert deck_asset.outline.slide_count == 3
    assert deck_asset.outline.thumbnail_asset_id is not None
    assert deck_asset.outline.slides == (
        PresentationSlide(
            number=1,
            title="Executive Cover & Scope",
            notes="Welcome notes\nSecond line of cover notes.",
        ),
        PresentationSlide(
            number=2,
            title="Lateral Movement Analysis",
            notes="Inspect east-west SMB & Kerberos telemetry.",
        ),
        PresentationSlide(
            number=3,
            title="Containment Playbook",
            notes="Isolate compromised hypervisor port-group.",
        ),
    )

    # Verify extracted thumbnail asset was stored by content checksum and matches PNG_TINY
    thumb_id = deck_asset.outline.thumbnail_asset_id
    with svc.open_asset(ALICE, eid, thumb_id).handle as h:
        assert h.read() == PNG_TINY

    # Attach deck to draft without repeating outline -> auto-populated from deck_asset
    saved = svc.save_draft(
        ALICE,
        eid,
        metadata={**METADATA, "title": "IR Architecture Briefing"},
        presentation={"deck_asset_id": deck_asset.id},
    )
    assert saved.draft is not None and saved.draft.presentation is not None
    assert saved.draft.presentation.outline == deck_asset.outline
    assert saved.slide_count == 3

    # Spoofed mismatched outline on save_draft is refused fail-closed
    with pytest.raises(DomainValidationError) as spoofed:
        svc.save_draft(
            ALICE,
            eid,
            metadata={**METADATA, "title": "IR Architecture Briefing"},
            presentation={
                "deck_asset_id": deck_asset.id,
                "outline": {
                    "slide_count": 1,
                    "slides": [{"number": 1, "title": "Fake", "notes": ""}],
                },
            },
        )
    assert spoofed.value.code == "outline_mismatch"

    published = svc.publish_draft(ALICE, eid)
    assert published.version is not None and published.version.presentation is not None
    assert published.version.presentation.outline.slide_count == 3

    # Searchable through T81 by slide title AND speaker notes, respecting audience visibility
    assert [r.entry.id for r in svc.list(BOB, q="kerberos telemetry")] == [eid]
    assert [r.entry.id for r in svc.list(BOB, q="containment playbook")] == [eid]
    assert [r.entry.id for r in svc.list(BOB, q="hypervisor port-group")] == [eid]
    assert svc.counts(BOB, q="kerberos").by_kind[KnowledgeKind.PRESENTATION] == 1
    assert svc.list(ZED, q="kerberos") == ()
    assert svc.counts(ZED, q="kerberos").total == 0

    # Screening: control characters (DEL 0x7f) and credential-looking text refused
    bad_ctrl_deck = make_pptx([("Bad\x7fTitle", "Clean notes")])
    with pytest.raises(UploadRejectedError) as ctrl_err:
        upload(
            world,
            ALICE,
            eid,
            bad_ctrl_deck,
            kind="document",
            name="ctrl.pptx",
            declared=OOXML_PPTX_TYPE,
        )
    assert ctrl_err.value.code == "control_characters"

    bad_secret_deck = make_pptx(
        [
            (
                "Clean Title",
                "Lab login: password=SuperSecretValue99!\n-----BEGIN RSA PRIVATE KEY-----",
            )
        ]
    )
    with pytest.raises(UploadRejectedError) as sec_err:
        upload(
            world,
            ALICE,
            eid,
            bad_secret_deck,
            kind="document",
            name="secret.pptx",
            declared=OOXML_PPTX_TYPE,
        )
    assert sec_err.value.code == "secret_value_forbidden"

    # Spoofed thumbnail (HTML bytes inside docProps/thumbnail.png) refused
    spoof_thumb_deck = make_pptx(
        [("Slide 1", "Notes")],
        thumbnail=("docProps/thumbnail.png", b"<html><script>alert(1)</script></html>"),
    )
    with pytest.raises(UploadRejectedError) as thumb_err:
        upload(
            world,
            ALICE,
            eid,
            spoof_thumb_deck,
            kind="document",
            name="badthumb.pptx",
            declared=OOXML_PPTX_TYPE,
        )
    assert thumb_err.value.code == "office_invalid_thumbnail"


# ----------------------- c4: zero subprocesses and zero network calls


def test_document_handling_starts_no_subprocess_and_makes_no_network_call(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbid_process(*args: object, **kwargs: object) -> None:
        raise AssertionError("Office document handling must never start a subprocess")

    def forbid_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("Office document handling must never make a network call")

    monkeypatch.setattr(subprocess, "Popen", forbid_process)
    monkeypatch.setattr(subprocess, "run", forbid_process)
    monkeypatch.setattr(os, "system", forbid_process)
    monkeypatch.setattr(os, "spawnve", forbid_process)
    if hasattr(os, "posix_spawn"):
        monkeypatch.setattr(os, "posix_spawn", forbid_process)

    monkeypatch.setattr(socket, "getaddrinfo", forbid_network)
    monkeypatch.setattr(socket, "create_connection", forbid_network)
    monkeypatch.setattr(socket.socket, "connect", forbid_network)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)

    svc = world.service
    draft = svc.create_draft(
        ALICE,
        kind=KnowledgeKind.PRESENTATION,
        metadata=METADATA,
        sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW),
    )
    eid = draft.entry.id

    pptx = make_pptx(
        [("Deck With External Link", "Never followed by server")],
        external_hyperlink="https://untrusted.example.org/never-fetch",
        thumbnail=("docProps/thumbnail.jpeg", JPEG_TINY),
    )
    docx = make_docx(
        ["Doc With External Link"],
        external_hyperlink="https://untrusted.example.org/never-fetch-doc",
    )

    deck_asset = upload(
        world, ALICE, eid, pptx, kind="document", name="safe.pptx", declared=OOXML_PPTX_TYPE
    )
    blog = svc.create_draft(ALICE, kind=KnowledgeKind.BLOG, metadata=METADATA)
    doc_asset = upload(
        world,
        ALICE,
        blog.entry.id,
        docx,
        kind="document",
        name="safe.docx",
        declared=OOXML_DOCX_TYPE,
    )

    svc.save_draft(ALICE, eid, metadata=METADATA, presentation={"deck_asset_id": deck_asset.id})
    svc.publish_draft(ALICE, eid)
    assert [r.entry.id for r in svc.list(BOB, q="never followed")] == [eid]
    with svc.open_asset(BOB, eid, deck_asset.id).handle as h:
        assert h.read() == pptx
    with svc.open_asset(ALICE, blog.entry.id, doc_asset.id).handle as h:
        assert h.read() == docx


# ----------------------- c5: presentation lifecycle, deck replacement & quota


def test_presentation_lifecycle_versions_earlier_deck_download_and_quota(
    tmp_path: Path,
) -> None:
    deck_v1 = make_pptx(
        [("V1 Intro", "First release notes"), ("V1 Lab", "Topology walk")],
        thumbnail=("docProps/thumbnail.png", PNG_TINY),
    )
    pdf_v1 = PDF + b"%rendition-v1\n"
    deck_v2 = make_pptx(
        [
            ("V2 Intro", "Second release notes"),
            ("V2 Lab", "Updated topology"),
            ("V2 Takeaways", "Hardening checklist"),
        ],
        thumbnail=("docProps/thumbnail.jpeg", JPEG_TINY),
    )
    exact_needed = len(deck_v1) + len(PNG_TINY) + len(pdf_v1) + len(deck_v2) + len(JPEG_TINY)

    w = build(tmp_path, "sqlite", limits=Limits(tenant_quota_bytes=exact_needed + 32))
    try:
        svc = w.service
        draft = svc.create_draft(
            ALICE,
            kind=KnowledgeKind.PRESENTATION,
            metadata={**METADATA, "title": "NGFW POC Deck"},
            sharing=EntrySharing(audience=EntryAudience.USERS, right=Right.VIEW, users=("bob",)),
        )
        eid = draft.entry.id

        # 1. Upload v1 deck + optional PDF rendition -> attach to draft -> publish v1
        a_deck_v1 = upload(
            w, ALICE, eid, deck_v1, kind="document", name="ngfw-v1.pptx", declared=OOXML_PPTX_TYPE
        )
        a_pdf_v1 = upload(
            w, ALICE, eid, pdf_v1, kind="document", name="ngfw-v1.pdf", declared="application/pdf"
        )
        assert a_deck_v1.outline is not None
        thumb_v1_id = a_deck_v1.outline.thumbnail_asset_id
        assert thumb_v1_id is not None

        assert w.store.tenant_bytes(ALICE.tenant) == len(deck_v1) + len(PNG_TINY) + len(pdf_v1)

        svc.save_draft(
            ALICE,
            eid,
            metadata={**METADATA, "title": "NGFW POC Deck"},
            presentation={"deck_asset_id": a_deck_v1.id, "pdf_asset_id": a_pdf_v1.id},
        )
        # Draft is visible only to owner and curators
        with pytest.raises(EntryNotFoundError):
            svc.get(BOB, eid)
        assert svc.get(CURATOR, eid).entry.status is EntryStatus.DRAFT

        pub_v1 = svc.publish_draft(ALICE, eid, change_note="v1 deck")
        assert pub_v1.version_number == 1 and pub_v1.slide_count == 2
        assert svc.get(BOB, eid).slide_count == 2

        # 2. Upload v2 replacement deck -> stage draft (BOB still sees v1 and cannot access v2 yet!)
        a_deck_v2 = upload(
            w, ALICE, eid, deck_v2, kind="document", name="ngfw-v2.pptx", declared=OOXML_PPTX_TYPE
        )
        assert a_deck_v2.outline is not None
        thumb_v2_id = a_deck_v2.outline.thumbnail_asset_id
        assert thumb_v2_id is not None and thumb_v2_id != thumb_v1_id
        assert w.store.tenant_bytes(ALICE.tenant) == exact_needed

        svc.save_draft(
            ALICE,
            eid,
            metadata={**METADATA, "title": "NGFW POC Deck v2"},
            presentation={"deck_asset_id": a_deck_v2.id, "pdf_asset_id": None},
        )
        assert svc.get(BOB, eid).version_number == 1
        with pytest.raises(AssetNotFoundError):
            svc.open_asset(BOB, eid, a_deck_v2.id)

        # 3. Publish v2 -> creates version 2; earlier v1 deck & PDF remain downloadable to BOB!
        pub_v2 = svc.publish_draft(ALICE, eid, change_note="v2 deck")
        assert pub_v2.version_number == 2 and pub_v2.slide_count == 3

        versions = svc.versions(BOB, eid)
        assert [v.number for v in versions] == [1, 2]
        assert versions[0].presentation is not None
        assert versions[0].presentation.deck_asset_id == a_deck_v1.id
        assert versions[0].presentation.pdf_asset_id == a_pdf_v1.id
        assert versions[0].presentation.outline.slide_count == 2
        assert versions[1].presentation is not None
        assert versions[1].presentation.deck_asset_id == a_deck_v2.id
        assert versions[1].presentation.outline.slide_count == 3

        with svc.open_asset(BOB, eid, a_deck_v1.id).handle as h1:
            assert h1.read() == deck_v1
        with svc.open_asset(BOB, eid, a_pdf_v1.id).handle as hp1:
            assert hp1.read() == pdf_v1
        with svc.open_asset(BOB, eid, thumb_v1_id).handle as ht1:
            assert ht1.read() == PNG_TINY
        with svc.open_asset(BOB, eid, a_deck_v2.id).handle as h2:
            assert h2.read() == deck_v2
        with svc.open_asset(BOB, eid, thumb_v2_id).handle as ht2:
            assert ht2.read() == JPEG_TINY

        # CAROL (outside named-users audience) and ZED (another tenant) cannot download v1 or v2
        for outsider in (CAROL, ZED):
            with pytest.raises(EntryNotFoundError):
                svc.open_asset(outsider, eid, a_deck_v1.id)
            with pytest.raises(EntryNotFoundError):
                svc.open_asset(outsider, eid, a_deck_v2.id)

        # Published v1 deck cannot be removed
        with pytest.raises(EntryStateError) as in_pub:
            svc.remove_asset(ALICE, eid, a_deck_v1.id)
        assert in_pub.value.code == "asset_in_published_version"

        # 4. Quota accounted: another deck upload exceeding the remaining 32 bytes is refused
        other_draft = svc.create_draft(
            ALICE, kind=KnowledgeKind.PRESENTATION, metadata={**METADATA, "title": "Second Deck"}
        )
        with pytest.raises(KnowledgeQuotaError) as q_err:
            upload(
                w,
                ALICE,
                other_draft.entry.id,
                deck_v1,
                kind="document",
                name="over.pptx",
                declared=OOXML_PPTX_TYPE,
            )
        assert q_err.value.code == "knowledge_quota_exceeded"
        assert _staged(w) == []
    finally:
        close = getattr(w.store, "close", None)
        if close:
            close()


def test_deleting_presentation_draft_frees_deck_thumbnail_and_pdf_quota(world: World) -> None:
    svc = world.service
    draft = svc.create_draft(ALICE, kind=KnowledgeKind.PRESENTATION, metadata=METADATA)
    eid = draft.entry.id
    deck = make_pptx([("Slide 1", "Notes")], thumbnail=("docProps/thumbnail.png", PNG_TINY))
    upload(world, ALICE, eid, deck, kind="document", name="d.pptx", declared=OOXML_PPTX_TYPE)
    upload(world, ALICE, eid, PDF, kind="document", name="d.pdf", declared="application/pdf")
    assert world.store.tenant_bytes(ALICE.tenant) == len(deck) + len(PNG_TINY) + len(PDF)

    svc.delete_draft(ALICE, eid)
    assert world.store.tenant_bytes(ALICE.tenant) == 0
    assert _blobs(world) == []
