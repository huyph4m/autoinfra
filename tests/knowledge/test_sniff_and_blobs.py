"""T55 acceptance 5 (content half): sniffing, checksum on write, tamper detection on read."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from cyberrange.knowledge import (
    AssetCorruptError,
    AssetNotFoundError,
    FilesystemBlobStore,
    read_range,
    sniff,
)
from cyberrange.knowledge.sniff import check_declared

from .conftest import HTML, MP4, PDF, PNG


@pytest.mark.parametrize(
    ("data", "kind"),
    [
        (MP4, "video/mp4"),
        (b"\x1a\x45\xdf\xa3\x9fB\x86\x81\x01B\xf7\x81\x01B\x82\x84webm", "video/webm"),
        (b"OggS\x00\x02" + b"\x00" * 20, "video/ogg"),
        (PDF, "application/pdf"),
        (PNG, "image/png"),
        (b"\xff\xd8\xff\xe0" + b"\x00" * 10, "image/jpeg"),
        (b"GIF89a" + b"\x00" * 10, "image/gif"),
        ("hello, wörld\nline two\n".encode(), "text/plain"),
    ],
)
def test_allowed_types_are_recognised_by_content(data: bytes, kind: str) -> None:
    assert sniff(data) == kind


@pytest.mark.parametrize(
    "data",
    [
        HTML,
        b"<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>",
        b"  <SCRIPT>alert(1)</SCRIPT>",
        b"<?xml version='1.0'?><x/>",
        b"PK\x03\x04" + b"\x00" * 20,  # zip
        b"MZ\x90\x00" + b"\x00" * 20,  # executable
        b"\x7fELF" + b"\x00" * 20,
        b"#!/bin/sh\nid\x00",
        b"\xff\xfe\x00\x01" * 8,
        b"",
    ],
)
def test_everything_else_is_refused(data: bytes) -> None:
    assert sniff(data) is None


def test_the_declared_type_must_agree_with_the_bytes() -> None:
    assert check_declared("application/pdf", "application/pdf")
    assert check_declared("application/pdf; charset=binary", "application/pdf")
    assert not check_declared("video/mp4", "image/png")
    assert not check_declared("application/pdf", "text/plain")
    assert check_declared("text/markdown", "text/plain")
    assert not check_declared("text/html", "text/plain")


def stage(store: FilesystemBlobStore, upload_id: str, data: bytes) -> None:
    store.stage(upload_id).write_bytes(data)


def test_checksum_is_computed_on_write_and_identical_content_is_stored_once(
    tmp_path: Path,
) -> None:
    store = FilesystemBlobStore(tmp_path)
    stage(store, "ast_a", PDF)
    stage(store, "ast_b", PDF)
    digest, size, head = store.commit("ast_a")
    assert digest == "sha256:" + hashlib.sha256(PDF).hexdigest()
    assert (size, head) == (len(PDF), PDF[:4096])
    assert store.commit("ast_b")[0] == digest
    assert len([p for p in (tmp_path / "blobs").rglob("*") if p.is_file()]) == 1
    assert not any((tmp_path / "staging").iterdir())
    with store.open_verified(digest) as handle:
        assert handle.read() == PDF


def test_a_tampered_blob_is_detected_on_read_and_never_served(tmp_path: Path) -> None:
    store = FilesystemBlobStore(tmp_path)
    stage(store, "ast_a", PDF)
    digest = store.commit("ast_a")[0]
    blob = next(p for p in (tmp_path / "blobs").rglob("*") if p.is_file())
    blob.write_bytes(PDF[:-1] + b"X")  # same size, different content
    with pytest.raises(AssetCorruptError):
        store.open_verified(digest)
    blob.write_bytes(PDF + b"more")
    with pytest.raises(AssetCorruptError):
        store.open_verified(digest)
    blob.unlink()
    with pytest.raises(AssetNotFoundError):
        store.open_verified(digest)


def test_names_come_from_validated_digests_and_ids_only(tmp_path: Path) -> None:
    store = FilesystemBlobStore(tmp_path)
    for bad in ("sha256:../../etc/passwd", "sha256:" + "z" * 64, "md5:" + "0" * 32, "../x"):
        with pytest.raises(AssetNotFoundError):
            store.open_verified(bad)
        with pytest.raises(AssetNotFoundError):
            store.delete(bad)
    for bad in ("../escape", "ast_/../x", "a/b"):
        with pytest.raises(AssetNotFoundError):
            store.stage(bad)


def test_range_reader_streams_the_requested_bytes_and_closes(tmp_path: Path) -> None:
    store = FilesystemBlobStore(tmp_path)
    data = bytes(range(256)) * 10
    stage(store, "ast_a", data)
    handle = store.open_verified(store.commit("ast_a")[0])
    assert b"".join(read_range(handle, 10, 19)) == data[10:20]
    assert handle.closed
