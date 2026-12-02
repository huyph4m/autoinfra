"""Persistence for POC state behind one protocol: in-memory and sqlite implementations.

Every document is a frozen model stored as JSON under ``(kind, id)``, with an optional
group (e.g. the reservation) for listing and an optional unique key (idempotency). Both
backends enforce the same rules, so the services behave identically on either.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Protocol, TypeVar

from cyberrange.domain import ConflictError, DomainModel, NotFoundError

M = TypeVar("M", bound=DomainModel)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS poc_docs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    grp TEXT NOT NULL,
    ukey TEXT,
    body TEXT NOT NULL,
    UNIQUE (kind, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS poc_docs_ukey ON poc_docs (kind, ukey) WHERE ukey IS NOT NULL;
CREATE INDEX IF NOT EXISTS poc_docs_grp ON poc_docs (kind, grp);
"""


class PocStore(Protocol):
    """What the POC services persist."""

    def insert(
        self,
        kind: str,
        doc_id: str,
        doc: DomainModel,
        *,
        group: str = "",
        unique: str | None = None,
    ) -> None:
        """Add a document; ``ConflictError("poc_document_exists")`` if the ID or unique key
        is already taken."""
        ...

    def replace(
        self, kind: str, doc_id: str, doc: DomainModel, *, unique: str | None = None
    ) -> None:
        """Replace an existing document; ``NotFoundError`` if it does not exist."""
        ...

    def fetch(self, kind: str, doc_id: str, model: type[M]) -> M | None: ...

    def fetch_all(self, kind: str, model: type[M], *, group: str | None = None) -> tuple[M, ...]:
        """Documents in insertion order."""
        ...

    def find_unique(self, kind: str, unique: str, model: type[M]) -> M | None: ...


def _exists(kind: str, doc_id: str) -> ConflictError:
    return ConflictError(
        f"{kind} {doc_id} already exists (or its unique key is taken)",
        code="poc_document_exists",
        details={"kind": kind},
    )


def _missing(kind: str, doc_id: str) -> NotFoundError:
    return NotFoundError(
        f"no such {kind}", code="poc_document_not_found", details={"kind": kind, "id": doc_id}
    )


class InMemoryPocStore:
    """Thread-safe in-memory store."""

    def __init__(self) -> None:
        self._docs: dict[tuple[str, str], tuple[str, str | None, str]] = {}
        self._lock = threading.RLock()

    def insert(
        self,
        kind: str,
        doc_id: str,
        doc: DomainModel,
        *,
        group: str = "",
        unique: str | None = None,
    ) -> None:
        with self._lock:
            if (kind, doc_id) in self._docs:
                raise _exists(kind, doc_id)
            if unique is not None and self._by_unique(kind, unique) is not None:
                raise _exists(kind, doc_id)
            self._docs[(kind, doc_id)] = (group, unique, doc.to_json())

    def replace(
        self, kind: str, doc_id: str, doc: DomainModel, *, unique: str | None = None
    ) -> None:
        with self._lock:
            current = self._docs.get((kind, doc_id))
            if current is None:
                raise _missing(kind, doc_id)
            if unique is not None:
                holder = self._by_unique(kind, unique)
                if holder is not None and holder != doc_id:
                    raise _exists(kind, doc_id)
            self._docs[(kind, doc_id)] = (current[0], unique, doc.to_json())

    def fetch(self, kind: str, doc_id: str, model: type[M]) -> M | None:
        with self._lock:
            current = self._docs.get((kind, doc_id))
        return None if current is None else model.from_json(current[2])

    def fetch_all(self, kind: str, model: type[M], *, group: str | None = None) -> tuple[M, ...]:
        with self._lock:
            bodies = [
                body
                for (k, _), (grp, _, body) in self._docs.items()
                if k == kind and (group is None or grp == group)
            ]
        return tuple(model.from_json(b) for b in bodies)

    def find_unique(self, kind: str, unique: str, model: type[M]) -> M | None:
        with self._lock:
            doc_id = self._by_unique(kind, unique)
            if doc_id is None:
                return None
            body = self._docs[(kind, doc_id)][2]
        return model.from_json(body)

    def _by_unique(self, kind: str, unique: str) -> str | None:
        for (k, doc_id), (_, ukey, _) in self._docs.items():
            if k == kind and ukey == unique:
                return doc_id
        return None


class SqlitePocStore:
    """Durable store (stdlib ``sqlite3``); uniqueness is enforced by the database."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.executescript(_SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def insert(
        self,
        kind: str,
        doc_id: str,
        doc: DomainModel,
        *,
        group: str = "",
        unique: str | None = None,
    ) -> None:
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO poc_docs (kind, id, grp, ukey, body) VALUES (?, ?, ?, ?, ?)",
                    (kind, doc_id, group, unique, doc.to_json()),
                )
            except sqlite3.IntegrityError:
                raise _exists(kind, doc_id) from None

    def replace(
        self, kind: str, doc_id: str, doc: DomainModel, *, unique: str | None = None
    ) -> None:
        with self._lock:
            try:
                cur = self._conn.execute(
                    "UPDATE poc_docs SET ukey = ?, body = ? WHERE kind = ? AND id = ?",
                    (unique, doc.to_json(), kind, doc_id),
                )
            except sqlite3.IntegrityError:
                raise _exists(kind, doc_id) from None
            if cur.rowcount == 0:
                raise _missing(kind, doc_id)

    def fetch(self, kind: str, doc_id: str, model: type[M]) -> M | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM poc_docs WHERE kind = ? AND id = ?", (kind, doc_id)
            ).fetchone()
        return None if row is None else model.from_json(str(row[0]))

    def fetch_all(self, kind: str, model: type[M], *, group: str | None = None) -> tuple[M, ...]:
        with self._lock:
            if group is None:
                rows = self._conn.execute(
                    "SELECT body FROM poc_docs WHERE kind = ? ORDER BY seq", (kind,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT body FROM poc_docs WHERE kind = ? AND grp = ? ORDER BY seq",
                    (kind, group),
                ).fetchall()
        return tuple(model.from_json(str(r[0])) for r in rows)

    def find_unique(self, kind: str, unique: str, model: type[M]) -> M | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM poc_docs WHERE kind = ? AND ukey = ?", (kind, unique)
            ).fetchone()
        return None if row is None else model.from_json(str(row[0]))


__all__ = ["InMemoryPocStore", "PocStore", "SqlitePocStore"]
