"""T55 acceptance 5 (uploads), 6 (video link, service half) and 8 (quota), at the service level."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from cyberrange.domain import AuditOutcome, DomainValidationError
from cyberrange.knowledge import (
    AssetCorruptError,
    AssetNotFoundError,
    EntryAudience,
    EntryNotFoundError,
    EntrySharing,
    EntryVersionConflictError,
    KnowledgeQuotaError,
    KnowledgeService,
    Limits,
    UploadRejectedError,
)
from cyberrange.scenarios import Right

from .conftest import ALICE, BOB, HTML, MP4, PDF, PNG, VEE, World, build, upload


def blobs(world: World) -> list[Path]:
    return [p for p in (world.root / "kc" / "blobs").rglob("*") if p.is_file()]


def staged(world: World) -> list[Path]:
    return list((world.root / "kc" / "staging").iterdir())


def test_an_upload_is_stored_by_its_checksum_and_listed(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    asset = upload(world, ALICE, eid, PDF, name="../../etc/Guide v1.pdf", chunk=7)
    assert asset.digest == "sha256:" + hashlib.sha256(PDF).hexdigest()
    assert (asset.size, asset.media_type, asset.kind) == (len(PDF), "application/pdf", "attachment")
    assert asset.name == "Guide v1.pdf"  # never a path
    assert [a.id for a in world.service.assets(ALICE, eid)] == [asset.id]
    with world.service.open_asset(ALICE, eid, asset.id).handle as handle:
        assert handle.read() == PDF
    assert staged(world) == [] and len(blobs(world)) == 1


def test_an_upload_over_the_limit_is_rejected_when_declared_and_as_it_arrives(
    tmp_path: Path,
) -> None:
    w = build(tmp_path, "memory", limits=Limits(max_video_bytes=100, max_attachment_bytes=50))
    eid = w.publish(ALICE).entry.id
    with pytest.raises(UploadRejectedError) as declared:
        w.service.begin_upload(
            ALICE, eid, kind="attachment", name="a.pdf", declared_type="application/pdf", size=51
        )
    assert declared.value.code == "upload_too_large"
    with pytest.raises(UploadRejectedError) as video:
        w.service.begin_upload(
            ALICE, eid, kind="video", name="a.mp4", declared_type="video/mp4", size=101
        )
    assert video.value.code == "upload_too_large"
    # declares a small size then sends more: aborted, nothing kept
    up = w.service.begin_upload(
        ALICE, eid, kind="attachment", name="a.pdf", declared_type="application/pdf", size=40
    )
    w.service.append_chunk(ALICE, up.id, 0, PDF[:20])
    with pytest.raises(UploadRejectedError) as overrun:
        w.service.append_chunk(ALICE, up.id, 20, b"x" * 30)
    assert overrun.value.code == "upload_overrun"
    assert w.service.assets(ALICE, eid) == () and blobs(w) == [] and staged(w) == []
    with pytest.raises(EntryNotFoundError):  # the aborted upload is gone
        w.service.append_chunk(ALICE, up.id, 20, b"x")


def test_the_default_video_limit_is_500_megabytes() -> None:
    assert Limits().max_video_bytes == 500 * 1024 * 1024


@pytest.mark.parametrize(
    ("declared", "data"),
    [
        ("text/html", HTML),
        ("application/pdf", HTML),  # claims pdf, is html
        ("image/svg+xml", b"<svg xmlns='http://www.w3.org/2000/svg'/>"),
        ("application/zip", b"PK\x03\x04" + b"\x00" * 20),
        ("application/octet-stream", PDF),
        ("application/x-sh", b"#!/bin/sh\nid\n"),
    ],
)
def test_a_type_outside_the_allow_list_is_rejected(
    world: World, declared: str, data: bytes
) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(UploadRejectedError) as err:
        upload(world, ALICE, eid, data, declared=declared)
    assert err.value.code in ("type_not_allowed", "type_mismatch")
    assert world.service.assets(ALICE, eid) == () and blobs(world) == [] and staged(world) == []


@pytest.mark.parametrize(
    ("declared", "data"),
    [
        ("application/pdf", PNG),  # claims pdf, is png
        ("image/png", PDF),
        ("text/plain", PDF),
        ("image/png", b"just text, claiming to be a png\n"),
    ],
)
def test_content_that_does_not_match_the_declared_type_is_rejected(
    world: World, declared: str, data: bytes
) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(UploadRejectedError) as err:
        upload(world, ALICE, eid, data, declared=declared)
    assert err.value.code == "type_mismatch"
    assert blobs(world) == [] and staged(world) == []


def test_the_file_name_does_not_decide_the_type(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(UploadRejectedError):
        upload(world, ALICE, eid, HTML, name="harmless.pdf", declared="application/pdf")
    asset = upload(world, ALICE, eid, PDF, name="payload.html", declared="application/pdf")
    assert asset.media_type == "application/pdf"


def test_a_video_must_be_a_video_and_an_attachment_must_not_be(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(UploadRejectedError):
        upload(world, ALICE, eid, PDF, kind="video", declared="application/pdf")
    with pytest.raises(UploadRejectedError):
        upload(world, ALICE, eid, MP4, kind="attachment", declared="video/mp4")
    assert world.service.assets(ALICE, eid) == ()


def test_a_chunk_must_continue_the_upload_and_an_incomplete_upload_cannot_finish(
    world: World,
) -> None:
    eid = world.publish(ALICE).entry.id
    up = world.service.begin_upload(
        ALICE, eid, kind="attachment", name="a.pdf", declared_type="application/pdf", size=len(PDF)
    )
    world.service.append_chunk(ALICE, up.id, 0, PDF[:10])
    for offset in (0, 5, 11):
        with pytest.raises(EntryVersionConflictError) as err:
            world.service.append_chunk(ALICE, up.id, offset, PDF[10:12])
        assert err.value.details == {"received": 10}
    with pytest.raises(UploadRejectedError) as early:
        world.service.complete_upload(ALICE, up.id)
    assert early.value.code == "upload_incomplete"
    with pytest.raises(UploadRejectedError):
        world.service.append_chunk(ALICE, up.id, 10, b"")
    world.service.append_chunk(ALICE, up.id, 10, PDF[10:])
    assert world.service.complete_upload(ALICE, up.id).size == len(PDF)


def test_only_the_uploader_with_the_edit_right_can_continue_an_upload(world: World) -> None:
    from cyberrange.domain import PolicyDeniedError

    eid = world.publish(
        ALICE, sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.EDIT)
    ).entry.id
    up = world.service.begin_upload(
        ALICE, eid, kind="attachment", name="a.pdf", declared_type="application/pdf", size=len(PDF)
    )
    with pytest.raises(Exception, match="not found"):
        world.service.append_chunk(BOB, up.id, 0, PDF)  # another user's upload: one 404
    world.service.set_sharing(ALICE, eid, EntrySharing(audience=EntryAudience.PRIVATE))
    with pytest.raises(PolicyDeniedError):
        world.service.begin_upload(
            VEE, eid, kind="attachment", name="a", declared_type="application/pdf", size=3
        )


def test_a_tampered_blob_is_detected_on_read_and_audited(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    asset = upload(world, ALICE, eid, PDF)
    (blob,) = blobs(world)
    blob.write_bytes(PDF[:-1] + b"!")  # same size, one byte changed
    with pytest.raises(AssetCorruptError) as err:
        world.service.open_asset(ALICE, eid, asset.id)
    assert err.value.code == "asset_corrupt"
    event = [e for e in world.audit.events if e.action == "knowledge.asset.corrupt"][-1]
    assert event.outcome is AuditOutcome.FAILURE and event.details["asset_id"] == asset.id
    blob.write_bytes(PDF)  # restored: served again
    world.service.open_asset(ALICE, eid, asset.id).handle.close()


def test_removing_an_asset_deletes_the_blob_only_when_nothing_references_it(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    first = upload(world, ALICE, eid, PDF, name="one.pdf")
    second = upload(world, ALICE, eid, PDF, name="two.pdf")  # same content, stored once
    assert len(blobs(world)) == 1
    world.service.remove_asset(ALICE, eid, first.id)
    assert len(blobs(world)) == 1
    world.service.open_asset(ALICE, eid, second.id).handle.close()
    world.service.remove_asset(ALICE, eid, second.id)
    assert blobs(world) == [] and world.service.assets(ALICE, eid) == ()
    with pytest.raises(AssetNotFoundError):
        world.service.remove_asset(ALICE, eid, second.id)


def test_an_uploaded_video_becomes_the_demo_video_and_replaces_the_previous_one(
    world: World,
) -> None:
    eid = world.publish(ALICE).entry.id
    first = upload(world, ALICE, eid, MP4, kind="video", declared="video/mp4", name="a.mp4")
    detail = world.service.get(ALICE, eid)
    assert detail.entry.video is not None and detail.entry.video.asset_id == first.id
    other = MP4 + b"\x01"
    second = upload(world, ALICE, eid, other, kind="video", declared="video/mp4", name="b.mp4")
    assert world.service.get(ALICE, eid).entry.video.asset_id == second.id  # type: ignore[union-attr]
    assert [a.id for a in world.service.assets(ALICE, eid)] == [second.id]  # the old one is gone
    assert len(blobs(world)) == 1
    cleared = world.service.clear_video(ALICE, eid)
    assert cleared.entry.video is None and cleared.assets == () and blobs(world) == []


# ------------------------------------------------------------------- the external link


@pytest.mark.parametrize(
    "url", ["https://video.example.org/watch?v=1", "http://example.org:8080/a/b.mp4#t=5"]
)
def test_an_external_link_is_stored_as_text(world: World, url: str) -> None:
    eid = world.publish(ALICE).entry.id
    detail = world.service.set_video_link(ALICE, eid, url)
    assert detail.entry.video is not None
    assert (detail.entry.video.kind, detail.entry.video.url) == ("link", url)
    assert world.service.get(ALICE, eid).entry.video == detail.entry.video


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "data:text/html,<script>1</script>",
        "file:///etc/passwd",
        "ftp://example.org/x",
        "//example.org/x",
        "/relative",
        "https://",
        "https://user:pw@example.org/",
        "https://example.org/a b",
        "https://example.org/\x00",
        "https://example.org:notaport/",
        "https://example.org/" + "a" * 2100,
        "",
    ],
)
def test_an_unsafe_link_is_refused(world: World, url: str) -> None:
    eid = world.publish(ALICE).entry.id
    with pytest.raises(DomainValidationError) as err:
        world.service.set_video_link(ALICE, eid, url)
    assert err.value.code == "video_link_invalid"
    assert not url[:30] or url[:30] not in str(err.value)
    assert world.service.get(ALICE, eid).entry.video is None


def test_the_service_never_fetches_a_link(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket
    import urllib.request

    def refuse(*args: object, **kw: object) -> None:
        raise AssertionError("the server must not open a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    eid = world.publish(ALICE).entry.id
    world.service.set_video_link(ALICE, eid, "https://internal.invalid/169.254.169.254/latest")
    world.service.get(ALICE, eid)
    assert KnowledgeService.validate_link("https://example.org/x") == "https://example.org/x"


# ------------------------------------------------------------------------------ quota


def test_the_tenant_quota_counts_stored_and_in_flight_bytes(tmp_path: Path) -> None:
    w = build(tmp_path, "memory", limits=Limits(tenant_quota_bytes=75))
    eid = w.publish(ALICE).entry.id
    upload(w, ALICE, eid, PDF, name="a.pdf")
    pending = w.service.begin_upload(
        ALICE, eid, kind="attachment", name="b", declared_type="application/pdf", size=len(PDF)
    )
    with pytest.raises(KnowledgeQuotaError) as err:  # the pending upload already holds its share
        w.service.begin_upload(
            ALICE, eid, kind="attachment", name="c", declared_type="application/pdf", size=len(PDF)
        )
    assert err.value.code == "knowledge_quota_exceeded"
    w.service.abort_upload(ALICE, pending.id)  # releases it
    again = w.service.begin_upload(
        ALICE, eid, kind="attachment", name="c", declared_type="application/pdf", size=len(PDF)
    )
    assert again.declared_size == len(PDF)
    w.service.abort_upload(ALICE, again.id)
    # removing an asset frees quota too
    (asset,) = w.service.assets(ALICE, eid)
    w.service.remove_asset(ALICE, eid, asset.id)
    upload(w, ALICE, eid, PDF, name="d.pdf")
    upload(w, ALICE, eid, PNG, declared="image/png", name="e.png")


def test_the_quota_is_per_tenant(tmp_path: Path) -> None:
    from .conftest import ADMIN, ZED

    w = build(tmp_path, "memory", limits=Limits(tenant_quota_bytes=len(PDF)))
    eid = w.publish(ALICE).entry.id
    upload(w, ALICE, eid, PDF)
    with pytest.raises(KnowledgeQuotaError):
        upload(w, ALICE, eid, PNG, declared="image/png")
    assert ADMIN.tenant != ZED.tenant  # another tenant's entries draw on their own quota
    assert w.store.tenant_bytes("globex") == 0


def test_every_upload_step_is_audited_and_a_rejection_leaves_a_reason(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    upload(world, ALICE, eid, PDF)
    with pytest.raises(UploadRejectedError):
        upload(world, ALICE, eid, PNG, declared="application/pdf")
    actions = world.actions("knowledge.upload")
    assert actions[:2] == ["knowledge.upload.begin", "knowledge.upload.complete"]
    rejected = [e for e in world.audit.events if e.action == "knowledge.upload.reject"]
    assert rejected and rejected[-1].details == {"reason": "type_mismatch"}
