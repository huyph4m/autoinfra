"""The audit store: an append-only, hash-chained :class:`AuditSink` (plan §9, §3, §11).

An :class:`AuditStore` is a drop-in ``AuditSink`` — services emit ``AuditEvent`` objects
through it exactly as they do through ``RecordingAuditSink`` — but it also pins each event
into a tamper-evident chain and can be queried and exported. There is no update or delete
API: the control plane keeps immutable audit events (plan §3).

Two implementations share one protocol and one test suite: :class:`InMemoryAuditStore`
and the durable :class:`SqliteAuditStore` on stdlib ``sqlite3``. Both assign sequence
numbers and link chain hashes under a lock held across the read-head/append step, so
concurrent appends from many threads (or, for sqlite, many processes on one file) still
produce a gap-free chain.

**Tamper detection and the external anchor.** ``verify_chain`` catches any change to a
field, a broken link, a reordering, and the removal of any record *except the last one(s)*
— truncating the tail, or a wholesale re-chain by someone who can rewrite every row, is
indistinguishable from a chain that simply ends earlier. The defence is an external
anchor: the organisation audit platform records the chain's head hash and count out of
band (from a prior :meth:`export_jsonl`/:func:`verify_export`), and ``verify_chain`` /
``verify_export`` take that ``expected_head`` and ``expected_count`` back and compare, so a
truncated tail no longer matches the anchored head. Without an anchor, verification proves
only that the chain shown is internally consistent, not that it is complete.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.audit.export import export_jsonl, verify_export
from cyberrange.audit.records import (
    GENESIS_HASH,
    AuditRecord,
    ChainVerification,
    verify_records,
)
from cyberrange.domain import (
    AuditEvent,
    DomainValidationError,
    InvariantViolationError,
    NotFoundError,
    ensure_utc,
    utc_iso,
)


def _matches(
    event: AuditEvent,
    *,
    correlation_id: str | None,
    tenant: str | None,
    subject_type: str | None,
    subject_id: str | None,
    actor: str | None,
    action: str | None,
    start: datetime | None,
    end: datetime | None,
) -> bool:
    """Whether ``event`` passes every supplied filter (tenant is an exact match)."""
    if correlation_id is not None and event.correlation_id != correlation_id:
        return False
    if tenant is not None and event.tenant != tenant:
        return False
    if subject_type is not None and event.subject_type != subject_type:
        return False
    if subject_id is not None and event.subject_id != subject_id:
        return False
    if actor is not None and event.actor != actor:
        return False
    if action is not None and event.action != action:
        return False
    if start is not None and event.timestamp < ensure_utc(start):
        return False
    return not (end is not None and event.timestamp >= ensure_utc(end))


@runtime_checkable
class AuditStore(Protocol):
    """Append-only, hash-chained persistence for audit events; usable as an ``AuditSink``."""

    def append(self, event: AuditEvent) -> AuditRecord:
        """Append ``event`` to the chain and return its stored record."""
        ...

    def emit(self, event: AuditEvent) -> None:
        """``AuditSink`` entry point; appends and discards the record."""
        ...

    def get(self, sequence: int) -> AuditRecord:
        """Return the record at ``sequence`` or raise ``NotFoundError``."""
        ...

    def records(self) -> tuple[AuditRecord, ...]:
        """Every record, in sequence order."""
        ...

    def query(
        self,
        *,
        correlation_id: str | None = None,
        tenant: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[AuditRecord, ...]:
        """Records whose event matches every given filter, in sequence order."""
        ...

    def count(self) -> int:
        """The number of records in the chain."""
        ...

    def head_hash(self) -> str:
        """The last record's hash, or the genesis hash for an empty chain."""
        ...

    def verify_chain(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        """Verify the whole chain; see :func:`verify_records`.

        ``expected_head``/``expected_count`` are an external anchor (a head hash and count
        recorded out of band by a prior export): when given they are compared against the
        chain's actual head and length, which is the only way to detect tail truncation.
        """
        ...

    def export_jsonl(self) -> str:
        """Export the chain as JSON Lines with a trailing digest."""
        ...

    def verify_export(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        """Export the chain and verify the export round-trips, optionally against an anchor."""
        ...


class InMemoryAuditStore:
    """Thread-safe, in-memory audit chain."""

    def __init__(self) -> None:
        self._records: list[AuditRecord] = []
        self._lock = threading.Lock()

    def append(self, event: AuditEvent) -> AuditRecord:
        if not isinstance(event, AuditEvent):
            raise InvariantViolationError(
                "audit stores only accept AuditEvent instances",
                code="invalid_audit_event",
            )
        with self._lock:
            previous = self._records[-1].record_hash if self._records else GENESIS_HASH
            record = AuditRecord.create(
                sequence=len(self._records) + 1, previous_hash=previous, event=event
            )
            self._records.append(record)
            return record

    def emit(self, event: AuditEvent) -> None:
        self.append(event)

    def get(self, sequence: int) -> AuditRecord:
        with self._lock:
            if 1 <= sequence <= len(self._records):
                return self._records[sequence - 1]
        raise NotFoundError(
            f"no audit record at sequence {sequence}",
            code="audit_record_not_found",
            details={"sequence": sequence},
        )

    def records(self) -> tuple[AuditRecord, ...]:
        with self._lock:
            return tuple(self._records)

    def query(
        self,
        *,
        correlation_id: str | None = None,
        tenant: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[AuditRecord, ...]:
        return tuple(
            r
            for r in self.records()
            if _matches(
                r.event,
                correlation_id=correlation_id,
                tenant=tenant,
                subject_type=subject_type,
                subject_id=subject_id,
                actor=actor,
                action=action,
                start=start,
                end=end,
            )
        )

    def count(self) -> int:
        with self._lock:
            return len(self._records)

    def head_hash(self) -> str:
        with self._lock:
            return self._records[-1].record_hash if self._records else GENESIS_HASH

    def verify_chain(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        return verify_records(
            self.records(), expected_head=expected_head, expected_count=expected_count
        )

    def export_jsonl(self) -> str:
        return export_jsonl(self.records())

    def verify_export(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        return verify_export(
            self.export_jsonl(), expected_head=expected_head, expected_count=expected_count
        )


_COLUMNS = (
    "sequence, previous_hash, record_hash, correlation_id, tenant, subject_type, "
    "subject_id, actor, action, timestamp, document"
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_records (
    sequence INTEGER PRIMARY KEY,
    previous_hash TEXT NOT NULL,
    record_hash TEXT NOT NULL UNIQUE,
    correlation_id TEXT NOT NULL,
    tenant TEXT,
    subject_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_records_correlation ON audit_records (correlation_id);
CREATE INDEX IF NOT EXISTS audit_records_tenant ON audit_records (tenant);
CREATE INDEX IF NOT EXISTS audit_records_subject ON audit_records (subject_type, subject_id);
CREATE INDEX IF NOT EXISTS audit_records_actor ON audit_records (actor);
CREATE INDEX IF NOT EXISTS audit_records_action ON audit_records (action);
CREATE INDEX IF NOT EXISTS audit_records_time ON audit_records (timestamp);
CREATE TRIGGER IF NOT EXISTS audit_records_no_update
    BEFORE UPDATE ON audit_records
    BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;
CREATE TRIGGER IF NOT EXISTS audit_records_no_delete
    BEFORE DELETE ON audit_records
    BEGIN SELECT RAISE(ABORT, 'audit_append_only'); END;
"""


class SqliteAuditStore:
    """Durable audit chain on stdlib ``sqlite3``; safe to reopen and share across threads.

    Database triggers abort any ``UPDATE`` or ``DELETE``, so even direct SQL cannot rewrite
    or remove a record through this connection. Every load re-parses the stored event and
    cross-checks it against the indexed columns, so a tampered row is caught as corruption.
    """

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=30000")
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _load(self, row: tuple[Any, ...]) -> AuditRecord:
        (
            sequence,
            previous_hash,
            record_hash,
            correlation_id,
            tenant,
            subject_type,
            subject_id,
            actor,
            action,
            _timestamp,
            document,
        ) = row
        try:
            event = AuditEvent.from_json(document)
            record = AuditRecord.create(sequence=sequence, previous_hash=previous_hash, event=event)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored audit record {sequence} is corrupt or was tampered with",
                code="audit_record_corrupt",
                details={"sequence": sequence, "errors": exc.details.get("errors", [])},
            ) from exc
        # Cross-check the indexed columns against the parsed event. The record hash is
        # deliberately *not* forced to match here; verify_chain reports a mismatch with the
        # first bad sequence number rather than raising on load.
        if (
            event.correlation_id,
            event.tenant,
            event.subject_type,
            event.subject_id,
            event.actor,
            event.action,
        ) != (correlation_id, tenant, subject_type, subject_id, actor, action):
            raise InvariantViolationError(
                f"stored audit record {sequence} is corrupt or was tampered with",
                code="audit_record_corrupt",
                details={"sequence": sequence},
            )
        return AuditRecord(
            sequence=sequence,
            previous_hash=previous_hash,
            record_hash=record_hash,
            event=record.event,
        )

    def _row(self, record: AuditRecord) -> tuple[object, ...]:
        event = record.event
        return (
            record.sequence,
            record.previous_hash,
            record.record_hash,
            event.correlation_id,
            event.tenant,
            event.subject_type,
            event.subject_id,
            event.actor,
            event.action,
            utc_iso(event.timestamp),
            event.model_dump_json(),
        )

    def append(self, event: AuditEvent) -> AuditRecord:
        if not isinstance(event, AuditEvent):
            raise InvariantViolationError(
                "audit stores only accept AuditEvent instances",
                code="invalid_audit_event",
            )
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT sequence, record_hash FROM audit_records ORDER BY sequence DESC LIMIT 1"
                ).fetchone()
                previous = row[1] if row else GENESIS_HASH
                sequence = (row[0] if row else 0) + 1
                record = AuditRecord.create(sequence=sequence, previous_hash=previous, event=event)
                self._db.execute(
                    f"INSERT INTO audit_records ({_COLUMNS}) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    self._row(record),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return record

    def emit(self, event: AuditEvent) -> None:
        self.append(event)

    def get(self, sequence: int) -> AuditRecord:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM audit_records WHERE sequence = ?", (sequence,)
            ).fetchone()
        if row is None:
            raise NotFoundError(
                f"no audit record at sequence {sequence}",
                code="audit_record_not_found",
                details={"sequence": sequence},
            )
        return self._load(row)

    def _select(self, where: str, params: list[object]) -> tuple[AuditRecord, ...]:
        clause = f" WHERE {where}" if where else ""
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM audit_records{clause} ORDER BY sequence ASC", params
            ).fetchall()
        return tuple(self._load(row) for row in rows)

    def records(self) -> tuple[AuditRecord, ...]:
        return self._select("", [])

    def query(
        self,
        *,
        correlation_id: str | None = None,
        tenant: str | None = None,
        subject_type: str | None = None,
        subject_id: str | None = None,
        actor: str | None = None,
        action: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[AuditRecord, ...]:
        clauses: list[str] = []
        params: list[object] = []
        for column, value in (
            ("correlation_id", correlation_id),
            ("tenant", tenant),
            ("subject_type", subject_type),
            ("subject_id", subject_id),
            ("actor", actor),
            ("action", action),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(utc_iso(start))
        if end is not None:
            clauses.append("timestamp < ?")
            params.append(utc_iso(end))
        return self._select(" AND ".join(clauses), params)

    def count(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT COUNT(*) FROM audit_records").fetchone()
        return int(row[0])

    def head_hash(self) -> str:
        with self._lock:
            row = self._db.execute(
                "SELECT record_hash FROM audit_records ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
        return row[0] if row else GENESIS_HASH

    def verify_chain(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        """Verify the chain from raw rows without ever raising.

        Reads every row in sequence order and reports the first that fails any check:
        an unparseable or column-divergent event (a tampered row), a sequence gap (a
        removed, inserted or reordered row), a broken link, or a hash mismatch. This is
        the detection path; :meth:`records` and :meth:`get` instead raise on corruption so
        ordinary reads fail closed.

        Removing the tail of the chain cannot be detected from the rows alone (it looks
        like a shorter chain); pass ``expected_head``/``expected_count`` from an external
        anchor to catch it.
        """
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM audit_records ORDER BY sequence ASC"
            ).fetchall()
        records: list[AuditRecord] = []
        for row in rows:
            sequence = row[0]
            try:
                records.append(self._load(row))
            except InvariantViolationError as exc:
                return ChainVerification(
                    ok=False,
                    checked=len(records),
                    head_hash=records[-1].record_hash if records else GENESIS_HASH,
                    first_bad_sequence=sequence if isinstance(sequence, int) else None,
                    code="audit_record_corrupt",
                    reason=str(exc),
                )
        return verify_records(
            tuple(records), expected_head=expected_head, expected_count=expected_count
        )

    def export_jsonl(self) -> str:
        return export_jsonl(self.records())

    def verify_export(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        return verify_export(
            self.export_jsonl(), expected_head=expected_head, expected_count=expected_count
        )
