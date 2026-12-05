"""Dashboard store protocol with in-memory and sqlite implementations (task T59).

Stores bounded dashboard change-stream events (monotonic sequence numbers with bounded
retention) and the latest reconciliation snapshots per range/site (never touching another
package's sqlite tables).
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.dashboard.models import DashboardEvent, ReconciliationSnapshot
from cyberrange.domain import DomainValidationError, InvariantViolationError

DEFAULT_MAX_STREAM_EVENTS = 1000


def _validate_cap(max_events: int) -> int:
    if max_events < 1:
        raise DomainValidationError(
            "max_events must be at least 1",
            code="invalid_max_events",
            details={"max_events": max_events},
        )
    return max_events


@runtime_checkable
class DashboardStore(Protocol):
    """Persistence for dashboard stream updates and latest reconciliation snapshots."""

    def append_event(
        self,
        *,
        at: Any,
        kind: str,
        action: str,
        subject_type: str,
        subject_id: str,
        tenant: str | None,
        actor: str,
        correlation_id: str | None = None,
        reservation_id: str | None = None,
    ) -> DashboardEvent: ...

    def events(self, *, after: int = 0, limit: int = 500) -> tuple[DashboardEvent, ...]: ...

    def last_seq(self) -> int: ...

    def put_reconciliation(self, snapshot: ReconciliationSnapshot) -> None: ...

    def list_reconciliations(
        self, *, tenant: str | None = None, include_unscoped: bool = True
    ) -> tuple[ReconciliationSnapshot, ...]: ...

    def close(self) -> None: ...


class InMemoryDashboardStore:
    """Thread-safe bounded in-memory dashboard store."""

    def __init__(self, *, max_events: int = DEFAULT_MAX_STREAM_EVENTS) -> None:
        self._max_events = _validate_cap(max_events)
        self._events: list[DashboardEvent] = []
        self._seq = 0
        self._reconciliations: dict[str, ReconciliationSnapshot] = {}
        self._lock = threading.RLock()

    def append_event(
        self,
        *,
        at: Any,
        kind: str,
        action: str,
        subject_type: str,
        subject_id: str,
        tenant: str | None,
        actor: str,
        correlation_id: str | None = None,
        reservation_id: str | None = None,
    ) -> DashboardEvent:
        with self._lock:
            seq = self._seq + 1
            event = DashboardEvent.parse(
                {
                    "seq": seq,
                    "at": at,
                    "kind": kind,
                    "action": action,
                    "subject_type": subject_type,
                    "subject_id": subject_id,
                    "tenant": tenant,
                    "actor": actor,
                    "correlation_id": correlation_id,
                    "reservation_id": reservation_id,
                }
            )
            self._seq = seq
            self._events.append(event)
            if len(self._events) > self._max_events:
                del self._events[: len(self._events) - self._max_events]
            return event

    def events(self, *, after: int = 0, limit: int = 500) -> tuple[DashboardEvent, ...]:
        with self._lock:
            found = [e for e in self._events if e.seq > after]
            return tuple(found[: max(1, limit)])

    def last_seq(self) -> int:
        with self._lock:
            return self._seq

    def put_reconciliation(self, snapshot: ReconciliationSnapshot) -> None:
        with self._lock:
            self._reconciliations[snapshot.scope_key] = snapshot

    def list_reconciliations(
        self, *, tenant: str | None = None, include_unscoped: bool = True
    ) -> tuple[ReconciliationSnapshot, ...]:
        with self._lock:
            values = list(self._reconciliations.values())
        out = [
            s
            for s in values
            if (tenant is None and (include_unscoped or s.tenant is not None))
            or (tenant is not None and s.tenant == tenant)
        ]
        return tuple(sorted(out, key=lambda s: (s.reconciled_at, s.scope_key)))

    def close(self) -> None:
        return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS dashboard_events (
    seq INTEGER PRIMARY KEY,
    tenant TEXT,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dashboard_events_tenant ON dashboard_events (tenant, seq);

CREATE TABLE IF NOT EXISTS dashboard_reconciliations (
    scope_key TEXT PRIMARY KEY,
    tenant TEXT,
    site TEXT NOT NULL,
    reconciled_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS dashboard_reconciliations_tenant
    ON dashboard_reconciliations (tenant, reconciled_at);
"""


