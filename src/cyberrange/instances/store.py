"""Instance stores: a protocol with in-memory and sqlite implementations (task T53).

Both enforce the same rules themselves, not only the service above them:

* ``add`` refuses an existing ID and a second instance for the same ``(tenant, owner,
  idempotency_key)`` (the unique key is what makes a repeated launch return the first one);
* ``update`` never changes identity (ID, tenant, owner, scenario, reservation, creation);
* reads are always tenant-scoped where a tenant is named;
* events are append-only with a per-instance sequence assigned by the store, from 1.

Every sqlite load re-validates the record and cross-checks the indexed columns.
"""

from __future__ import annotations

import sqlite3
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import ConflictError, DomainValidationError, InvariantViolationError
from cyberrange.instances.errors import InstanceNotFoundError
from cyberrange.instances.models import EventKind, Instance, InstanceEvent

_IDENTITY = ("id", "tenant", "owner", "scenario_id", "reservation_id", "created_at", "created_by")


@runtime_checkable
class InstanceStore(Protocol):
    def add(self, instance: Instance) -> Instance:
        """Insert; returns the stored instance. An existing ID is a ``ConflictError``. A second
        instance with the same ``(tenant, owner, idempotency_key)`` returns the **first** one
        unchanged (idempotent launch)."""
        ...

    def get(self, instance_id: str) -> Instance:
        """The instance or ``InstanceNotFoundError``."""
        ...

    def update(self, instance: Instance) -> None:
        """Replace the stored instance (identity fields must not change)."""
        ...

    def all(self) -> tuple[Instance, ...]:
        """Every instance of every tenant (for the expiry sweep and usage index only)."""
        ...

    def list(self, *, tenant: str, scenario_id: str | None = None) -> tuple[Instance, ...]:
        """The tenant's instances (every state), ordered by creation time then ID."""
        ...

    def find_by_reservation(self, reservation_id: str) -> Instance | None: ...

    def find_by_key(self, *, tenant: str, owner: str, key: str) -> Instance | None: ...

    def append_event(
        self,
        instance_id: str,
        *,
        at: Any,
        kind: EventKind,
        name: str,
        data: dict[str, Any] | None = None,
    ) -> InstanceEvent:
        """Record one event; the store assigns the next per-instance sequence."""
        ...

    def events(
        self, instance_id: str, *, after: int = 0, limit: int = 500
    ) -> tuple[InstanceEvent, ...]:
        """Events with ``seq > after``, in sequence order, at most ``limit``."""
        ...

    def close(self) -> None: ...


def _check_update(stored: Instance, new: Instance) -> None:
    for name in _IDENTITY:
        if getattr(stored, name) != getattr(new, name):
            raise ConflictError(
                f"instance {stored.id}: {name} cannot change",
                code="instance_identity_changed",
                details={"instance_id": stored.id, "field": name},
            )


def _not_found() -> InstanceNotFoundError:
    return InstanceNotFoundError("instance not found", details={})


def _sort_key(instance: Instance) -> tuple[object, str]:
    return (instance.created_at, instance.id)


