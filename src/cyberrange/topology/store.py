"""Revision stores: a protocol with in-memory and sqlite implementations.

Both enforce the same rules themselves (not only the service above them):

* new records are added only as drafts (approval goes through ``update``);
* a revision can be replaced or deleted only while the *stored* record is a draft;
* a revision's identity (id, lineage, tenant, submitter, submission time) never changes;
* approved numbers are unique per topology and each is exactly one more than the last.

The sqlite store additionally carries database triggers that abort any ``UPDATE`` or
``DELETE`` of a non-draft row, so even direct SQL cannot rewrite an approved revision.
Every load re-validates the record, including its content hash, and the sqlite store
cross-checks the indexed columns (status, tenant, lineage, number, hash) against it.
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
    NotFoundError,
)
from cyberrange.topology.revisions import RevisionStatus, TopologyRevision

_IDENTITY_FIELDS = ("id", "topology_id", "tenant", "submitted_by", "submitted_at")


@runtime_checkable
class RevisionStore(Protocol):
    """Persistence for topology revisions."""

    def add(self, revision: TopologyRevision) -> None:
        """Insert a new revision; an existing ID is a ``ConflictError``."""
        ...

    def get(self, revision_id: str) -> TopologyRevision:
        """Return the revision or raise ``NotFoundError`` (``revision_not_found``)."""
        ...

    def update(self, revision: TopologyRevision) -> None:
        """Replace a stored *draft*. Non-drafts raise ``ConflictError`` (``revision_immutable``)."""
        ...

    def delete(self, revision_id: str) -> None:
        """Delete a stored *draft*. Non-drafts raise ``ConflictError`` (``revision_immutable``)."""
        ...

    def list(
        self,
        *,
        topology_id: str | None = None,
        tenant: str | None = None,
        status: RevisionStatus | None = None,
    ) -> tuple[TopologyRevision, ...]:
        """Matching revisions ordered by topology, submission time, then ID."""
        ...

    def last_number(self, topology_id: str) -> int:
        """Highest approved revision number of the topology, or 0."""
        ...


def _not_found(revision_id: str) -> NotFoundError:
    return NotFoundError(
        f"no topology revision {revision_id!r}",
        code="revision_not_found",
        details={"revision_id": revision_id},
    )


def _immutable(stored: TopologyRevision, action: str) -> ConflictError:
    return ConflictError(
        f"revision {stored.id} is {stored.status.value} and can never be {action}",
        code="revision_immutable",
        details={"revision_id": stored.id, "status": stored.status.value},
    )


def _check_draft(revision: TopologyRevision) -> None:
    """New records enter a store only as drafts; approval happens through ``update``."""
    if not revision.is_draft:
        raise ConflictError(
            f"revision {revision.id} is {revision.status.value}; only drafts can be added",
            code="revision_not_draft",
            details={"revision_id": revision.id, "status": revision.status.value},
        )


def _check_new(revision: TopologyRevision, last_number: int) -> None:
    if revision.is_approved and revision.number != last_number + 1:
        raise ConflictError(
            f"revision number {revision.number} does not follow {last_number}",
            code="revision_number_conflict",
            details={"topology_id": revision.topology_id, "last_number": last_number},
        )


def _check_update(stored: TopologyRevision, new: TopologyRevision, last_number: int) -> None:
    if not stored.is_draft:
        raise _immutable(stored, "modified")
    for field in _IDENTITY_FIELDS:
        if getattr(stored, field) != getattr(new, field):
            raise ConflictError(
                f"revision {stored.id}: {field} cannot change",
                code="revision_identity_changed",
                details={"revision_id": stored.id, "field": field},
            )
    _check_new(new, last_number)


def _sort_key(revision: TopologyRevision) -> tuple[str, object, str]:
    return (revision.topology_id, revision.submitted_at, revision.id)


class InMemoryRevisionStore:
    """Thread-safe in-memory store."""

    def __init__(self) -> None:
        self._revisions: dict[str, TopologyRevision] = {}
        self._lock = threading.RLock()

    def add(self, revision: TopologyRevision) -> None:
        with self._lock:
            if revision.id in self._revisions:
                raise ConflictError(
                    f"revision {revision.id} already exists",
                    code="revision_exists",
                    details={"revision_id": revision.id},
                )
            _check_draft(revision)
            self._revisions[revision.id] = revision

    def get(self, revision_id: str) -> TopologyRevision:
        with self._lock:
            try:
                return self._revisions[revision_id]
            except KeyError:
                raise _not_found(revision_id) from None

    def update(self, revision: TopologyRevision) -> None:
        with self._lock:
            stored = self.get(revision.id)
            _check_update(stored, revision, self.last_number(revision.topology_id))
            self._revisions[revision.id] = revision

    def delete(self, revision_id: str) -> None:
        with self._lock:
            stored = self.get(revision_id)
            if not stored.is_draft:
                raise _immutable(stored, "deleted")
            del self._revisions[revision_id]

    def list(
        self,
        *,
        topology_id: str | None = None,
        tenant: str | None = None,
        status: RevisionStatus | None = None,
    ) -> tuple[TopologyRevision, ...]:
        with self._lock:
            found = [
                r
                for r in self._revisions.values()
                if (topology_id is None or r.topology_id == topology_id)
                and (tenant is None or r.tenant == tenant)
                and (status is None or r.status is status)
            ]
        return tuple(sorted(found, key=_sort_key))

    def last_number(self, topology_id: str) -> int:
        with self._lock:
            return max(
                (
                    r.number
                    for r in self._revisions.values()
                    if r.topology_id == topology_id and r.number is not None
                ),
                default=0,
            )


_COLUMNS = "id, topology_id, tenant, status, number, content_hash, document"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS topology_revisions (
    id TEXT PRIMARY KEY,
    topology_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    status TEXT NOT NULL,
    number INTEGER,
    content_hash TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    document TEXT NOT NULL,
    UNIQUE (topology_id, number)
);
CREATE INDEX IF NOT EXISTS topology_revisions_lineage
    ON topology_revisions (topology_id, submitted_at, id);
CREATE TRIGGER IF NOT EXISTS topology_revisions_no_update
    BEFORE UPDATE ON topology_revisions WHEN OLD.status != 'draft'
    BEGIN SELECT RAISE(ABORT, 'revision_immutable'); END;
CREATE TRIGGER IF NOT EXISTS topology_revisions_no_delete
    BEFORE DELETE ON topology_revisions WHEN OLD.status != 'draft'
    BEGIN SELECT RAISE(ABORT, 'revision_immutable'); END;
"""


