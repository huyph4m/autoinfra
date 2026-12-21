"""Durable store protocol and InMemory + SQLite implementations for OS customization reports."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.os_customization.models import CustomizationExecutionReport


@runtime_checkable
class OsCustomizationExecutionStore(Protocol):
    """Persistence contract for :class:`CustomizationExecutionReport` records."""

    def save(self, report: CustomizationExecutionReport) -> None: ...

    def list_by_reservation(
        self, reservation_id: str, *, tenant: str
    ) -> tuple[CustomizationExecutionReport, ...]: ...

    def latest_for_node(
        self, reservation_id: str, node_id: str, *, tenant: str
    ) -> CustomizationExecutionReport | None: ...


class InMemoryOsCustomizationExecutionStore:
    """In-memory store for unit/API tests."""

    def __init__(self) -> None:
        self._reports: list[CustomizationExecutionReport] = []

    def save(self, report: CustomizationExecutionReport) -> None:
        self._reports.append(report)

    def list_by_reservation(
        self, reservation_id: str, *, tenant: str
    ) -> tuple[CustomizationExecutionReport, ...]:
        matched = [
            r for r in self._reports if r.reservation_id == reservation_id and r.tenant == tenant
        ]
        return tuple(sorted(matched, key=lambda r: (r.started_at, r.node_id, r.execution_id)))

    def latest_for_node(
        self, reservation_id: str, node_id: str, *, tenant: str
    ) -> CustomizationExecutionReport | None:
        matched = [
            r
            for r in self._reports
            if r.reservation_id == reservation_id and r.node_id == node_id and r.tenant == tenant
        ]
        if not matched:
            return None
        return sorted(matched, key=lambda r: (r.started_at, r.execution_id))[-1]


class SqliteOsCustomizationExecutionStore:
    """SQLite-backed execution report store."""

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS os_customization_reports (
                execution_id TEXT PRIMARY KEY,
                reservation_id TEXT NOT NULL,
                tenant TEXT NOT NULL,
                node_id TEXT NOT NULL,
                started_at TEXT NOT NULL,
                payload TEXT NOT NULL
            )
            """
        )
        self._conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_os_cust_res_tenant
            ON os_customization_reports (reservation_id, tenant, node_id, started_at)
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def save(self, report: CustomizationExecutionReport) -> None:
        payload = json.dumps(report.to_data(), sort_keys=True)
        self._conn.execute(
            """
            INSERT OR REPLACE INTO os_customization_reports
                (execution_id, reservation_id, tenant, node_id, started_at, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                report.execution_id,
                report.reservation_id,
                report.tenant,
                report.node_id,
                report.started_at.isoformat(),
                payload,
            ),
        )
        self._conn.commit()

    def list_by_reservation(
        self, reservation_id: str, *, tenant: str
    ) -> tuple[CustomizationExecutionReport, ...]:
        rows = self._conn.execute(
            """
            SELECT payload FROM os_customization_reports
            WHERE reservation_id = ? AND tenant = ?
            ORDER BY started_at ASC, node_id ASC, execution_id ASC
            """,
            (reservation_id, tenant),
        ).fetchall()
        return tuple(CustomizationExecutionReport.parse(json.loads(r[0])) for r in rows)

    def latest_for_node(
        self, reservation_id: str, node_id: str, *, tenant: str
    ) -> CustomizationExecutionReport | None:
        row = self._conn.execute(
            """
            SELECT payload FROM os_customization_reports
            WHERE reservation_id = ? AND node_id = ? AND tenant = ?
            ORDER BY started_at DESC, execution_id DESC
            LIMIT 1
            """,
            (reservation_id, node_id, tenant),
        ).fetchone()
        if row is None:
            return None
        return CustomizationExecutionReport.parse(json.loads(row[0]))
