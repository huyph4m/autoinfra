"""Inventory stores: reservations and allocations, with atomic transactions.

A service does every check-and-allocate inside one :meth:`InventoryStore.transaction`:
reads see a consistent snapshot, writes are staged, and either all of them become
visible on success or none do (any exception rolls back). The in-memory store holds a
lock for the whole transaction; the sqlite store uses ``BEGIN IMMEDIATE`` so writers on
different connections (threads or processes sharing the file) are serialised by sqlite.

The sqlite schema also enforces, independently of the services:

* one reservation per ``(tenant, idempotency_key)``;
* one live allocation per ``(reservation, kind, purpose)`` and per ``(site, kind, value)``.

Every load re-validates the stored document and cross-checks it against its indexed
columns, so tampered rows are reported rather than trusted.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.domain import ConflictError, DomainValidationError, InvariantViolationError
from cyberrange.inventory.records import (
    Allocation,
    AllocationKind,
    ReservationRecord,
    ReservationState,
)


@runtime_checkable
class InventoryTransaction(Protocol):
    """Reads and staged writes inside one atomic unit."""

    def get_reservation(self, reservation_id: str) -> ReservationRecord | None: ...

    def find_by_idempotency_key(self, tenant: str, key: str) -> ReservationRecord | None: ...

    def reservations(
        self,
        *,
        tenant: str | None = None,
        site: str | None = None,
        state: ReservationState | None = None,
    ) -> tuple[ReservationRecord, ...]:
        """Matching reservations ordered by ID."""
        ...

    def insert_reservation(self, record: ReservationRecord) -> None:
        """Insert a new reservation; an existing ID is a conflict (never an upsert)."""
        ...

    def update_reservation(self, record: ReservationRecord) -> None:
        """Replace an existing reservation; its ID, tenant and site must be unchanged."""
        ...

    def get_allocation(self, allocation_id: str) -> Allocation | None: ...

    def allocations(
        self,
        *,
        site: str | None = None,
        reservation_id: str | None = None,
        kind: AllocationKind | None = None,
        live_only: bool = True,
    ) -> tuple[Allocation, ...]:
        """Matching allocations ordered by ID."""
        ...

    def insert_allocation(self, allocation: Allocation) -> None:
        """Insert a new allocation; an existing ID is a conflict (never an upsert)."""
        ...

    def update_allocation(self, allocation: Allocation) -> None:
        """Replace an existing allocation; its ID, reservation, site and tenant are fixed."""
        ...


@runtime_checkable
class InventoryStore(Protocol):
    """Persistence for reservations and allocations."""

    def transaction(self) -> AbstractContextManager[InventoryTransaction]:
        """An atomic unit: committed when the block exits normally, rolled back otherwise."""
        ...


def _id_collision(kind: str, entity_id: str) -> ConflictError:
    return ConflictError(
        f"{kind} id {entity_id} already exists",
        code="id_collision",
        details={"id": entity_id, "kind": kind},
    )


def _check_idempotency_unique(
    records: dict[str, ReservationRecord], record: ReservationRecord
) -> None:
    key = record.reservation.idempotency_key
    if key is None:
        return
    for other in records.values():
        if (
            other.id != record.id
            and other.tenant == record.tenant
            and other.reservation.idempotency_key == key
        ):
            raise ConflictError(
                "idempotency key already used by another reservation",
                code="idempotency_key_taken",
                details={"reservation_id": other.id},
            )


def _check_allocation_unique(allocs: dict[str, Allocation], alloc: Allocation) -> None:
    if not alloc.is_live:
        return
    for other in allocs.values():
        if other.id == alloc.id or not other.is_live:
            continue
        if (other.reservation_id, other.kind, other.purpose) == (
            alloc.reservation_id,
            alloc.kind,
            alloc.purpose,
        ):
            raise ConflictError(
                "duplicate live allocation purpose",
                code="allocation_purpose_taken",
                details={"allocation_id": other.id},
            )
        if (other.site, other.kind, other.value) == (alloc.site, alloc.kind, alloc.value):
            raise ConflictError(
                f"{alloc.kind.value} {alloc.value} is already allocated",
                code="allocation_value_taken",
                details={"allocation_id": other.id},
            )


class _MemoryTransaction:
    def __init__(
        self, reservations: dict[str, ReservationRecord], allocations: dict[str, Allocation]
    ) -> None:
        self.reservation_map = dict(reservations)
        self.allocation_map = dict(allocations)

    def get_reservation(self, reservation_id: str) -> ReservationRecord | None:
        return self.reservation_map.get(reservation_id)

    def find_by_idempotency_key(self, tenant: str, key: str) -> ReservationRecord | None:
        for record in self.reservation_map.values():
            if record.tenant == tenant and record.reservation.idempotency_key == key:
                return record
        return None

    def reservations(
        self,
        *,
        tenant: str | None = None,
        site: str | None = None,
        state: ReservationState | None = None,
    ) -> tuple[ReservationRecord, ...]:
        found = [
            r
            for r in self.reservation_map.values()
            if (tenant is None or r.tenant == tenant)
            and (site is None or r.reservation.site == site)
            and (state is None or r.state is state)
        ]
        return tuple(sorted(found, key=lambda r: r.id))

    def insert_reservation(self, record: ReservationRecord) -> None:
        if not isinstance(record, ReservationRecord):
            raise InvariantViolationError("expected a ReservationRecord", code="invalid_record")
        if record.id in self.reservation_map:
            raise _id_collision("reservation", record.id)
        _check_idempotency_unique(self.reservation_map, record)
        self.reservation_map[record.id] = record

    def update_reservation(self, record: ReservationRecord) -> None:
        if not isinstance(record, ReservationRecord):
            raise InvariantViolationError("expected a ReservationRecord", code="invalid_record")
        existing = self.reservation_map.get(record.id)
        if existing is None:
            raise InvariantViolationError(
                f"reservation {record.id} does not exist",
                code="update_missing",
                details={"reservation_id": record.id},
            )
        if (existing.tenant, existing.site) != (record.tenant, record.site):
            raise InvariantViolationError(
                f"reservation {record.id} tenant or site changed on update",
                code="immutable_identity",
                details={"reservation_id": record.id},
            )
        _check_idempotency_unique(self.reservation_map, record)
        self.reservation_map[record.id] = record

    def get_allocation(self, allocation_id: str) -> Allocation | None:
        return self.allocation_map.get(allocation_id)

    def allocations(
        self,
        *,
        site: str | None = None,
        reservation_id: str | None = None,
        kind: AllocationKind | None = None,
        live_only: bool = True,
    ) -> tuple[Allocation, ...]:
        found = [
            a
            for a in self.allocation_map.values()
            if (site is None or a.site == site)
            and (reservation_id is None or a.reservation_id == reservation_id)
            and (kind is None or a.kind is kind)
            and (not live_only or a.is_live)
        ]
        return tuple(sorted(found, key=lambda a: a.id))

    def insert_allocation(self, allocation: Allocation) -> None:
        if not isinstance(allocation, Allocation):
            raise InvariantViolationError("expected an Allocation", code="invalid_record")
        if allocation.id in self.allocation_map:
            raise _id_collision("allocation", allocation.id)
        _check_allocation_unique(self.allocation_map, allocation)
        self.allocation_map[allocation.id] = allocation

    def update_allocation(self, allocation: Allocation) -> None:
        if not isinstance(allocation, Allocation):
            raise InvariantViolationError("expected an Allocation", code="invalid_record")
        existing = self.allocation_map.get(allocation.id)
        if existing is None:
            raise InvariantViolationError(
                f"allocation {allocation.id} does not exist",
                code="update_missing",
                details={"allocation_id": allocation.id},
            )
        if (existing.reservation_id, existing.site, existing.tenant) != (
            allocation.reservation_id,
            allocation.site,
            allocation.tenant,
        ):
            raise InvariantViolationError(
                f"allocation {allocation.id} reservation, site or tenant changed on update",
                code="immutable_identity",
                details={"allocation_id": allocation.id},
            )
        _check_allocation_unique(self.allocation_map, allocation)
        self.allocation_map[allocation.id] = allocation


class InMemoryInventoryStore:
    """Thread-safe in-memory store; a transaction holds the store lock until it ends."""

    def __init__(self) -> None:
        self._reservations: dict[str, ReservationRecord] = {}
        self._allocations: dict[str, Allocation] = {}
        self._lock = threading.RLock()

    @contextmanager
    def transaction(self) -> Iterator[InventoryTransaction]:
        with self._lock:
            txn = _MemoryTransaction(self._reservations, self._allocations)
            yield txn
            # Only reached without an exception: publish the staged state at once.
            self._reservations = txn.reservation_map
            self._allocations = txn.allocation_map


_SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory_reservations (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    site TEXT NOT NULL,
    state TEXT NOT NULL,
    idempotency_key TEXT,
    request_hash TEXT NOT NULL,
    document TEXT NOT NULL,
    UNIQUE (tenant, idempotency_key)
);
CREATE INDEX IF NOT EXISTS inventory_reservations_site
    ON inventory_reservations (site, state);
CREATE TABLE IF NOT EXISTS inventory_allocations (
    id TEXT PRIMARY KEY,
    reservation_id TEXT NOT NULL REFERENCES inventory_reservations (id),
    site TEXT NOT NULL,
    kind TEXT NOT NULL,
    purpose TEXT NOT NULL,
    value TEXT NOT NULL,
    live INTEGER NOT NULL,
    document TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS inventory_allocations_live_purpose
    ON inventory_allocations (reservation_id, kind, purpose) WHERE live = 1;
CREATE UNIQUE INDEX IF NOT EXISTS inventory_allocations_live_value
    ON inventory_allocations (site, kind, value) WHERE live = 1;
CREATE INDEX IF NOT EXISTS inventory_allocations_site
    ON inventory_allocations (site, kind, live);
"""