class SqliteRevisionStore:
    """Durable store on stdlib ``sqlite3``; safe to reopen and to share between threads."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _load(self, row: tuple[Any, ...], revision_id: str) -> TopologyRevision:
        """Parse a row's document and cross-check it against the indexed columns."""
        _, topology_id, tenant, status, number, content_hash, document = row
        try:
            revision = TopologyRevision.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored revision {revision_id} is corrupt or was tampered with",
                code="revision_corrupt",
                details={"revision_id": revision_id, "errors": exc.details.get("errors", [])},
            ) from exc
        if (
            revision.id,
            revision.topology_id,
            revision.tenant,
            revision.status.value,
            revision.number,
            revision.content_hash,
        ) != (revision_id, topology_id, tenant, status, number, content_hash):
            raise InvariantViolationError(
                f"stored revision {revision_id} is corrupt or was tampered with",
                code="revision_corrupt",
                details={"revision_id": revision_id},
            )
        return revision

    def _row(self, revision: TopologyRevision) -> tuple[object, ...]:
        return (
            revision.topology_id,
            revision.tenant,
            revision.status.value,
            revision.number,
            revision.content_hash,
            revision.to_data()["submitted_at"],
            revision.model_dump_json(),
            revision.id,
        )

    def _begin(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def add(self, revision: TopologyRevision) -> None:
        with self._lock:
            self._begin()
            try:
                exists = self._db.execute(
                    "SELECT 1 FROM topology_revisions WHERE id = ?", (revision.id,)
                ).fetchone()
                if exists:
                    raise ConflictError(
                        f"revision {revision.id} already exists",
                        code="revision_exists",
                        details={"revision_id": revision.id},
                    )
                _check_draft(revision)
                self._db.execute(
                    "INSERT INTO topology_revisions (topology_id, tenant, status, number, "
                    "content_hash, submitted_at, document, id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    self._row(revision),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def get(self, revision_id: str) -> TopologyRevision:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM topology_revisions WHERE id = ?", (revision_id,)
            ).fetchone()
        if row is None:
            raise _not_found(revision_id)
        return self._load(row, revision_id)

    def update(self, revision: TopologyRevision) -> None:
        with self._lock:
            self._begin()
            try:
                stored = self.get(revision.id)
                _check_update(stored, revision, self.last_number(revision.topology_id))
                self._db.execute(
                    "UPDATE topology_revisions SET topology_id = ?, tenant = ?, status = ?, "
                    "number = ?, content_hash = ?, submitted_at = ?, document = ? WHERE id = ?",
                    self._row(revision),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def delete(self, revision_id: str) -> None:
        with self._lock:
            self._begin()
            try:
                stored = self.get(revision_id)
                if not stored.is_draft:
                    raise _immutable(stored, "deleted")
                self._db.execute("DELETE FROM topology_revisions WHERE id = ?", (revision_id,))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def list(
        self,
        *,
        topology_id: str | None = None,
        tenant: str | None = None,
        status: RevisionStatus | None = None,
    ) -> tuple[TopologyRevision, ...]:
        clauses, params = [], []
        for column, value in (
            ("topology_id", topology_id),
            ("tenant", tenant),
            ("status", status.value if status is not None else None),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM topology_revisions{where}", params
            ).fetchall()
        return tuple(sorted((self._load(row, row[0]) for row in rows), key=_sort_key))

    def last_number(self, topology_id: str) -> int:
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(MAX(number), 0) FROM topology_revisions WHERE topology_id = ?",
                (topology_id,),
            ).fetchone()
        return int(row[0])
