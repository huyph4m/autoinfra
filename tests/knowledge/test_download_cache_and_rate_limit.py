"""T55 review carry (b): verified-blob marker for range reads and per-user download limit."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from cyberrange.knowledge import FilesystemBlobStore, Limits
from cyberrange.knowledge.errors import AssetCorruptError, DownloadRateLimitedError

from .conftest import ALICE, BOB, PDF, World, build, upload

BIG = b"%PDF-1.7\n" + bytes(range(256)) * 4096  # 1 MiB of structured data


def _stage_commit(store: FilesystemBlobStore, data: bytes) -> str:
    store.stage("ast_a").write_bytes(data)
    return store.commit("ast_a")[0]


def _blob(root: Path) -> Path:
    return next(p for p in (root / "blobs").rglob("*") if p.is_file())


def test_repeated_opens_verify_the_whole_blob_only_once(tmp_path: Path) -> None:
    store = FilesystemBlobStore(tmp_path)
    digest = _stage_commit(store, BIG)
    for _ in range(5):
        with store.open_verified(digest) as handle:
            assert handle.read(16) == BIG[:16]
    assert store.full_verifications == 1


def test_repeated_opens_do_not_read_the_file_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilesystemBlobStore(tmp_path)
    digest = _stage_commit(store, BIG)
    store.open_verified(digest).close()
    hashed: list[int] = []
    real = hashlib.sha256

    def counting(*args: object, **kwargs: object) -> object:
        hashed.append(1)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr("cyberrange.knowledge.blobs.hashlib.sha256", counting)
    for _ in range(3):
        store.open_verified(digest).close()
    assert hashed == []


@pytest.mark.parametrize("how", ["content", "size", "replaced", "mtime_restored"])
def test_a_tampered_blob_is_still_detected_after_it_was_verified(tmp_path: Path, how: str) -> None:
    store = FilesystemBlobStore(tmp_path)
    digest = _stage_commit(store, BIG)
    store.open_verified(digest).close()  # marker established
    blob = _blob(tmp_path)
    before = blob.stat()
    if how == "content":
        blob.write_bytes(BIG[:-1] + b"X")
    elif how == "size":
        blob.write_bytes(BIG + b"more")
    elif how == "replaced":
        other = blob.with_name("other")
        other.write_bytes(BIG[:-1] + b"X")
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        os.replace(other, blob)
    else:
        blob.write_bytes(BIG[:-1] + b"X")
        os.utime(blob, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(AssetCorruptError):
        store.open_verified(digest)
    with pytest.raises(AssetCorruptError):  # and it stays refused
        store.open_verified(digest)


def test_service_range_reads_hit_the_marker_and_tampering_is_audited(world: World) -> None:
    eid = world.publish(ALICE).entry.id
    asset = upload(world, ALICE, eid, PDF)
    for _ in range(4):
        world.service.open_asset(ALICE, eid, asset.id).handle.close()
    blobs = world.service._blobs
    assert blobs.full_verifications == 1  # type: ignore[attr-defined]
    (blob,) = [p for p in (world.root / "kc" / "blobs").rglob("*") if p.is_file()]
    blob.write_bytes(PDF[:-1] + b"!")
    with pytest.raises(AssetCorruptError):
        world.service.open_asset(ALICE, eid, asset.id)


def _limited(tmp_path: Path, cap: int, window: int = 60) -> World:
    return build(
        tmp_path,
        "memory",
        limits=Limits(max_downloads_per_user=cap, download_window_seconds=window),
    )


def test_download_rate_limit_is_per_user_and_resets_with_the_clock(tmp_path: Path) -> None:
    world = _limited(tmp_path, 3)
    eid = world.publish(ALICE).entry.id
    asset = upload(world, ALICE, eid, PDF)
    for _ in range(3):
        world.service.open_asset(ALICE, eid, asset.id).handle.close()
    with pytest.raises(DownloadRateLimitedError) as err:
        world.service.open_asset(ALICE, eid, asset.id)
    assert err.value.code == "download_rate_limited"
    assert err.value.details["retry_after_seconds"] >= 1
    world.clock.advance(30)
    with pytest.raises(DownloadRateLimitedError):
        world.service.open_asset(ALICE, eid, asset.id)
    world.clock.advance(31)  # the window has passed: allowed again
    world.service.open_asset(ALICE, eid, asset.id).handle.close()


def test_one_users_downloads_do_not_consume_anothers_allowance(tmp_path: Path) -> None:
    world = _limited(tmp_path, 1)
    eid = world.publish(ALICE).entry.id
    asset = upload(world, ALICE, eid, PDF)
    world.service.open_asset(ALICE, eid, asset.id).handle.close()
    with pytest.raises(DownloadRateLimitedError):
        world.service.open_asset(ALICE, eid, asset.id)
    world.service.open_asset(BOB, eid, asset.id).handle.close()  # bob's own allowance
