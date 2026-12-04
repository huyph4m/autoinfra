"""Connection stores: a Protocol with in-memory and sqlite implementations (task T46).

Records are the JSON of a :class:`Connection`, which by construction holds no secret value.
Names are unique per owner scope (a tenant, or the platform), case-insensitively. Updates are
optimistic: ``update`` needs the revision the caller read.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.connections.models import Connection
from cyberrange.domain import ConflictError, NotFoundError


def _scope_key(connection: Connection) -> str:
    return connection.tenant or "*platform*"


def _name_clash() -> ConflictError:
    return ConflictError("a connection with this name already exists", code="connection_name_taken")


def _stale(current: int) -> ConflictError:
    return ConflictError(
        "the connection was changed by someone else",
        code="connection_revision_conflict",
        details={"current_revision": current},
    )


@runtime_checkable
class ConnectionStore(Protocol):
    def add(self, connection: Connection) -> None: ...
    def get(self, connection_id: str) -> Connection:
        """Raises :class:`NotFoundError`."""
        ...

    def update(self, connection: Connection, *, expected_revision: int) -> None:
        """Replace the record if its stored revision is ``expected_revision``."""
        ...

    def delete(self, connection_id: str) -> None: ...
    def list_all(self) -> tuple[Connection, ...]:
        """Every record, sorted by name then ID. Tenant scoping is the service's job."""
        ...

    def close(self) -> None: ...


class InMemoryConnectionStore:
    def __init__(self) -> None:
        self._rows: dict[str, Connection] = {}
        self._lock = threading.RLock()

    def add(self, connection: Connection) -> None:
        with self._lock:
            if connection.id in self._rows:
                raise ConflictError("connection exists", code="connection_exists")
            key = (_scope_key(connection), connection.name.lower())
            if any((_scope_key(c), c.name.lower()) == key for c in self._rows.values()):
                raise _name_clash()
            self._rows[connection.id] = connection

    def get(self, connection_id: str) -> Connection:
        with self._lock:
            row = self._rows.get(connection_id)
        if row is None:
            raise NotFoundError("connection not found", code="connection_not_found")
        return row

    def update(self, connection: Connection, *, expected_revision: int) -> None:
        with self._lock:
            current = self.get(connection.id)
            if current.revision != expected_revision:
                raise _stale(current.revision)
            key = (_scope_key(connection), connection.name.lower())
            for other in self._rows.values():
                if other.id != connection.id and (_scope_key(other), other.name.lower()) == key:
                    raise _name_clash()
            self._rows[connection.id] = connection

    def delete(self, connection_id: str) -> None:
        with self._lock:
            if self._rows.pop(connection_id, None) is None:
                raise NotFoundError("connection not found", code="connection_not_found")

    def list_all(self) -> tuple[Connection, ...]:
        with self._lock:
            rows = list(self._rows.values())
        return tuple(sorted(rows, key=lambda c: (c.name.lower(), c.id)))

    def close(self) -> None:
        return None


class SqliteConnectionStore:
    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS connections (
        id TEXT PRIMARY KEY, scope_key TEXT NOT NULL, name_key TEXT NOT NULL,
        revision INTEGER NOT NULL, data TEXT NOT NULL,
        UNIQUE (scope_key, name_key));
    """

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.executescript(self._SCHEMA)

    def add(self, connection: Connection) -> None:
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO connections (id, scope_key, name_key, revision, data) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        connection.id,
                        _scope_key(connection),
                        connection.name.lower(),
                        connection.revision,
                        connection.to_json(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise _name_clash() from None

    def get(self, connection_id: str) -> Connection:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM connections WHERE id = ?", (connection_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError("connection not found", code="connection_not_found")
        return Connection.from_json(row[0])

    def update(self, connection: Connection, *, expected_revision: int) -> None:
        with self._lock:
            try:
                cur = self._db.execute(
                    "UPDATE connections SET scope_key = ?, name_key = ?, revision = ?, data = ? "
                    "WHERE id = ? AND revision = ?",
                    (
                        _scope_key(connection),
                        connection.name.lower(),
                        connection.revision,
                        connection.to_json(),
                        connection.id,
                        expected_revision,
                    ),
                )
            except sqlite3.IntegrityError:
                raise _name_clash() from None
            if cur.rowcount == 0:
                current = self.get(connection.id)  # NotFoundError if it is gone
                raise _stale(current.revision)

    def delete(self, connection_id: str) -> None:
        with self._lock:
            cur = self._db.execute("DELETE FROM connections WHERE id = ?", (connection_id,))
            if cur.rowcount == 0:
                raise NotFoundError("connection not found", code="connection_not_found")

    def list_all(self) -> tuple[Connection, ...]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM connections ORDER BY name_key, id").fetchall()
        return tuple(Connection.from_json(r[0]) for r in rows)

    def close(self) -> None:
        with self._lock:
            self._db.close()
