"""Health stores: a Protocol with in-memory and sqlite implementations (task T50).

Rows are the JSON of :class:`IntegrationHealth` / :class:`HealthSample`, which by
construction hold no secret value and no free text from a probe.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.integrations.models import HealthSample, IntegrationHealth


@runtime_checkable
class HealthStore(Protocol):
    def find(self, integration_id: str) -> IntegrationHealth | None:
        """The record, or ``None`` when the integration has never been checked."""
        ...

    def put(self, health: IntegrationHealth) -> None: ...
    def delete(self, integration_id: str) -> None:
        """Remove the record and its history (idempotent)."""
        ...

    def list_states(self) -> tuple[IntegrationHealth, ...]:
        """Every record sorted by ID. Tenant scoping is the service's job."""
        ...

    def add_sample(self, sample: HealthSample) -> None: ...
    def samples(self, integration_id: str, limit: int) -> tuple[HealthSample, ...]:
        """Newest first, at most ``limit``."""
        ...

    def trim(self, integration_id: str, *, older_than: datetime, keep_last: int) -> int:
        """Drop samples older than ``older_than`` and all but the newest ``keep_last``;
        returns how many were dropped."""
        ...

    def close(self) -> None: ...


class InMemoryHealthStore:
    def __init__(self) -> None:
        self._states: dict[str, IntegrationHealth] = {}
        self._samples: dict[str, list[HealthSample]] = {}
        self._lock = threading.RLock()

    def find(self, integration_id: str) -> IntegrationHealth | None:
        with self._lock:
            return self._states.get(integration_id)

    def put(self, health: IntegrationHealth) -> None:
        with self._lock:
            self._states[health.integration_id] = health

    def delete(self, integration_id: str) -> None:
        with self._lock:
            self._states.pop(integration_id, None)
            self._samples.pop(integration_id, None)

    def list_states(self) -> tuple[IntegrationHealth, ...]:
        with self._lock:
            return tuple(self._states[k] for k in sorted(self._states))

    def add_sample(self, sample: HealthSample) -> None:
        with self._lock:
            self._samples.setdefault(sample.integration_id, []).append(sample)

    def samples(self, integration_id: str, limit: int) -> tuple[HealthSample, ...]:
        with self._lock:
            rows = list(self._samples.get(integration_id, ()))
        rows.sort(key=lambda s: s.seq, reverse=True)
        return tuple(rows[:limit])

    def trim(self, integration_id: str, *, older_than: datetime, keep_last: int) -> int:
        with self._lock:
            rows = sorted(self._samples.get(integration_id, ()), key=lambda s: s.seq)
            keep = [s for s in rows[max(0, len(rows) - keep_last) :] if s.observed_at >= older_than]
            self._samples[integration_id] = keep
            return len(rows) - len(keep)

    def close(self) -> None:
        return None


class SqliteHealthStore:
    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS integration_health (
        id TEXT PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS integration_samples (
        id TEXT NOT NULL, seq INTEGER NOT NULL, observed_at TEXT NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY (id, seq));
    """

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.executescript(self._SCHEMA)

    def find(self, integration_id: str) -> IntegrationHealth | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM integration_health WHERE id = ?", (integration_id,)
            ).fetchone()
        return None if row is None else IntegrationHealth.from_json(row[0])

    def put(self, health: IntegrationHealth) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO integration_health (id, data) VALUES (?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data = excluded.data",
                (health.integration_id, health.to_json()),
            )

    def delete(self, integration_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM integration_health WHERE id = ?", (integration_id,))
            self._db.execute("DELETE FROM integration_samples WHERE id = ?", (integration_id,))

    def list_states(self) -> tuple[IntegrationHealth, ...]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM integration_health ORDER BY id").fetchall()
        return tuple(IntegrationHealth.from_json(r[0]) for r in rows)

    def add_sample(self, sample: HealthSample) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO integration_samples (id, seq, observed_at, data) "
                "VALUES (?, ?, ?, ?)",
                (
                    sample.integration_id,
                    sample.seq,
                    sample.observed_at.isoformat(),
                    sample.to_json(),
                ),
            )

    def samples(self, integration_id: str, limit: int) -> tuple[HealthSample, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM integration_samples WHERE id = ? ORDER BY seq DESC LIMIT ?",
                (integration_id, limit),
            ).fetchall()
        return tuple(HealthSample.from_json(r[0]) for r in rows)

    def trim(self, integration_id: str, *, older_than: datetime, keep_last: int) -> int:
        with self._lock:
            before = self._db.execute(
                "SELECT COUNT(*) FROM integration_samples WHERE id = ?", (integration_id,)
            ).fetchone()[0]
            self._db.execute(
                "DELETE FROM integration_samples WHERE id = ? AND "
                "(seq <= (SELECT COALESCE(MAX(seq), 0) FROM integration_samples WHERE id = ?) - ? "
                "OR observed_at < ?)",
                (integration_id, integration_id, keep_last, older_than.isoformat()),
            )
            after = self._db.execute(
                "SELECT COUNT(*) FROM integration_samples WHERE id = ?", (integration_id,)
            ).fetchone()[0]
        return int(before - after)

    def close(self) -> None:
        with self._lock:
            self._db.close()
