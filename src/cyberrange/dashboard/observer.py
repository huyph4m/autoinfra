"""Event-driven invalidation observers for the dashboard (task T59).

* :class:`ObservedAuditStore` wraps an :class:`~cyberrange.audit.AuditStore` transparently and
  reports every committed :class:`~cyberrange.audit.AuditRecord` to a listener.
* :class:`DashboardHealthSink` tees :class:`~cyberrange.integrations.HealthChange` events to both
  an inner :class:`~cyberrange.integrations.HealthEventSink` and the dashboard listener.

Both treat dashboard observation strictly as best-effort telemetry: listener exceptions are logged
and counted, never allowed to fail or alter the underlying audit or health write.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from cyberrange.audit import AuditRecord, AuditStore, ChainVerification
from cyberrange.domain import AuditEvent
from cyberrange.integrations import HealthChange, HealthEventSink, InMemoryHealthEvents

LOG = logging.getLogger("cyberrange.dashboard.observer")


@runtime_checkable
class DashboardListener(Protocol):
    def on_audit_record(self, record: AuditRecord) -> None: ...

    def on_health_change(self, change: HealthChange) -> None: ...


class ObservedAuditStore:
    """Transparent :class:`AuditStore` wrapper that notifies a :class:`DashboardListener`."""

    def __init__(self, inner: AuditStore) -> None:
        self._inner = inner
        self._listener: DashboardListener | None = None
        self.failures = 0

    @property
    def inner(self) -> AuditStore:
        return self._inner

    def observe(self, listener: DashboardListener | None) -> None:
        self._listener = listener

    def close(self) -> None:
        close = getattr(self._inner, "close", None)
        if close is not None:
            close()

    def append(self, event: AuditEvent) -> AuditRecord:
        record = self._inner.append(event)
        listener = self._listener
        if listener is not None:
            try:
                listener.on_audit_record(record)
            except Exception:
                LOG.exception("dashboard audit observer failed")
                self.failures += 1
        return record

    def emit(self, event: AuditEvent) -> None:
        self.append(event)

    def get(self, sequence: int) -> AuditRecord:
        return self._inner.get(sequence)

    def records(self) -> tuple[AuditRecord, ...]:
        return self._inner.records()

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
        return self._inner.query(
            correlation_id=correlation_id,
            tenant=tenant,
            subject_type=subject_type,
            subject_id=subject_id,
            actor=actor,
            action=action,
            start=start,
            end=end,
        )

    def count(self) -> int:
        return self._inner.count()

    def head_hash(self) -> str:
        return self._inner.head_hash()

    def verify_chain(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        return self._inner.verify_chain(expected_head=expected_head, expected_count=expected_count)

    def export_jsonl(self) -> str:
        return self._inner.export_jsonl()

    def verify_export(
        self, *, expected_head: str | None = None, expected_count: int | None = None
    ) -> ChainVerification:
        return self._inner.verify_export(expected_head=expected_head, expected_count=expected_count)


class DashboardHealthSink:
    """Forwards :class:`HealthChange` events to an inner sink and to a dashboard listener."""

    def __init__(self, inner: HealthEventSink | None = None) -> None:
        self._inner: HealthEventSink = inner or InMemoryHealthEvents()
        self._listener: DashboardListener | None = None
        self.failures = 0

    @property
    def inner(self) -> HealthEventSink:
        return self._inner

    @property
    def events(self) -> tuple[HealthChange, ...]:
        events: Any = getattr(self._inner, "events", ())
        return tuple(events)

    def observe(self, listener: DashboardListener | None) -> None:
        self._listener = listener

    def publish(self, event: HealthChange) -> None:
        self._inner.publish(event)
        listener = self._listener
        if listener is not None:
            try:
                listener.on_health_change(event)
            except Exception:
                LOG.exception("dashboard health observer failed")
                self.failures += 1
