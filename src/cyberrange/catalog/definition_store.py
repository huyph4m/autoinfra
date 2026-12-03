"""Durable state of the node definition registry: records, blobs and the store protocol.

A :class:`DefinitionRecord` is one registered version of a definition: the manifest (with its
current status), the package digest, the file inventory (path, size, digest), who authored,
submitted, approved and deprecated it, and who may see it. File *content* lives in a blob
store keyed by digest (in memory, or on the filesystem for the sqlite store); a read always
re-hashes the bytes, so a tampered blob is a ``DefinitionIntegrityError``, never content.

Both stores enforce the immutability rules themselves, not only the service above them:

* a record's identity, manifest content, package digest and file inventory never change;
  only the status fields move, and only along draft -> in_review -> approved -> deprecated;
* nothing is ever deleted;
* a ``(scope, definition id, version)`` exists once. ``scope`` is the owning tenant, or
  the platform scope (``None``) for built-in definitions.

The sqlite store also carries triggers that abort an ``UPDATE`` of the immutable columns and
every ``DELETE``, so direct SQL cannot rewrite a version either.
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Protocol, runtime_checkable

from pydantic import Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.catalog.errors import (
    DefinitionIntegrityError,
    DefinitionNotFoundError,
    DefinitionStateError,
    DefinitionVersionConflictError,
)
from cyberrange.domain import (
    ContentHash,
    DefinitionStatus,
    DomainModel,
    DomainValidationError,
    Name,
    NodeDefinition,
    NodeDefinitionId,
    Text,
    UtcDatetime,
    Visibility,
    hash_bytes,
)

RecordId = NodeDefinitionId
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")

_ORDER = {
    DefinitionStatus.DRAFT: 0,
    DefinitionStatus.IN_REVIEW: 1,
    DefinitionStatus.APPROVED: 2,
    DefinitionStatus.DEPRECATED: 3,
}


class FileEntry(DomainModel):
    """One file of a stored package (content is in the blob store)."""

    path: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    size: int = Field(ge=0)
    digest: ContentHash


class DefinitionRecord(DomainModel):
    """One registered, immutable-content version of a node definition."""

    id: RecordId
    tenant: Name | None
    """Owning tenant; ``None`` is the platform scope (built-in definitions)."""
    manifest: NodeDefinition
    package_digest: ContentHash
    files: tuple[FileEntry, ...] = ()
    visibility: Visibility = Visibility.TENANT
    shared_with: tuple[Name, ...] = ()
    author: Name
    created_at: UtcDatetime
    updated_at: UtcDatetime
    submitted_by: Name | None = None
    submitted_at: UtcDatetime | None = None
    approved_by: Name | None = None
    approved_at: UtcDatetime | None = None
    deprecated_by: Name | None = None
    deprecated_at: UtcDatetime | None = None
    deprecation_reason: Text = ""

    @field_validator("files")
    @classmethod
    def _sorted(cls, files: tuple[FileEntry, ...]) -> tuple[FileEntry, ...]:
        paths = [f.path for f in files]
        if len(set(paths)) != len(paths):
            raise PydanticCustomError("duplicate_file", "duplicate file path")
        return tuple(sorted(files, key=lambda f: f.path))

    @field_validator("shared_with")
    @classmethod
    def _shared(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(names)))

    @model_validator(mode="after")
    def _consistent(self) -> DefinitionRecord:
        if self.visibility is Visibility.PLATFORM and self.tenant is not None:
            raise PydanticCustomError(
                "platform_visibility_scope", "only platform-scope definitions are platform-visible"
            )
        if self.visibility is not Visibility.SHARED and self.shared_with:
            raise PydanticCustomError(
                "shared_with_unexpected", "shared_with applies to shared visibility only"
            )
        if _ORDER[self.status] >= _ORDER[DefinitionStatus.IN_REVIEW] and self.submitted_by is None:
            raise PydanticCustomError(
                "review_unrecorded", "a reviewed version records its submitter"
            )
        approved = _ORDER[self.status] >= _ORDER[DefinitionStatus.APPROVED]
        if approved and (
            self.approved_by is None or self.approved_by in {self.author, self.submitted_by}
        ):
            raise PydanticCustomError(
                "approval_invalid",
                "an approved version needs an approver other than its author",
            )
        if self.status is DefinitionStatus.DEPRECATED and self.deprecated_by is None:
            raise PydanticCustomError("deprecation_unrecorded", "a deprecation records who made it")
        return self

    @property
    def status(self) -> DefinitionStatus:
        return self.manifest.status

    @property
    def definition_id(self) -> str:
        return self.manifest.id

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def scope(self) -> str:
        return self.tenant or ""

    def visible_to(self, tenant: str | None, identity: str | None) -> bool:
        """Whether a caller of ``tenant`` acting as ``identity`` may see this record.

        The platform scope is visible to everyone; any other record only inside its tenant,
        then by visibility: ``tenant`` to every member, ``shared`` to the author and the
        listed identities, ``private`` to the author. Unknown combinations are not visible.
        """
        if self.visibility is Visibility.PLATFORM:
            return True
        if tenant is None or self.tenant != tenant:
            return False
        if self.visibility is Visibility.TENANT:
            return True
        if identity is None:
            return False
        if self.visibility is Visibility.SHARED:
            return identity == self.author or identity in self.shared_with
        return identity == self.author


def check_transition(old: DefinitionStatus, new: DefinitionStatus) -> None:
    """Only the forward step to the next state is allowed (no skipping, no going back)."""
    if _ORDER[new] != _ORDER[old] + 1:
        raise DefinitionStateError(
            f"a {old.value} definition cannot become {new.value}",
            details={"from": old.value, "to": new.value},
        )


_IMMUTABLE_FIELDS = (
    "id",
    "tenant",
    "package_digest",
    "files",
    "visibility",
    "shared_with",
    "author",
    "created_at",
)


def check_update(stored: DefinitionRecord, new: DefinitionRecord) -> None:
    """Shared rule of both stores: only status and its bookkeeping may change."""
    for name in _IMMUTABLE_FIELDS:
        if getattr(stored, name) != getattr(new, name):
            raise DefinitionVersionConflictError(
                f"definition {stored.id}: {name} cannot change",
                details={"definition_id": stored.id, "field": name},
            )
    if stored.manifest.to_data() | {"status": None} != new.manifest.to_data() | {"status": None}:
        raise DefinitionVersionConflictError(
            f"definition {stored.id}: the manifest cannot change",
            details={"definition_id": stored.id, "field": "manifest"},
        )
    if new.status is not stored.status:
        check_transition(stored.status, new.status)


# ------------------------------------------------------------------------- blobs


@runtime_checkable
class BlobStore(Protocol):
    """Content-addressed file storage."""

    def put(self, data: bytes) -> str:
        """Store ``data``; returns its ``sha256:`` digest (idempotent)."""
        ...

    def get(self, digest: str) -> bytes:
        """The content for ``digest``, re-hashed; a mismatch raises ``DefinitionIntegrityError``
        and a missing blob raises ``DefinitionNotFoundError``."""
        ...


def _check_digest(digest: str) -> str:
    if not _DIGEST.match(digest):
        raise DefinitionIntegrityError("malformed blob digest", details={})
    return digest


class InMemoryBlobStore:
    def __init__(self) -> None:
        self._blobs: dict[str, bytes] = {}
        self._lock = threading.RLock()

    def put(self, data: bytes) -> str:
        digest = hash_bytes(data)
        with self._lock:
            self._blobs.setdefault(digest, bytes(data))
        return digest

    def get(self, digest: str) -> bytes:
        _check_digest(digest)
        with self._lock:
            data = self._blobs.get(digest)
        if data is None:
            raise DefinitionNotFoundError("package content is missing")
        if hash_bytes(data) != digest:
            raise DefinitionIntegrityError("package content does not match its digest")
        return data

    def tamper(self, digest: str, data: bytes) -> None:
        """Test hook: replace stored bytes without updating the key."""
        with self._lock:
            self._blobs[digest] = data


class FilesystemBlobStore:
    """Blobs as files named by digest under ``root``; written atomically, read re-hashed."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, digest: str) -> Path:
        hexpart = _check_digest(digest).split(":", 1)[1]
        return self._root / hexpart[:2] / hexpart

    def put(self, data: bytes) -> str:
        digest = hash_bytes(data)
        path = self._path(digest)
        if path.exists():
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        with open(temp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
        return digest

    def get(self, digest: str) -> bytes:
        path = self._path(digest)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise DefinitionNotFoundError("package content is missing") from None
        if hash_bytes(data) != digest:
            raise DefinitionIntegrityError("package content does not match its digest")
        return data


# ------------------------------------------------------------------------- store


@runtime_checkable
class DefinitionStore(Protocol):
    """Persistence for definition records and their package content."""

    def add(self, record: DefinitionRecord, files: Mapping[str, bytes]) -> None:
        """Insert a new draft with its files. The record's file inventory must match
        ``files``. An existing ``(scope, id, version)`` raises
        ``DefinitionVersionConflictError``."""
        ...

    def get(self, record_id: str) -> DefinitionRecord:
        """The record or ``DefinitionNotFoundError``. No tenant scoping: callers scope."""
        ...

    def find(self, tenant: str | None, definition_id: str, version: str) -> DefinitionRecord | None:
        """The record at that scope, id and version, or ``None`` when there is none (an
        absence query, not a failure)."""
        ...

    def list(self) -> tuple[DefinitionRecord, ...]:
        """Every record, ordered by scope, definition id, version, then record id."""
        ...

    def update(self, record: DefinitionRecord) -> None:
        """Move a record along its lifecycle; anything but status bookkeeping is refused."""
        ...

    def read_file(self, record_id: str, path: str) -> bytes:
        """One file's content, verified against the recorded digest."""
        ...

    def read_files(self, record_id: str) -> dict[str, bytes]:
        """All files of the record, verified."""
        ...


def _version_key(version: str) -> tuple[tuple[int, ...], str]:
    core = version.split("-", 1)[0].split("+", 1)[0]
    nums = tuple(int(p) if p.isdigit() else 0 for p in core.split("."))
    return nums, version


def sort_key(record: DefinitionRecord) -> tuple[str, str, tuple[int, ...], str, str]:
    nums, text = _version_key(record.version)
    return (record.scope, record.definition_id, nums, text, record.id)


def _check_inventory(record: DefinitionRecord, files: Mapping[str, bytes]) -> None:
    inventory = {f.path: (f.size, f.digest) for f in record.files}
    actual = {p: (len(d), hash_bytes(d)) for p, d in files.items()}
    if inventory != actual:
        raise DefinitionIntegrityError(
            "the record's file inventory does not match the files",
            details={"definition_id": record.id},
        )


def _conflict(record: DefinitionRecord) -> DefinitionVersionConflictError:
    return DefinitionVersionConflictError(
        f"definition {record.definition_id!r} version {record.version!r} already exists",
        details={"definition_id": record.definition_id, "version": record.version},
    )


def _missing(record_id: str) -> DefinitionNotFoundError:
    return DefinitionNotFoundError("definition not found", details={})


def _entry(record: DefinitionRecord, path: str) -> FileEntry:
    for entry in record.files:
        if entry.path == path:
            return entry
    raise DefinitionNotFoundError("file not found", details={})


class InMemoryDefinitionStore:
    def __init__(self, blobs: BlobStore | None = None) -> None:
        self._blobs: BlobStore = blobs or InMemoryBlobStore()
        self._records: dict[str, DefinitionRecord] = {}
        self._keys: dict[tuple[str, str, str], str] = {}
        self._lock = threading.RLock()

    def add(self, record: DefinitionRecord, files: Mapping[str, bytes]) -> None:
        _check_inventory(record, files)
        key = (record.scope, record.definition_id, record.version)
        with self._lock:
            if record.id in self._records or key in self._keys:
                raise _conflict(record)
            for data in files.values():
                self._blobs.put(data)
            self._records[record.id] = record
            self._keys[key] = record.id

    def get(self, record_id: str) -> DefinitionRecord:
        with self._lock:
            record = self._records.get(record_id)
        if record is None:
            raise _missing(record_id)
        return record

    def find(self, tenant: str | None, definition_id: str, version: str) -> DefinitionRecord | None:
        with self._lock:
            record_id = self._keys.get((tenant or "", definition_id, version))
            return None if record_id is None else self._records[record_id]

    def list(self) -> tuple[DefinitionRecord, ...]:
        with self._lock:
            return tuple(sorted(self._records.values(), key=sort_key))

    def update(self, record: DefinitionRecord) -> None:
        with self._lock:
            check_update(self.get(record.id), record)
            self._records[record.id] = record

    def read_file(self, record_id: str, path: str) -> bytes:
        entry = _entry(self.get(record_id), path)
        data = self._blobs.get(entry.digest)
        if len(data) != entry.size:
            raise DefinitionIntegrityError("package content does not match its record")
        return data

    def read_files(self, record_id: str) -> dict[str, bytes]:
        record = self.get(record_id)
        return {f.path: self.read_file(record_id, f.path) for f in record.files}


_SCHEMA = """
CREATE TABLE IF NOT EXISTS definitions (
    record_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    definition_id TEXT NOT NULL,
    version TEXT NOT NULL,
    status TEXT NOT NULL,
    package_digest TEXT NOT NULL,
    data TEXT NOT NULL,
    UNIQUE (scope, definition_id, version)
);
CREATE TRIGGER IF NOT EXISTS definitions_no_delete BEFORE DELETE ON definitions
BEGIN SELECT RAISE(ABORT, 'definitions are never deleted'); END;
CREATE TRIGGER IF NOT EXISTS definitions_identity BEFORE UPDATE ON definitions
WHEN OLD.record_id != NEW.record_id OR OLD.scope != NEW.scope
  OR OLD.definition_id != NEW.definition_id OR OLD.version != NEW.version
  OR OLD.package_digest != NEW.package_digest
BEGIN SELECT RAISE(ABORT, 'a definition version is immutable'); END;
CREATE TRIGGER IF NOT EXISTS definitions_forward_only BEFORE UPDATE ON definitions
WHEN OLD.status != NEW.status AND NOT (
     (OLD.status = 'draft' AND NEW.status = 'in_review')
  OR (OLD.status = 'in_review' AND NEW.status = 'approved')
  OR (OLD.status = 'approved' AND NEW.status = 'deprecated'))
BEGIN SELECT RAISE(ABORT, 'a definition only moves to its next state'); END;
"""


class SqliteDefinitionStore:
    """Records in sqlite (stdlib), file content in a filesystem blob store."""

    def __init__(self, path: str | Path, blob_dir: str | Path) -> None:
        self._blobs = FilesystemBlobStore(blob_dir)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _load(row: tuple[str, str, str, str, str, str, str]) -> DefinitionRecord:
        """Parse a row and cross-check every indexed column against the record in ``data``;
        any disagreement (or a record that no longer validates, e.g. approved without a
        distinct approver) is a ``DefinitionIntegrityError``: the row is never used."""
        record_id, scope, definition_id, version, status, digest, data = row
        try:
            record = DefinitionRecord.from_json(data)
        except DomainValidationError:
            raise DefinitionIntegrityError("a stored definition is not valid") from None
        indexed = (
            record.id,
            record.scope,
            record.definition_id,
            record.version,
            record.status.value,
            record.package_digest,
        )
        if indexed != (record_id, scope, definition_id, version, status, digest):
            raise DefinitionIntegrityError("a stored definition does not match its index")
        return record

    _COLUMNS = "record_id, scope, definition_id, version, status, package_digest, data"

    def add(self, record: DefinitionRecord, files: Mapping[str, bytes]) -> None:
        _check_inventory(record, files)
        with self._lock:
            for data in files.values():
                self._blobs.put(data)
            try:
                self._db.execute(
                    "INSERT INTO definitions VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        record.id,
                        record.scope,
                        record.definition_id,
                        record.version,
                        record.status.value,
                        record.package_digest,
                        record.to_json(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise _conflict(record) from None

    def get(self, record_id: str) -> DefinitionRecord:
        with self._lock:
            row = self._db.execute(
                f"SELECT {self._COLUMNS} FROM definitions WHERE record_id = ?", (record_id,)
            ).fetchone()
        if row is None:
            raise _missing(record_id)
        return self._load(row)

    def find(self, tenant: str | None, definition_id: str, version: str) -> DefinitionRecord | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {self._COLUMNS} FROM definitions "
                "WHERE scope = ? AND definition_id = ? AND version = ?",
                (tenant or "", definition_id, version),
            ).fetchone()
        return None if row is None else self._load(row)

    def list(self) -> tuple[DefinitionRecord, ...]:
        with self._lock:
            rows = self._db.execute(f"SELECT {self._COLUMNS} FROM definitions").fetchall()
        return tuple(sorted((self._load(r) for r in rows), key=sort_key))

    def update(self, record: DefinitionRecord) -> None:
        with self._lock:
            check_update(self.get(record.id), record)
            self._db.execute(
                "UPDATE definitions SET status = ?, data = ? WHERE record_id = ?",
                (record.status.value, record.to_json(), record.id),
            )

    def read_file(self, record_id: str, path: str) -> bytes:
        entry = _entry(self.get(record_id), path)
        data = self._blobs.get(entry.digest)
        if len(data) != entry.size:
            raise DefinitionIntegrityError("package content does not match its record")
        return data

    def read_files(self, record_id: str) -> dict[str, bytes]:
        record = self.get(record_id)
        return {f.path: self.read_file(record_id, f.path) for f in record.files}
