"""Stores for custom roles and assignments (task T48): in memory and sqlite, one contract.

Both are append-only in spirit: a role change adds a version, a deleted role gets a
tombstone version, a revoked assignment keeps its row. ``put_role`` and ``add_assignment``
are atomic and refuse to overwrite (the service computes the next version under its lock;
the store enforces it)."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol

from cyberrange.domain import ConflictError
from cyberrange.rbac.models import Assignment, RoleRecord


class RbacStore(Protocol):
    def put_role(self, record: RoleRecord) -> None:
        """Add ``record`` as the next version of its role (``version_conflict`` otherwise)."""
        ...

    def latest_role(self, tenant_key: str, role: str) -> RoleRecord | None:
        """The newest version, tombstones included."""
        ...

    def role_versions(self, tenant_key: str, role: str) -> tuple[RoleRecord, ...]: ...

    def latest_roles(self) -> tuple[RoleRecord, ...]:
        """The newest version of every role (tombstones included), sorted by tenant and ID."""
        ...

    def add_assignment(self, assignment: Assignment) -> None: ...

    def get_assignment(self, assignment_id: str) -> Assignment | None: ...

    def revoke_assignment(self, assignment_id: str, by: str, at: datetime) -> Assignment | None:
        """Revoke an active assignment; ``None`` if absent or already revoked."""
        ...

    def assignments(self) -> tuple[Assignment, ...]:
        """Every assignment (active and revoked), sorted by ID."""
        ...

    def active_for_user(self, user_id: str) -> tuple[Assignment, ...]: ...

    def close(self) -> None: ...


def _version_conflict(role: str) -> ConflictError:
    return ConflictError(
        "the role changed since it was read", code="version_conflict", details={"role": role}
    )


class InMemoryRbacStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._roles: dict[tuple[str, str], list[RoleRecord]] = {}
        self._assignments: dict[str, Assignment] = {}

    def put_role(self, record: RoleRecord) -> None:
        with self._lock:
            history = self._roles.setdefault((record.tenant_key, record.id), [])
            if record.version != len(history) + 1:
                raise _version_conflict(record.id)
            history.append(record)

    def latest_role(self, tenant_key: str, role: str) -> RoleRecord | None:
        with self._lock:
            history = self._roles.get((tenant_key, role))
            return history[-1] if history else None

    def role_versions(self, tenant_key: str, role: str) -> tuple[RoleRecord, ...]:
        with self._lock:
            return tuple(self._roles.get((tenant_key, role), ()))

    def latest_roles(self) -> tuple[RoleRecord, ...]:
        with self._lock:
            return tuple(h[-1] for _, h in sorted(self._roles.items()) if h)

    def add_assignment(self, assignment: Assignment) -> None:
        with self._lock:
            if assignment.id in self._assignments:
                raise ConflictError("assignment ID already used", code="assignment_exists")
            self._assignments[assignment.id] = assignment

    def get_assignment(self, assignment_id: str) -> Assignment | None:
        with self._lock:
            return self._assignments.get(assignment_id)

    def revoke_assignment(self, assignment_id: str, by: str, at: datetime) -> Assignment | None:
        with self._lock:
            found = self._assignments.get(assignment_id)
            if found is None or not found.active:
                return None
            revoked = found.evolve(revoked_at=at, revoked_by=by)
            self._assignments[assignment_id] = revoked
            return revoked

    def assignments(self) -> tuple[Assignment, ...]:
        with self._lock:
            return tuple(a for _, a in sorted(self._assignments.items()))

    def active_for_user(self, user_id: str) -> tuple[Assignment, ...]:
        with self._lock:
            return tuple(
                a for _, a in sorted(self._assignments.items()) if a.user_id == user_id and a.active
            )

    def close(self) -> None:
        return None


class SqliteRbacStore:
    schema = """
    CREATE TABLE IF NOT EXISTS roles (tenant_key TEXT NOT NULL, role TEXT NOT NULL,
        version INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (tenant_key, role, version));
    CREATE TABLE IF NOT EXISTS assignments (id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
        active INTEGER NOT NULL, data TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS assignments_user ON assignments (user_id, active);
    """

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(self.schema)

    def put_role(self, record: RoleRecord) -> None:
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(MAX(version), 0) FROM roles WHERE tenant_key = ? AND role = ?",
                (record.tenant_key, record.id),
            ).fetchone()
            if record.version != row[0] + 1:
                raise _version_conflict(record.id)
            try:
                self._db.execute(
                    "INSERT INTO roles (tenant_key, role, version, data) VALUES (?, ?, ?, ?)",
                    (record.tenant_key, record.id, record.version, record.to_json()),
                )
            except sqlite3.IntegrityError:
                raise _version_conflict(record.id) from None

    def latest_role(self, tenant_key: str, role: str) -> RoleRecord | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM roles WHERE tenant_key = ? AND role = ? "
                "ORDER BY version DESC LIMIT 1",
                (tenant_key, role),
            ).fetchone()
        return None if row is None else RoleRecord.from_json(row[0])

    def role_versions(self, tenant_key: str, role: str) -> tuple[RoleRecord, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM roles WHERE tenant_key = ? AND role = ? ORDER BY version",
                (tenant_key, role),
            ).fetchall()
        return tuple(RoleRecord.from_json(r[0]) for r in rows)

    def latest_roles(self) -> tuple[RoleRecord, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT r.data FROM roles r JOIN (SELECT tenant_key, role, MAX(version) AS v "
                "FROM roles GROUP BY tenant_key, role) m ON r.tenant_key = m.tenant_key "
                "AND r.role = m.role AND r.version = m.v ORDER BY r.tenant_key, r.role"
            ).fetchall()
        return tuple(RoleRecord.from_json(r[0]) for r in rows)

    def add_assignment(self, assignment: Assignment) -> None:
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO assignments (id, user_id, active, data) VALUES (?, ?, ?, ?)",
                    (
                        assignment.id,
                        assignment.user_id,
                        int(assignment.active),
                        assignment.to_json(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "assignment ID already used", code="assignment_exists"
                ) from None

    def get_assignment(self, assignment_id: str) -> Assignment | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM assignments WHERE id = ?", (assignment_id,)
            ).fetchone()
        return None if row is None else Assignment.from_json(row[0])

    def revoke_assignment(self, assignment_id: str, by: str, at: datetime) -> Assignment | None:
        with self._lock:
            found = self.get_assignment(assignment_id)
            if found is None or not found.active:
                return None
            revoked = found.evolve(revoked_at=at, revoked_by=by)
            self._db.execute(
                "UPDATE assignments SET active = 0, data = ? WHERE id = ?",
                (revoked.to_json(), assignment_id),
            )
            return revoked

    def assignments(self) -> tuple[Assignment, ...]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM assignments ORDER BY id").fetchall()
        return tuple(Assignment.from_json(r[0]) for r in rows)

    def active_for_user(self, user_id: str) -> tuple[Assignment, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM assignments WHERE user_id = ? AND active = 1 ORDER BY id",
                (user_id,),
            ).fetchall()
        return tuple(Assignment.from_json(r[0]) for r in rows)

    def close(self) -> None:
        with self._lock:
            self._db.close()


__all__ = ["InMemoryRbacStore", "RbacStore", "SqliteRbacStore"]
