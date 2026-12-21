"""Content-addressed blob storage on the filesystem (task T55).

A blob's name is the SHA-256 of its bytes, so identical content is stored once and any change
to a stored blob is detectable. The digest is computed while the bytes are written (checksum on
write) and recomputed in full when a blob is opened for serving and no verified marker covers
it (verify on read): a blob that no longer matches its name is :class:`AssetCorruptError` and is
never served.

A successful full verification leaves an in-process *verified marker* keyed on the digest and the
open file's ``(size, mtime_ns, ctime_ns, inode, device)``. Later opens (every HTTP range request
is one) stat the already-open handle and skip the O(size) re-hash only when every field still
matches; any change to the content, size, timestamps or inode (replaced file) misses the marker
and forces a full re-hash, so tampering is still detected. ``ctime`` cannot be set by a user
process, so restoring ``mtime`` after an edit does not hide it. Markers are never persisted: a
restart verifies each blob once more.

Layout under the configured root: ``blobs/<2 hex>/<64 hex>`` for content and ``staging/<id>``
for uploads in progress. Names are derived from validated digests and IDs only, never from a
client-supplied name. Writes go to a temporary file in ``staging`` and are renamed into place
(atomic on one filesystem), so a crash never leaves a partial blob under a digest name.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO, Protocol, runtime_checkable

from cyberrange.knowledge.errors import AssetCorruptError, AssetNotFoundError

_HEX = re.compile(r"^[0-9a-f]{64}$")
_STAGING_ID = re.compile(r"^[a-z]{2,6}_[A-Za-z0-9]{1,64}$")
CHUNK = 1024 * 1024


def digest_of(hex_digest: str) -> str:
    return f"sha256:{hex_digest}"


def _hex(digest: str) -> str:
    prefix, _, value = digest.partition(":")
    if prefix != "sha256" or not _HEX.match(value):
        raise AssetNotFoundError("asset not found", details={})
    return value


@runtime_checkable
class BlobStore(Protocol):
    def stage(self, upload_id: str) -> Path:
        """The staging file of an upload (created empty when absent)."""
        ...

    def discard_stage(self, upload_id: str) -> None: ...

    def commit(self, upload_id: str) -> tuple[str, int, bytes]:
        """Move a complete staged upload into the store: ``(digest, size, head)`` where
        ``head`` is the first bytes (for sniffing). The digest is computed from the staged
        bytes as they are read here, never taken from the client."""
        ...

    def head(self, upload_id: str, size: int) -> bytes:
        """The first ``size`` bytes of a staged upload."""
        ...

    def open_verified(self, digest: str) -> BinaryIO:
        """An open blob after its checksum was verified in full (``AssetCorruptError`` when it
        does not match, ``AssetNotFoundError`` when absent)."""
        ...

    def delete(self, digest: str) -> None:
        """Remove a blob nothing references any more (absent is not an error)."""
        ...


class FilesystemBlobStore:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._blobs = self._root / "blobs"
        self._staging = self._root / "staging"
        self._blobs.mkdir(parents=True, exist_ok=True)
        self._staging.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._verified: dict[str, tuple[int, int, int, int, int]] = {}
        self._verified_lock = threading.Lock()
        self.full_verifications = 0  # full-content hash verifications (observability, tests)

    @staticmethod
    def _fingerprint(handle: BinaryIO) -> tuple[int, int, int, int, int]:
        st = os.fstat(handle.fileno())
        return (st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino, st.st_dev)

    def _path(self, hex_digest: str) -> Path:
        return self._blobs / hex_digest[:2] / hex_digest

    def _stage_path(self, upload_id: str) -> Path:
        if not _STAGING_ID.match(upload_id):
            raise AssetNotFoundError("asset not found", details={})
        return self._staging / upload_id

    def stage(self, upload_id: str) -> Path:
        path = self._stage_path(upload_id)
        path.touch(exist_ok=True)
        return path

    def discard_stage(self, upload_id: str) -> None:
        self._stage_path(upload_id).unlink(missing_ok=True)

    def head(self, upload_id: str, size: int) -> bytes:
        with self._stage_path(upload_id).open("rb") as handle:
            return handle.read(size)

    def commit(self, upload_id: str) -> tuple[str, int, bytes]:
        staged = self._stage_path(upload_id)
        hasher = hashlib.sha256()
        size = 0
        head = b""
        with staged.open("rb") as handle:
            while chunk := handle.read(CHUNK):
                if not head:
                    head = chunk[:4096]
                hasher.update(chunk)
                size += len(chunk)
        hex_digest = hasher.hexdigest()
        target = self._path(hex_digest)
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                staged.unlink(missing_ok=True)  # identical content is stored once
            else:
                os.replace(staged, target)
                target.chmod(0o640)
        return digest_of(hex_digest), size, head

    def open_verified(self, digest: str) -> BinaryIO:
        hex_digest = _hex(digest)
        path = self._path(hex_digest)
        try:
            handle = path.open("rb")
        except FileNotFoundError:
            raise AssetNotFoundError("asset not found", details={}) from None
        try:
            fingerprint = self._fingerprint(handle)
            with self._verified_lock:
                known = self._verified.get(hex_digest)
            if known == fingerprint:
                return handle  # unchanged since it was verified in full
            hasher = hashlib.sha256()
            self.full_verifications += 1
            for chunk in iter(lambda: handle.read(CHUNK), b""):
                hasher.update(chunk)
            if hasher.hexdigest() != hex_digest or self._fingerprint(handle) != fingerprint:
                with self._verified_lock:
                    self._verified.pop(hex_digest, None)
                raise AssetCorruptError(
                    "the stored content no longer matches its checksum", details={}
                )
            with self._verified_lock:
                self._verified[hex_digest] = fingerprint
            handle.seek(0)  # the same open file is served, so what is read is what was hashed
        except BaseException:
            handle.close()
            raise
        return handle

    def delete(self, digest: str) -> None:
        hex_digest = _hex(digest)
        with self._verified_lock:
            self._verified.pop(hex_digest, None)
        self._path(hex_digest).unlink(missing_ok=True)


def read_range(handle: BinaryIO, start: int, end: int) -> Iterator[bytes]:
    """Stream ``handle[start:end+1]`` in chunks and close the handle when done."""
    try:
        handle.seek(start)
        remaining = end - start + 1
        while remaining > 0:
            chunk = handle.read(min(CHUNK, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        handle.close()