class SqliteDashboardStore:
    """Durable sqlite dashboard store; safe to reopen and share across threads."""

    def __init__(self, path: str | Path, *, max_events: int = DEFAULT_MAX_STREAM_EVENTS) -> None:
        self._max_events = _validate_cap(max_events)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=30000")
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _begin(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    @staticmethod
    def _load_event(row: tuple[Any, ...]) -> DashboardEvent:
        seq, tenant, document = row
        try:
            event = DashboardEvent.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored dashboard event {seq} is corrupt",
                code="dashboard_event_corrupt",
                details={"seq": seq},
            ) from exc
        if (event.seq, event.tenant) != (seq, tenant):
            raise InvariantViolationError(
                f"stored dashboard event {seq} is corrupt",
                code="dashboard_event_corrupt",
                details={"seq": seq},
            )
        return event

    @staticmethod
    def _load_reconciliation(row: tuple[Any, ...]) -> ReconciliationSnapshot:
        scope_key, tenant, site, document = row
        try:
            snapshot = ReconciliationSnapshot.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored reconciliation {scope_key} is corrupt",
                code="dashboard_reconciliation_corrupt",
                details={"scope_key": scope_key},
            ) from exc
        if (snapshot.scope_key, snapshot.tenant, snapshot.site) != (scope_key, tenant, site):
            raise InvariantViolationError(
                f"stored reconciliation {scope_key} is corrupt",
                code="dashboard_reconciliation_corrupt",
                details={"scope_key": scope_key},
            )
        return snapshot

    def append_event(
        self,
        *,
        at: Any,
        kind: str,
        action: str,
        subject_type: str,
        subject_id: str,
        tenant: str | None,
        actor: str,
        correlation_id: str | None = None,
        reservation_id: str | None = None,
    ) -> DashboardEvent:
        with self._lock:
            self._begin()
            try:
                row = self._db.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM dashboard_events"
                ).fetchone()
                seq = int(row[0]) + 1
                event = DashboardEvent.parse(
                    {
                        "seq": seq,
                        "at": at,
                        "kind": kind,
                        "action": action,
                        "subject_type": subject_type,
                        "subject_id": subject_id,
                        "tenant": tenant,
                        "actor": actor,
                        "correlation_id": correlation_id,
                        "reservation_id": reservation_id,
                    }
                )
                self._db.execute(
                    "INSERT INTO dashboard_events (seq, tenant, document) VALUES (?, ?, ?)",
                    (event.seq, event.tenant, event.model_dump_json()),
                )
                if event.seq > self._max_events:
                    self._db.execute(
                        "DELETE FROM dashboard_events WHERE seq <= ?",
                        (event.seq - self._max_events,),
                    )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return event

    def events(self, *, after: int = 0, limit: int = 500) -> tuple[DashboardEvent, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT seq, tenant, document FROM dashboard_events "
                "WHERE seq > ? ORDER BY seq ASC LIMIT ?",
                (after, max(1, limit)),
            ).fetchall()
        return tuple(self._load_event(r) for r in rows)

    def last_seq(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM dashboard_events").fetchone()
        return int(row[0])

    def put_reconciliation(self, snapshot: ReconciliationSnapshot) -> None:
        with self._lock:
            self._begin()
            try:
                self._db.execute(
                    "INSERT OR REPLACE INTO dashboard_reconciliations "
                    "(scope_key, tenant, site, reconciled_at, document) VALUES (?, ?, ?, ?, ?)",
                    (
                        snapshot.scope_key,
                        snapshot.tenant,
                        snapshot.site,
                        snapshot.to_data()["reconciled_at"],
                        snapshot.model_dump_json(),
                    ),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def list_reconciliations(
        self, *, tenant: str | None = None, include_unscoped: bool = True
    ) -> tuple[ReconciliationSnapshot, ...]:
        if tenant is not None:
            query = (
                "SELECT scope_key, tenant, site, document FROM dashboard_reconciliations "
                "WHERE tenant = ?"
            )
            params: tuple[Any, ...] = (tenant,)
        elif include_unscoped:
            query = "SELECT scope_key, tenant, site, document FROM dashboard_reconciliations"
            params = ()
        else:
            query = (
                "SELECT scope_key, tenant, site, document FROM dashboard_reconciliations "
                "WHERE tenant IS NOT NULL"
            )
            params = ()
        with self._lock:
            rows = self._db.execute(query, params).fetchall()
        loaded = [self._load_reconciliation(r) for r in rows]
        return tuple(sorted(loaded, key=lambda s: (s.reconciled_at, s.scope_key)))