_RES_COLUMNS = "id, tenant, site, state, idempotency_key, request_hash, document"
_ALLOC_COLUMNS = "id, reservation_id, site, kind, purpose, value, live, document"


def _corrupt(kind: str, entity_id: str, exc: Exception | None = None) -> InvariantViolationError:
    details: dict[str, object] = {"id": entity_id}
    if isinstance(exc, DomainValidationError):
        details["errors"] = exc.details.get("errors", [])
    return InvariantViolationError(
        f"stored {kind} {entity_id} is corrupt or was tampered with",
        code=f"{kind}_corrupt",
        details=details,
    )


class _SqliteTransaction:
    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    # ------------------------------------------------------------ reservations

    @staticmethod
    def _load_reservation(row: tuple[object, ...]) -> ReservationRecord:
        rid = str(row[0])
        try:
            record = ReservationRecord.from_json(str(row[6]))
        except DomainValidationError as exc:
            raise _corrupt("reservation", rid, exc) from exc
        if (
            record.id,
            record.tenant,
            record.site,
            record.state.value,
            record.reservation.idempotency_key,
            record.request_hash,
        ) != tuple(row[:6]):
            raise _corrupt("reservation", rid)
        return record

    def get_reservation(self, reservation_id: str) -> ReservationRecord | None:
        row = self._db.execute(
            f"SELECT {_RES_COLUMNS} FROM inventory_reservations WHERE id = ?", (reservation_id,)
        ).fetchone()
        return None if row is None else self._load_reservation(row)

    def find_by_idempotency_key(self, tenant: str, key: str) -> ReservationRecord | None:
        row = self._db.execute(
            f"SELECT {_RES_COLUMNS} FROM inventory_reservations "
            "WHERE tenant = ? AND idempotency_key = ?",
            (tenant, key),
        ).fetchone()
        return None if row is None else self._load_reservation(row)

    def reservations(
        self,
        *,
        tenant: str | None = None,
        site: str | None = None,
        state: ReservationState | None = None,
    ) -> tuple[ReservationRecord, ...]:
        clauses, params = [], []
        for column, value in (
            ("tenant", tenant),
            ("site", site),
            ("state", state.value if state is not None else None),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._db.execute(
            f"SELECT {_RES_COLUMNS} FROM inventory_reservations{where} ORDER BY id", params
        ).fetchall()
        return tuple(self._load_reservation(row) for row in rows)

    def insert_reservation(self, record: ReservationRecord) -> None:
        if not isinstance(record, ReservationRecord):
            raise InvariantViolationError("expected a ReservationRecord", code="invalid_record")
        if self.get_reservation(record.id) is not None:
            raise _id_collision("reservation", record.id)
        try:
            self._db.execute(
                f"INSERT INTO inventory_reservations ({_RES_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    record.id,
                    record.tenant,
                    record.site,
                    record.state.value,
                    record.reservation.idempotency_key,
                    record.request_hash,
                    record.model_dump_json(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            # The id was just checked absent inside this serialised transaction, so the
            # only remaining constraint is UNIQUE (tenant, idempotency_key).
            raise ConflictError(
                "idempotency key already used by another reservation",
                code="idempotency_key_taken",
                details={"reservation_id": record.id},
            ) from exc

    def update_reservation(self, record: ReservationRecord) -> None:
        if not isinstance(record, ReservationRecord):
            raise InvariantViolationError("expected a ReservationRecord", code="invalid_record")
        existing = self.get_reservation(record.id)
        if existing is None:
            raise InvariantViolationError(
                f"reservation {record.id} does not exist",
                code="update_missing",
                details={"reservation_id": record.id},
            )
        if (existing.tenant, existing.site) != (record.tenant, record.site):
            raise InvariantViolationError(
                f"reservation {record.id} tenant or site changed on update",
                code="immutable_identity",
                details={"reservation_id": record.id},
            )
        self._db.execute(
            "UPDATE inventory_reservations SET state = ?, idempotency_key = ?, "
            "request_hash = ?, document = ? WHERE id = ?",
            (
                record.state.value,
                record.reservation.idempotency_key,
                record.request_hash,
                record.model_dump_json(),
                record.id,
            ),
        )

    # ------------------------------------------------------------- allocations

    @staticmethod
    def _load_allocation(row: tuple[object, ...]) -> Allocation:
        aid = str(row[0])
        try:
            alloc = Allocation.from_json(str(row[7]))
        except DomainValidationError as exc:
            raise _corrupt("allocation", aid, exc) from exc
        if (
            alloc.id,
            alloc.reservation_id,
            alloc.site,
            alloc.kind.value,
            alloc.purpose,
            alloc.value,
            int(alloc.is_live),
        ) != tuple(row[:7]):
            raise _corrupt("allocation", aid)
        return alloc

    def get_allocation(self, allocation_id: str) -> Allocation | None:
        row = self._db.execute(
            f"SELECT {_ALLOC_COLUMNS} FROM inventory_allocations WHERE id = ?", (allocation_id,)
        ).fetchone()
        return None if row is None else self._load_allocation(row)

    def allocations(
        self,
        *,
        site: str | None = None,
        reservation_id: str | None = None,
        kind: AllocationKind | None = None,
        live_only: bool = True,
    ) -> tuple[Allocation, ...]:
        clauses, params = [], []
        for column, value in (
            ("site", site),
            ("reservation_id", reservation_id),
            ("kind", kind.value if kind is not None else None),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        if live_only:
            clauses.append("live = 1")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._db.execute(
            f"SELECT {_ALLOC_COLUMNS} FROM inventory_allocations{where} ORDER BY id", params
        ).fetchall()
        return tuple(self._load_allocation(row) for row in rows)

    def insert_allocation(self, allocation: Allocation) -> None:
        if not isinstance(allocation, Allocation):
            raise InvariantViolationError("expected an Allocation", code="invalid_record")
        if self.get_allocation(allocation.id) is not None:
            raise _id_collision("allocation", allocation.id)
        try:
            self._db.execute(
                f"INSERT INTO inventory_allocations ({_ALLOC_COLUMNS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    allocation.id,
                    allocation.reservation_id,
                    allocation.site,
                    allocation.kind.value,
                    allocation.purpose,
                    allocation.value,
                    int(allocation.is_live),
                    allocation.model_dump_json(),
                ),
            )
        except sqlite3.IntegrityError as exc:
            # The id was just checked absent inside this serialised transaction, so the
            # remaining constraints are the live-purpose and live-value unique indexes.
            if "inventory_allocations.purpose" in str(exc):
                raise ConflictError(
                    "duplicate live allocation purpose",
                    code="allocation_purpose_taken",
                    details={"allocation_id": allocation.id},
                ) from exc
            raise ConflictError(
                f"{allocation.kind.value} {allocation.value} is already allocated",
                code="allocation_value_taken",
                details={"allocation_id": allocation.id},
            ) from exc

    def update_allocation(self, allocation: Allocation) -> None:
        if not isinstance(allocation, Allocation):
            raise InvariantViolationError("expected an Allocation", code="invalid_record")
        existing = self.get_allocation(allocation.id)
        if existing is None:
            raise InvariantViolationError(
                f"allocation {allocation.id} does not exist",
                code="update_missing",
                details={"allocation_id": allocation.id},
            )
        if (existing.reservation_id, existing.site, existing.tenant) != (
            allocation.reservation_id,
            allocation.site,
            allocation.tenant,
        ):
            raise InvariantViolationError(
                f"allocation {allocation.id} reservation, site or tenant changed on update",
                code="immutable_identity",
                details={"allocation_id": allocation.id},
            )
        self._db.execute(
            "UPDATE inventory_allocations SET live = ?, document = ? WHERE id = ?",
            (int(allocation.is_live), allocation.model_dump_json(), allocation.id),
        )


class SqliteInventoryStore:
    """Durable store on stdlib ``sqlite3``.

    Safe to share between threads (one connection guarded by a lock) and to open several
    times on the same file (``BEGIN IMMEDIATE`` serialises writers; ``timeout`` bounds the
    wait for the database lock).
    """

    def __init__(self, path: str | Path, *, timeout: float = 30.0) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(
            str(path), isolation_level=None, check_same_thread=False, timeout=timeout
        )
        with self._lock:
            self._db.execute("PRAGMA foreign_keys = ON")
            self._db.execute("BEGIN IMMEDIATE")
            try:
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        self._db.execute(statement)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def transaction(self) -> Iterator[InventoryTransaction]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield _SqliteTransaction(self._db)
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
