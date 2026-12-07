"""Persistence protocols and in-memory / sqlite stores for virtualization platforms (task T75).

Defines two store protocols verified by parametrized test suites:
* :class:`VirtualizationPlatformStore` — registry of monitored virtualization platforms with
  optimistic concurrency (``expected_revision``) and uniqueness on ``linked_site`` (for
  ``inventory_site`` records) and ``connection_id`` (for monitor-only ``connection`` records).
* :class:`PlatformSnapshotStore` — latest
  :class:`~cyberrange.virtualization.models.PlatformSnapshotRecord` per platform, with clean
  deletion when a platform is removed.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    InvariantViolationError,
    load_json,
)
from cyberrange.virtualization.errors import (
    PlatformNotFoundError,
    PlatformRevisionConflictError,
)
from cyberrange.virtualization.models import (
    PlatformSnapshotRecord,
    PlatformSource,
    VirtualizationPlatform,
)

MAX_SNAPSHOT_DOCUMENT_BYTES = 32 * 1024 * 1024


def _platform_sort_key(platform: VirtualizationPlatform) -> tuple[str, str]:
    return (platform.name.lower(), platform.id)


def _not_found() -> PlatformNotFoundError:
    return PlatformNotFoundError("virtualization platform not found", details={})


@runtime_checkable
class VirtualizationPlatformStore(Protocol):
    """Durable store of :class:`VirtualizationPlatform` records."""

    def get(self, platform_id: str) -> VirtualizationPlatform:
        """Return the platform or raise :class:`PlatformNotFoundError`."""
        ...

    def find(self, platform_id: str) -> VirtualizationPlatform | None:
        """Return the platform or ``None`` if absent."""
        ...

    def find_by_inventory_site(self, site_name: str) -> VirtualizationPlatform | None:
        """Return the auto-surfaced inventory-site platform for ``site_name``, if present."""
        ...

    def find_by_connection(self, connection_id: str) -> VirtualizationPlatform | None:
        """Return the monitor-only platform registered for ``connection_id``, if present."""
        ...

    def list_all(self) -> tuple[VirtualizationPlatform, ...]:
        """All platforms sorted deterministically by ``(name.lower(), id)``."""
        ...

    def add(self, platform: VirtualizationPlatform) -> VirtualizationPlatform:
        """Insert a platform; duplicate ID, site, or connection raises ``ConflictError``."""
        ...

    def update(
        self,
        platform: VirtualizationPlatform,
        *,
        expected_revision: int | None = None,
    ) -> VirtualizationPlatform:
        """Replace a stored platform, checking ``expected_revision`` when supplied."""
        ...

    def delete(self, platform_id: str) -> None:
        """Remove a platform or raise :class:`PlatformNotFoundError`."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class PlatformSnapshotStore(Protocol):
    """Durable store of the latest :class:`PlatformSnapshotRecord` per platform."""

    def get(self, platform_id: str) -> PlatformSnapshotRecord | None:
        """Return the latest snapshot record for ``platform_id``, or ``None`` before first poll."""
        ...

    def list_all(self) -> tuple[PlatformSnapshotRecord, ...]:
        """All stored latest snapshots sorted by ``platform_id`` (1 store call)."""
        ...

    def put(self, record: PlatformSnapshotRecord) -> None:
        """Insert or replace the latest snapshot for ``record.platform_id``."""
        ...

    def delete(self, platform_id: str) -> None:
        """Delete the stored snapshot for ``platform_id`` (idempotent)."""
        ...

    def close(self) -> None: ...


# -- In-memory implementations --------------------------------------------------------


