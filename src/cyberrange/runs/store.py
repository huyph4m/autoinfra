"""Run record stores: a protocol with in-memory and sqlite implementations.

The store is what makes run requests idempotent across restarts: ``(tenant,
idempotency_key)`` is unique, so a repeated request finds the existing record instead of
creating a second run. Records are replaced whole (they are frozen models).
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.domain import ConflictError
from cyberrange.runs.errors import RunNotFoundError
from cyberrange.runs.models import RunRecord


@runtime_checkable
class RunStore(Protocol):
    def create(self, record: RunRecord) -> None:
        """Insert a new record; a duplicate id or ``(tenant, idempotency_key)`` conflicts."""
        ...

    def get(self, run_id: str) -> RunRecord | None: ...

    def update(self, record: RunRecord) -> None:
        """Replace an existing record (``RunNotFoundError`` if absent)."""
        ...

    def find_by_key(self, tenant: str, idempotency_key: str) -> RunRecord | None: ...

    def list(self, tenant: str | None = None) -> tuple[RunRecord, ...]:
        """Records ordered by id, optionally for one tenant."""
        ...


def _duplicate(record: RunRecord) -> ConflictError:
    return ConflictError(
        "a run with this id or idempotency key already exists",
        code="run_exists",
        details={"run_id": record.id, "idempotency_key": record.idempotency_key},
    )


def _missing(run_id: str) -> RunNotFoundError:
    return RunNotFoundError(f"run {run_id} does not exist", details={"run_id": run_id})


class InMemoryRunStore:
    def __init__(self) -> None:
        self._runs: dict[str, RunRecord] = {}
        self._lock = threading.RLock()

    def create(self, record: RunRecord) -> None:
        with self._lock:
            if record.id in self._runs or self.find_by_key(record.tenant, record.idempotency_key):
                raise _duplicate(record)
            self._runs[record.id] = record

    def get(self, run_id: str) -> RunRecord | None:
        with self._lock:
            return self._runs.get(run_id)

    def update(self, record: RunRecord) -> None:
        with self._lock:
            if record.id not in self._runs:
                raise _missing(record.id)
            self._runs[record.id] = record

    def find_by_key(self, tenant: str, idempotency_key: str) -> RunRecord | None:
        with self._lock:
            for record in self._runs.values():
                if record.tenant == tenant and record.idempotency_key == idempotency_key:
                    return record
            return None

    def list(self, tenant: str | None = None) -> tuple[RunRecord, ...]:
        with self._lock:
            return tuple(
                r for _, r in sorted(self._runs.items()) if tenant is None or r.tenant == tenant
            )


class SqliteRunStore:
    """Durable run store (stdlib sqlite3); one JSON body per run."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._lock = threading.RLock()
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS runs ("
                "id TEXT PRIMARY KEY, tenant TEXT NOT NULL, idempotency_key TEXT NOT NULL, "
                "body TEXT NOT NULL, UNIQUE (tenant, idempotency_key))"
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def create(self, record: RunRecord) -> None:
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO runs (id, tenant, idempotency_key, body) VALUES (?, ?, ?, ?)",
                    (record.id, record.tenant, record.idempotency_key, record.to_json()),
                )
            except sqlite3.IntegrityError:
                raise _duplicate(record) from None

    def get(self, run_id: str) -> RunRecord | None:
        with self._lock:
            row = self._conn.execute("SELECT body FROM runs WHERE id = ?", (run_id,)).fetchone()
        return None if row is None else RunRecord.from_json(row[0])

    def update(self, record: RunRecord) -> None:
        with self._lock:
            changed = self._conn.execute(
                "UPDATE runs SET body = ? WHERE id = ?", (record.to_json(), record.id)
            ).rowcount
        if not changed:
            raise _missing(record.id)

    def find_by_key(self, tenant: str, idempotency_key: str) -> RunRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM runs WHERE tenant = ? AND idempotency_key = ?",
                (tenant, idempotency_key),
            ).fetchone()
        return None if row is None else RunRecord.from_json(row[0])

    def list(self, tenant: str | None = None) -> tuple[RunRecord, ...]:
        with self._lock:
            if tenant is None:
                rows = self._conn.execute("SELECT body FROM runs ORDER BY id").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT body FROM runs WHERE tenant = ? ORDER BY id", (tenant,)
                ).fetchall()
        return tuple(RunRecord.from_json(r[0]) for r in rows)
