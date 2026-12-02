"""Fixtures for the audit-trail tests.

``store_harness`` is parametrised over the in-memory and sqlite stores so one suite runs
against both. A harness also exposes the sqlite path for reopen and raw-tamper tests; the
in-memory store reports ``supports_durability == False`` so durability/tamper tests skip
it (there is no stored row to corrupt).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from cyberrange.audit import InMemoryAuditStore, SqliteAuditStore
from cyberrange.audit.store import AuditStore
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    FixedClock,
    SequentialIdFactory,
)


def make_event(
    clock: FixedClock,
    ids: SequentialIdFactory,
    *,
    actor: str = "alice",
    action: str = "reservation.create",
    subject_type: str = "reservation",
    subject_id: str | None = None,
    tenant: str | None = "acme",
    correlation_id: str = "cor_000001",
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
    details: dict | None = None,
    advance: int = 1,
) -> AuditEvent:
    """Build an :class:`AuditEvent`, advancing ``clock`` so timestamps differ."""
    if advance:
        clock.advance(advance)
    return AuditEvent.new(
        clock=clock,
        ids=ids,
        actor=actor,
        action=action,
        subject_type=subject_type,
        subject_id=subject_id if subject_id is not None else ids.new_id("res"),
        tenant=tenant,
        correlation_id=correlation_id,
        outcome=outcome,
        details=details or {},
    )


class Harness:
    """A store under test, plus the hooks durability and tamper tests need."""

    def __init__(self, kind: str, path: Path) -> None:
        self.kind = kind
        self.path = path
        self._opened: list[SqliteAuditStore] = []
        self.store: AuditStore = self._open()

    def _open(self) -> AuditStore:
        if self.kind == "memory":
            return InMemoryAuditStore()
        store = SqliteAuditStore(self.path)
        self._opened.append(store)
        return store

    @property
    def supports_durability(self) -> bool:
        return self.kind == "sqlite"

    def reopen(self) -> AuditStore:
        """Close and reopen a sqlite store from disk; a no-op for the in-memory store."""
        if self.kind == "sqlite":
            self.store.close()
            self.store = self._open()
        return self.store

    def raw_execute(self, sql: str, params: tuple = ()) -> None:
        """Run SQL that bypasses the append-only triggers (simulates file-level tampering)."""
        assert self.kind == "sqlite"
        self.store.close()
        db = sqlite3.connect(str(self.path), isolation_level=None)
        try:
            db.execute("DROP TRIGGER IF EXISTS audit_records_no_update")
            db.execute("DROP TRIGGER IF EXISTS audit_records_no_delete")
            db.execute(sql, params)
        finally:
            db.close()
        self.store = self._open()

    def raw_rows(self) -> list[tuple]:
        assert self.kind == "sqlite"
        db = sqlite3.connect(str(self.path))
        try:
            return list(
                db.execute(
                    "SELECT sequence, document, subject_id FROM audit_records ORDER BY sequence"
                )
            )
        finally:
            db.close()

    def close(self) -> None:
        for store in self._opened:
            store.close()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def ids() -> SequentialIdFactory:
    return SequentialIdFactory()


@pytest.fixture(params=["memory", "sqlite"])
def store_harness(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Harness]:
    harness = Harness(request.param, tmp_path / "audit.db")
    yield harness
    harness.close()


@pytest.fixture
def store(store_harness: Harness) -> AuditStore:
    return store_harness.store


@pytest.fixture
def events(clock: FixedClock, ids: SequentialIdFactory) -> Callable[..., AuditEvent]:
    def make(**over: object) -> AuditEvent:
        return make_event(clock, ids, **over)  # type: ignore[arg-type]

    return make