class InMemoryInstanceStore:
    """Thread-safe in-memory store."""

    def __init__(self) -> None:
        self._items: dict[str, Instance] = {}
        self._events: dict[str, list[InstanceEvent]] = defaultdict(list)
        self._lock = threading.RLock()

    def add(self, instance: Instance) -> Instance:
        with self._lock:
            if instance.id in self._items:
                raise ConflictError(
                    f"instance {instance.id} already exists",
                    code="instance_exists",
                    details={"instance_id": instance.id},
                )
            if instance.idempotency_key is not None:
                first = self.find_by_key(
                    tenant=instance.tenant, owner=instance.owner, key=instance.idempotency_key
                )
                if first is not None:
                    return first
            self._items[instance.id] = instance
            return instance

    def get(self, instance_id: str) -> Instance:
        with self._lock:
            try:
                return self._items[instance_id]
            except KeyError:
                raise _not_found() from None

    def update(self, instance: Instance) -> None:
        with self._lock:
            _check_update(self.get(instance.id), instance)
            self._items[instance.id] = instance

    def all(self) -> tuple[Instance, ...]:
        with self._lock:
            return tuple(sorted(self._items.values(), key=_sort_key))

    def list(self, *, tenant: str, scenario_id: str | None = None) -> tuple[Instance, ...]:
        with self._lock:
            found = [
                i
                for i in self._items.values()
                if i.tenant == tenant and (scenario_id is None or i.scenario_id == scenario_id)
            ]
        return tuple(sorted(found, key=_sort_key))

    def find_by_reservation(self, reservation_id: str) -> Instance | None:
        with self._lock:
            return next(
                (i for i in self._items.values() if i.reservation_id == reservation_id), None
            )

    def find_by_key(self, *, tenant: str, owner: str, key: str) -> Instance | None:
        with self._lock:
            return next(
                (
                    i
                    for i in self._items.values()
                    if (i.tenant, i.owner, i.idempotency_key) == (tenant, owner, key)
                ),
                None,
            )

    def append_event(
        self,
        instance_id: str,
        *,
        at: Any,
        kind: EventKind,
        name: str,
        data: dict[str, Any] | None = None,
    ) -> InstanceEvent:
        with self._lock:
            log = self._events[instance_id]
            event = InstanceEvent.parse(
                {
                    "instance_id": instance_id,
                    "seq": len(log) + 1,
                    "at": at,
                    "kind": kind,
                    "name": name,
                    "data": data or {},
                }
            )
            log.append(event)
            return event

    def events(
        self, instance_id: str, *, after: int = 0, limit: int = 500
    ) -> tuple[InstanceEvent, ...]:
        with self._lock:
            return tuple(self._events.get(instance_id, [])[after : after + limit])

    def close(self) -> None:
        return None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS instances (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    owner TEXT NOT NULL,
    scenario_id TEXT NOT NULL,
    reservation_id TEXT NOT NULL UNIQUE,
    idempotency_key TEXT,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS instances_tenant ON instances (tenant, created_at, id);
CREATE UNIQUE INDEX IF NOT EXISTS instances_key
    ON instances (tenant, owner, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE TABLE IF NOT EXISTS instance_events (
    instance_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (instance_id, seq)
);
"""
_COLUMNS = "id, tenant, owner, scenario_id, reservation_id, document"


class SqliteInstanceStore:
    """Durable store on stdlib ``sqlite3``; safe to reopen and to share between threads."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _load(self, row: tuple[Any, ...]) -> Instance:
        instance_id, tenant, owner, scenario_id, reservation_id, document = row
        try:
            instance = Instance.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored instance {instance_id} is corrupt or was tampered with",
                code="instance_corrupt",
                details={"instance_id": instance_id, "errors": exc.details.get("errors", [])},
            ) from exc
        if (
            instance.id,
            instance.tenant,
            instance.owner,
            instance.scenario_id,
            instance.reservation_id,
        ) != (instance_id, tenant, owner, scenario_id, reservation_id):
            raise InvariantViolationError(
                f"stored instance {instance_id} is corrupt or was tampered with",
                code="instance_corrupt",
                details={"instance_id": instance_id},
            )
        return instance

    def _begin(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def add(self, instance: Instance) -> Instance:
        with self._lock:
            self._begin()
            try:
                if self._db.execute(
                    "SELECT 1 FROM instances WHERE id = ?", (instance.id,)
                ).fetchone():
                    raise ConflictError(
                        f"instance {instance.id} already exists",
                        code="instance_exists",
                        details={"instance_id": instance.id},
                    )
                if instance.idempotency_key is not None:
                    first = self.find_by_key(
                        tenant=instance.tenant, owner=instance.owner, key=instance.idempotency_key
                    )
                    if first is not None:
                        self._db.execute("ROLLBACK")
                        return first
                self._db.execute(
                    "INSERT INTO instances (id, tenant, owner, scenario_id, reservation_id, "
                    "idempotency_key, created_at, document) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        instance.id,
                        instance.tenant,
                        instance.owner,
                        instance.scenario_id,
                        instance.reservation_id,
                        instance.idempotency_key,
                        instance.to_data()["created_at"],
                        instance.model_dump_json(),
                    ),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return instance

    def get(self, instance_id: str) -> Instance:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM instances WHERE id = ?", (instance_id,)
            ).fetchone()
        if row is None:
            raise _not_found()
        return self._load(row)

    def update(self, instance: Instance) -> None:
        with self._lock:
            self._begin()
            try:
                _check_update(self.get(instance.id), instance)
                self._db.execute(
                    "UPDATE instances SET document = ? WHERE id = ?",
                    (instance.model_dump_json(), instance.id),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def all(self) -> tuple[Instance, ...]:
        with self._lock:
            rows = self._db.execute(f"SELECT {_COLUMNS} FROM instances").fetchall()
        return tuple(sorted((self._load(r) for r in rows), key=_sort_key))

    def list(self, *, tenant: str, scenario_id: str | None = None) -> tuple[Instance, ...]:
        query = f"SELECT {_COLUMNS} FROM instances WHERE tenant = ?"
        params: list[Any] = [tenant]
        if scenario_id is not None:
            query += " AND scenario_id = ?"
            params.append(scenario_id)
        with self._lock:
            rows = self._db.execute(query, params).fetchall()
        return tuple(sorted((self._load(r) for r in rows), key=_sort_key))

    def find_by_reservation(self, reservation_id: str) -> Instance | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM instances WHERE reservation_id = ?", (reservation_id,)
            ).fetchone()
        return None if row is None else self._load(row)

    def find_by_key(self, *, tenant: str, owner: str, key: str) -> Instance | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM instances "
                "WHERE tenant = ? AND owner = ? AND idempotency_key = ?",
                (tenant, owner, key),
            ).fetchone()
        return None if row is None else self._load(row)

    def append_event(
        self,
        instance_id: str,
        *,
        at: Any,
        kind: EventKind,
        name: str,
        data: dict[str, Any] | None = None,
    ) -> InstanceEvent:
        with self._lock:
            self._begin()
            try:
                row = self._db.execute(
                    "SELECT COALESCE(MAX(seq), 0) FROM instance_events WHERE instance_id = ?",
                    (instance_id,),
                ).fetchone()
                event = InstanceEvent.parse(
                    {
                        "instance_id": instance_id,
                        "seq": int(row[0]) + 1,
                        "at": at,
                        "kind": kind,
                        "name": name,
                        "data": data or {},
                    }
                )
                self._db.execute(
                    "INSERT INTO instance_events (instance_id, seq, document) VALUES (?, ?, ?)",
                    (instance_id, event.seq, event.model_dump_json()),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")
            return event

    def events(
        self, instance_id: str, *, after: int = 0, limit: int = 500
    ) -> tuple[InstanceEvent, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT document FROM instance_events WHERE instance_id = ? AND seq > ? "
                "ORDER BY seq LIMIT ?",
                (instance_id, after, limit),
            ).fetchall()
        return tuple(InstanceEvent.from_json(r[0]) for r in rows)