class InMemoryVirtualizationPlatformStore:
    """Thread-safe in-memory :class:`VirtualizationPlatformStore`."""

    def __init__(self) -> None:
        self._items: dict[str, VirtualizationPlatform] = {}
        self._lock = threading.RLock()

    def get(self, platform_id: str) -> VirtualizationPlatform:
        with self._lock:
            found = self._items.get(platform_id)
        if found is None:
            raise _not_found()
        return found

    def find(self, platform_id: str) -> VirtualizationPlatform | None:
        with self._lock:
            return self._items.get(platform_id)

    def find_by_inventory_site(self, site_name: str) -> VirtualizationPlatform | None:
        with self._lock:
            return next(
                (
                    p
                    for p in self._items.values()
                    if p.source is PlatformSource.INVENTORY_SITE and p.linked_site == site_name
                ),
                None,
            )

    def find_by_connection(self, connection_id: str) -> VirtualizationPlatform | None:
        with self._lock:
            return next(
                (
                    p
                    for p in self._items.values()
                    if p.source is PlatformSource.CONNECTION and p.connection_id == connection_id
                ),
                None,
            )

    def list_all(self) -> tuple[VirtualizationPlatform, ...]:
        with self._lock:
            return tuple(sorted(self._items.values(), key=_platform_sort_key))

    def add(self, platform: VirtualizationPlatform) -> VirtualizationPlatform:
        with self._lock:
            if platform.id in self._items:
                raise ConflictError(
                    f"virtualization platform {platform.id} already exists",
                    code="platform_exists",
                    details={"platform_id": platform.id},
                )
            self._check_uniqueness_locked(platform, ignore_id=None)
            self._items[platform.id] = platform
            return platform

    def update(
        self,
        platform: VirtualizationPlatform,
        *,
        expected_revision: int | None = None,
    ) -> VirtualizationPlatform:
        with self._lock:
            current = self._items.get(platform.id)
            if current is None:
                raise _not_found()
            if expected_revision is not None and current.revision != expected_revision:
                raise PlatformRevisionConflictError(
                    f"virtualization platform is at revision {current.revision}, "
                    f"not {expected_revision}",
                    details={
                        "platform_id": platform.id,
                        "current_revision": current.revision,
                        "expected_revision": expected_revision,
                    },
                )
            if (current.kind, current.source) != (platform.kind, platform.source):
                raise ConflictError(
                    "platform kind and source cannot change",
                    code="platform_identity_changed",
                    details={"platform_id": platform.id},
                )
            self._check_uniqueness_locked(platform, ignore_id=platform.id)
            self._items[platform.id] = platform
            return platform

    def delete(self, platform_id: str) -> None:
        with self._lock:
            if platform_id not in self._items:
                raise _not_found()
            del self._items[platform_id]

    def close(self) -> None:
        return None

    def _check_uniqueness_locked(
        self, candidate: VirtualizationPlatform, *, ignore_id: str | None
    ) -> None:
        for existing in self._items.values():
            if existing.id == ignore_id:
                continue
            if (
                candidate.source is PlatformSource.INVENTORY_SITE
                and existing.source is PlatformSource.INVENTORY_SITE
                and existing.linked_site == candidate.linked_site
            ):
                raise ConflictError(
                    "an inventory-site virtualization platform already exists for this site",
                    code="inventory_site_platform_exists",
                    details={"site": str(candidate.linked_site)},
                )
            if (
                candidate.source is PlatformSource.CONNECTION
                and existing.source is PlatformSource.CONNECTION
                and existing.connection_id == candidate.connection_id
            ):
                raise ConflictError(
                    "a virtualization platform is already registered for this connection",
                    code="platform_connection_in_use",
                    details={
                        "connection_id": str(candidate.connection_id),
                        "platform_id": existing.id,
                    },
                )


class InMemoryPlatformSnapshotStore:
    """Thread-safe in-memory :class:`PlatformSnapshotStore`."""

    def __init__(self) -> None:
        self._records: dict[str, PlatformSnapshotRecord] = {}
        self._lock = threading.RLock()

    def get(self, platform_id: str) -> PlatformSnapshotRecord | None:
        with self._lock:
            return self._records.get(platform_id)

    def list_all(self) -> tuple[PlatformSnapshotRecord, ...]:
        with self._lock:
            return tuple(self._records[k] for k in sorted(self._records))

    def put(self, record: PlatformSnapshotRecord) -> None:
        with self._lock:
            self._records[record.platform_id] = record

    def delete(self, platform_id: str) -> None:
        with self._lock:
            self._records.pop(platform_id, None)

    def close(self) -> None:
        return None


# -- SQLite implementations -----------------------------------------------------------

