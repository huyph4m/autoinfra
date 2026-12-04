"""Scenario stores: a protocol with in-memory and sqlite implementations (task T47).

Both enforce the same rules themselves, not only the service above them:

* ``add`` refuses an existing ID;
* ``update`` is a compare-and-set on ``(version, layout_version)``: the stored pair must be
  the one the caller read, otherwise a ``version_conflict`` naming the live version, so two
  writers can never overwrite each other silently;
* identity (ID, tenant, lineage, creation) never changes;
* ``list`` is always scoped to one tenant.

Every sqlite load re-validates the record and cross-checks the indexed columns.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import ConflictError, DomainValidationError, InvariantViolationError
from cyberrange.scenarios.errors import ScenarioNotFoundError, ScenarioVersionConflictError
from cyberrange.scenarios.models import Scenario

_IDENTITY_FIELDS = ("id", "tenant", "topology_id", "created_by", "created_at")


@runtime_checkable
class ScenarioStore(Protocol):
    def add(self, scenario: Scenario) -> None:
        """Insert a new scenario; an existing ID is a ``ConflictError``."""
        ...

    def get(self, scenario_id: str) -> Scenario:
        """The scenario or ``ScenarioNotFoundError``."""
        ...

    def update(self, scenario: Scenario, *, expected: tuple[int, int]) -> None:
        """Replace the stored scenario if its ``(version, layout_version)`` is ``expected``;
        otherwise ``ScenarioVersionConflictError`` naming the current versions."""
        ...

    def delete(self, scenario_id: str) -> None:
        """Remove the scenario record (revisions and audit trail are not this store's) and
        remember its topology as retired, in one step."""
        ...

    def retired(self, topology_id: str) -> bool:
        """True when the topology belonged to a scenario that was deleted (its approved
        revisions survive but nobody owns them any more)."""
        ...

    def list(self, *, tenant: str) -> tuple[Scenario, ...]:
        """The tenant's scenarios (every status), ordered by creation time then ID."""
        ...


def _not_found(scenario_id: str) -> ScenarioNotFoundError:
    return ScenarioNotFoundError("scenario not found", details={})


def _conflict(stored: Scenario) -> ScenarioVersionConflictError:
    return ScenarioVersionConflictError(
        f"scenario {stored.id} changed: its current version is {stored.version}",
        details={
            "scenario_id": stored.id,
            "current_version": stored.version,
            "current_layout_version": stored.layout_version,
        },
    )


def _check_update(stored: Scenario, new: Scenario, expected: tuple[int, int]) -> None:
    if (stored.version, stored.layout_version) != expected:
        raise _conflict(stored)
    for name in _IDENTITY_FIELDS:
        if getattr(stored, name) != getattr(new, name):
            raise ConflictError(
                f"scenario {stored.id}: {name} cannot change",
                code="scenario_identity_changed",
                details={"scenario_id": stored.id, "field": name},
            )


def _sort_key(scenario: Scenario) -> tuple[object, str]:
    return (scenario.created_at, scenario.id)


class InMemoryScenarioStore:
    """Thread-safe in-memory store."""

    def __init__(self) -> None:
        self._items: dict[str, Scenario] = {}
        self._retired: set[str] = set()
        self._lock = threading.RLock()

    def add(self, scenario: Scenario) -> None:
        with self._lock:
            if scenario.id in self._items:
                raise ConflictError(
                    f"scenario {scenario.id} already exists",
                    code="scenario_exists",
                    details={"scenario_id": scenario.id},
                )
            self._items[scenario.id] = scenario

    def get(self, scenario_id: str) -> Scenario:
        with self._lock:
            try:
                return self._items[scenario_id]
            except KeyError:
                raise _not_found(scenario_id) from None

    def update(self, scenario: Scenario, *, expected: tuple[int, int]) -> None:
        with self._lock:
            stored = self.get(scenario.id)
            _check_update(stored, scenario, expected)
            self._items[scenario.id] = scenario

    def delete(self, scenario_id: str) -> None:
        with self._lock:
            self._retired.add(self.get(scenario_id).topology_id)
            del self._items[scenario_id]

    def retired(self, topology_id: str) -> bool:
        with self._lock:
            return topology_id in self._retired

    def list(self, *, tenant: str) -> tuple[Scenario, ...]:
        with self._lock:
            found = [s for s in self._items.values() if s.tenant == tenant]
        return tuple(sorted(found, key=_sort_key))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS scenarios (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    owner TEXT NOT NULL,
    status TEXT NOT NULL,
    topology_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    layout_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS scenarios_tenant ON scenarios (tenant, created_at, id);
CREATE TABLE IF NOT EXISTS scenario_retired (topology_id TEXT PRIMARY KEY);
"""
_COLUMNS = "id, tenant, owner, status, topology_id, version, layout_version, document"


class SqliteScenarioStore:
    """Durable store on stdlib ``sqlite3``; safe to reopen and to share between threads."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _load(self, row: tuple[Any, ...]) -> Scenario:
        scenario_id, tenant, owner, status, topology_id, version, layout_version, document = row
        try:
            scenario = Scenario.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored scenario {scenario_id} is corrupt or was tampered with",
                code="scenario_corrupt",
                details={"scenario_id": scenario_id, "errors": exc.details.get("errors", [])},
            ) from exc
        if (
            scenario.id,
            scenario.tenant,
            scenario.owner,
            scenario.status.value,
            scenario.topology_id,
            scenario.version,
            scenario.layout_version,
        ) != (scenario_id, tenant, owner, status, topology_id, version, layout_version):
            raise InvariantViolationError(
                f"stored scenario {scenario_id} is corrupt or was tampered with",
                code="scenario_corrupt",
                details={"scenario_id": scenario_id},
            )
        return scenario

    def _begin(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def _row(self, scenario: Scenario) -> tuple[object, ...]:
        return (
            scenario.tenant,
            scenario.owner,
            scenario.status.value,
            scenario.topology_id,
            scenario.version,
            scenario.layout_version,
            scenario.to_data()["created_at"],
            scenario.model_dump_json(),
            scenario.id,
        )

    def add(self, scenario: Scenario) -> None:
        with self._lock:
            self._begin()
            try:
                if self._db.execute(
                    "SELECT 1 FROM scenarios WHERE id = ?", (scenario.id,)
                ).fetchone():
                    raise ConflictError(
                        f"scenario {scenario.id} already exists",
                        code="scenario_exists",
                        details={"scenario_id": scenario.id},
                    )
                self._db.execute(
                    "INSERT INTO scenarios (tenant, owner, status, topology_id, version, "
                    "layout_version, created_at, document, id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    self._row(scenario),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def get(self, scenario_id: str) -> Scenario:
        with self._lock:
            row = self._db.execute(
                f"SELECT {_COLUMNS} FROM scenarios WHERE id = ?", (scenario_id,)
            ).fetchone()
        if row is None:
            raise _not_found(scenario_id)
        return self._load(row)

    def update(self, scenario: Scenario, *, expected: tuple[int, int]) -> None:
        with self._lock:
            self._begin()
            try:
                stored = self.get(scenario.id)
                _check_update(stored, scenario, expected)
                self._db.execute(
                    "UPDATE scenarios SET tenant = ?, owner = ?, status = ?, topology_id = ?, "
                    "version = ?, layout_version = ?, created_at = ?, document = ? WHERE id = ?",
                    self._row(scenario),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def delete(self, scenario_id: str) -> None:
        with self._lock:
            self._begin()
            try:
                topology_id = self.get(scenario_id).topology_id
                self._db.execute("DELETE FROM scenarios WHERE id = ?", (scenario_id,))
                self._db.execute(
                    "INSERT OR IGNORE INTO scenario_retired (topology_id) VALUES (?)",
                    (topology_id,),
                )
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def retired(self, topology_id: str) -> bool:
        with self._lock:
            return (
                self._db.execute(
                    "SELECT 1 FROM scenario_retired WHERE topology_id = ?", (topology_id,)
                ).fetchone()
                is not None
            )

    def list(self, *, tenant: str) -> tuple[Scenario, ...]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_COLUMNS} FROM scenarios WHERE tenant = ?", (tenant,)
            ).fetchall()
        return tuple(sorted((self._load(row) for row in rows), key=_sort_key))