_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS virtualization_platforms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    connection_id TEXT,
    linked_site TEXT,
    revision INTEGER NOT NULL,
    document TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS virt_platforms_inv_site
    ON virtualization_platforms (linked_site)
    WHERE source = 'inventory_site' AND linked_site IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS virt_platforms_connection
    ON virtualization_platforms (connection_id)
    WHERE source = 'connection' AND connection_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS virtualization_snapshots (
    platform_id TEXT PRIMARY KEY,
    polled_at TEXT NOT NULL,
    document TEXT NOT NULL
);
"""

_PLATFORM_COLS = "id, kind, source, connection_id, linked_site, revision, document"
_SNAPSHOT_COLS = "platform_id, document"


class SqliteVirtualizationPlatformStore:
    """Durable :class:`VirtualizationPlatformStore` backed by stdlib ``sqlite3``."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._extra_closers: list[Any] = []
        self._db = sqlite3.connect(str(self._path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SQLITE_SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def register_closer(self, closer: Any) -> None:
        """Register a dependent colocated store closer to run when this store closes."""
        with self._lock:
            self._extra_closers.append(closer)

    def close(self) -> None:
        with self._lock:
            closers = list(reversed(self._extra_closers))
            self._extra_closers.clear()
            for closer in closers:
                closer()
            self._db.close()

    def _begin(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def _load(self, row: tuple[Any, ...]) -> VirtualizationPlatform:
        pid, kind, source, connection_id, linked_site, revision, document = row
        try:
            platform = VirtualizationPlatform.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored virtualization platform {pid} is corrupt or tampered with",
                code="virtualization_platform_corrupt",
                details={"platform_id": pid},
            ) from exc
        if (
            platform.id,
            platform.kind.value,
            platform.source.value,
            platform.connection_id,
            platform.linked_site,
            platform.revision,
        ) != (pid, kind, source, connection_id, linked_site, revision):
            raise InvariantViolationError(
                f"stored virtualization platform {pid} indexed columns do not match document",
                code="virtualization_platform_corrupt",
                details={"platform_id": pid},
            )
        return platform

    def get(self, platform_id: str) -> VirtualizationPlatform:
        found = self.find(platform_id)
        if found is None:
            raise _not_found()
        return found

    def find(self, platform_id: str) -> VirtualizationPlatform | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_PLATFORM_COLS} FROM virtualization_platforms WHERE id = ?",
                (platform_id,),
            ).fetchone()
        return None if row is None else self._load(row)

    def find_by_inventory_site(self, site_name: str) -> VirtualizationPlatform | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_PLATFORM_COLS} FROM virtualization_platforms "
                "WHERE source = ? AND linked_site = ?",
                (PlatformSource.INVENTORY_SITE.value, site_name),
            ).fetchone()
        return None if row is None else self._load(row)

    def find_by_connection(self, connection_id: str) -> VirtualizationPlatform | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_PLATFORM_COLS} FROM virtualization_platforms "
                "WHERE source = ? AND connection_id = ?",
                (PlatformSource.CONNECTION.value, connection_id),
            ).fetchone()
        return None if row is None else self._load(row)

    def list_all(self) -> tuple[VirtualizationPlatform, ...]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_PLATFORM_COLS} FROM virtualization_platforms"
            ).fetchall()
        return tuple(sorted((self._load(r) for r in rows), key=_platform_sort_key))

    def add(self, platform: VirtualizationPlatform) -> VirtualizationPlatform:
        with self._lock:
            self._begin()
            try:
                if self._db.execute(
                    "SELECT 1 FROM virtualization_platforms WHERE id = ?",
                    (platform.id,),
                ).fetchone():
                    raise ConflictError(
                        f"virtualization platform {platform.id} already exists",
                        code="platform_exists",
                        details={"platform_id": platform.id},
                    )
                self._check_uniqueness_tx(platform, ignore_id=None)
                self._db.execute(
                    "INSERT INTO virtualization_platforms "
                    "(id, name, kind, source, connection_id, linked_site, revision, document) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        platform.id,
                        platform.name,
                        platform.kind.value,
                        platform.source.value,
                        platform.connection_id,
                        platform.linked_site,
                        platform.revision,
                        platform.model_dump_json(),
                    ),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return platform

    def update(
        self,
        platform: VirtualizationPlatform,
        *,
        expected_revision: int | None = None,
    ) -> VirtualizationPlatform:
        with self._lock:
            self._begin()
            try:
                row = self._db.execute(
                    f"SELECT {_PLATFORM_COLS} FROM virtualization_platforms WHERE id = ?",
                    (platform.id,),
                ).fetchone()
                if row is None:
                    raise _not_found()
                current = self._load(row)
                if expected_revision is not None and current.revision != expected_revision:
                    raise PlatformRevisionConflictError(
                        f"virtualization platform is at revision {current.revision}, "
                        f"not {expected_revision}",
                        details={
                            "platform_id": platform.id,
                            "current_revision": current.revision,
                            "expected_revision": expected_revision,
                        },
                    )
                if (current.kind, current.source) != (platform.kind, platform.source):
                    raise ConflictError(
                        "platform kind and source cannot change",
                        code="platform_identity_changed",
                        details={"platform_id": platform.id},
                    )
                self._check_uniqueness_tx(platform, ignore_id=platform.id)
                self._db.execute(
                    "UPDATE virtualization_platforms "
                    "SET name = ?, connection_id = ?, linked_site = ?, revision = ?, document = ? "
                    "WHERE id = ?",
                    (
                        platform.name,
                        platform.connection_id,
                        platform.linked_site,
                        platform.revision,
                        platform.model_dump_json(),
                        platform.id,
                    ),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return platform

    def delete(self, platform_id: str) -> None:
        with self._lock:
            self._begin()
            try:
                cursor = self._db.execute(
                    "DELETE FROM virtualization_platforms WHERE id = ?",
                    (platform_id,),
                )
                if cursor.rowcount == 0:
                    raise _not_found()
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _check_uniqueness_tx(
        self, candidate: VirtualizationPlatform, *, ignore_id: str | None
    ) -> None:
        if candidate.source is PlatformSource.INVENTORY_SITE and candidate.linked_site is not None:
            row = self._db.execute(
                "SELECT id FROM virtualization_platforms "
                "WHERE source = ? AND linked_site = ? AND (? IS NULL OR id != ?)",
                (
                    PlatformSource.INVENTORY_SITE.value,
                    candidate.linked_site,
                    ignore_id,
                    ignore_id,
                ),
            ).fetchone()
            if row is not None:
                raise ConflictError(
                    "an inventory-site virtualization platform already exists for this site",
                    code="inventory_site_platform_exists",
                    details={"site": candidate.linked_site},
                )
        if candidate.source is PlatformSource.CONNECTION and candidate.connection_id is not None:
            row = self._db.execute(
                "SELECT id FROM virtualization_platforms "
                "WHERE source = ? AND connection_id = ? AND (? IS NULL OR id != ?)",
                (
                    PlatformSource.CONNECTION.value,
                    candidate.connection_id,
                    ignore_id,
                    ignore_id,
                ),
            ).fetchone()
            if row is not None:
                raise ConflictError(
                    "a virtualization platform is already registered for this connection",
                    code="platform_connection_in_use",
                    details={
                        "connection_id": candidate.connection_id,
                        "platform_id": str(row[0]),
                    },
                )


class SqlitePlatformSnapshotStore:
    """Durable :class:`PlatformSnapshotStore` backed by stdlib ``sqlite3``."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()
        self._extra_closers: list[Any] = []
        self._db = sqlite3.connect(str(self._path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SQLITE_SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def register_closer(self, closer: Any) -> None:
        """Register a dependent colocated store closer to run when this store closes."""
        with self._lock:
            self._extra_closers.append(closer)

    def close(self) -> None:
        with self._lock:
            closers = list(reversed(self._extra_closers))
            self._extra_closers.clear()
            for closer in closers:
                closer()
            self._db.close()

    def _load(self, row: tuple[Any, ...]) -> PlatformSnapshotRecord:
        pid, document = row
        try:
            record = PlatformSnapshotRecord.parse(
                load_json(document, max_bytes=MAX_SNAPSHOT_DOCUMENT_BYTES)
            )
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored virtualization snapshot for {pid} is corrupt or tampered with",
                code="virtualization_snapshot_corrupt",
                details={"platform_id": pid},
            ) from exc
        if record.platform_id != pid:
            raise InvariantViolationError(
                f"stored virtualization snapshot for {pid} does not match indexed platform_id",
                code="virtualization_snapshot_corrupt",
                details={"platform_id": pid},
            )
        return record

    def get(self, platform_id: str) -> PlatformSnapshotRecord | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_SNAPSHOT_COLS} FROM virtualization_snapshots WHERE platform_id = ?",
                (platform_id,),
            ).fetchone()
        return None if row is None else self._load(row)

    def list_all(self) -> tuple[PlatformSnapshotRecord, ...]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_SNAPSHOT_COLS} FROM virtualization_snapshots ORDER BY platform_id"
            ).fetchall()
        return tuple(self._load(r) for r in rows)

    def put(self, record: PlatformSnapshotRecord) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "INSERT INTO virtualization_snapshots (platform_id, polled_at, document) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(platform_id) DO UPDATE SET "
                    "polled_at = excluded.polled_at, document = excluded.document",
                    (
                        record.platform_id,
                        record.to_data()["polled_at"],
                        record.model_dump_json(),
                    ),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def delete(self, platform_id: str) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "DELETE FROM virtualization_snapshots WHERE platform_id = ?",
                    (platform_id,),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
