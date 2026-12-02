"""Audit event model and the sink protocol (plan §3 control plane, §9 lifecycle audit).

Every state-changing service method emits an :class:`AuditEvent` through an injected
:class:`AuditSink`. The durable, hash-chained implementation lives in ``cyberrange.audit``;
this module provides the shape plus a null sink and a recording sink for tests.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Protocol, runtime_checkable

from pydantic import AfterValidator, Field, StringConstraints

from cyberrange.domain.common import (
    AuditEventId,
    Clock,
    DomainModel,
    EntityId,
    FrozenMap,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    JsonData,
    Name,
    UtcDatetime,
    check_no_secrets,
)


class AuditOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


ACTION_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
AuditAction = Annotated[str, StringConstraints(pattern=ACTION_PATTERN, max_length=120)]
"""Dotted, lowercase action name: ``<area>.<verb>``, e.g. ``reservation.create``."""

AuditDetails = Annotated[FrozenMap[str, JsonData], AfterValidator(check_no_secrets)]


class AuditEvent(DomainModel):
    """An immutable record of something that happened."""

    id: AuditEventId
    timestamp: UtcDatetime
    actor: Name
    action: AuditAction
    subject_type: Name
    subject_id: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    tenant: Name | None
    """``None`` only for platform-scoped events (e.g. adapter registration)."""
    correlation_id: EntityId
    outcome: AuditOutcome
    details: AuditDetails = Field(default_factory=dict)

    @classmethod
    def new(
        cls,
        *,
        clock: Clock,
        ids: IdFactory,
        actor: str,
        action: str,
        subject_type: str,
        subject_id: str,
        tenant: str | None,
        correlation_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: Mapping[str, Any] | None = None,
    ) -> AuditEvent:
        """Build an event stamped with ``clock.now()`` and a fresh ``evt_`` ID."""
        return cls.parse(
            {
                "id": ids.new_id(IdPrefix.AUDIT_EVENT),
                "timestamp": clock.now(),
                "actor": actor,
                "action": action,
                "subject_type": subject_type,
                "subject_id": subject_id,
                "tenant": tenant,
                "correlation_id": correlation_id,
                "outcome": outcome,
                "details": dict(details or {}),
            }
        )


@runtime_checkable
class AuditSink(Protocol):
    """Where audit events go. Implementations must not drop or alter events."""

    def emit(self, event: AuditEvent) -> None: ...


class NullAuditSink:
    """Discards events. Only for wiring where audit is genuinely irrelevant."""

    def emit(self, event: AuditEvent) -> None:
        return None


class RecordingAuditSink:
    """Keeps events in memory, in emission order. Thread-safe."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []
        self._lock = threading.Lock()

    def emit(self, event: AuditEvent) -> None:
        if not isinstance(event, AuditEvent):
            raise InvariantViolationError(
                "audit sinks only accept AuditEvent instances", code="invalid_audit_event"
            )
        with self._lock:
            self._events.append(event)

    @property
    def events(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def actions(self) -> tuple[str, ...]:
        return tuple(e.action for e in self.events)

    def find(
        self,
        *,
        action: str | None = None,
        correlation_id: str | None = None,
        subject_id: str | None = None,
        tenant: str | None = None,
        outcome: AuditOutcome | None = None,
    ) -> tuple[AuditEvent, ...]:
        """Events matching every given filter, in emission order."""
        return tuple(
            e
            for e in self.events
            if (action is None or e.action == action)
            and (correlation_id is None or e.correlation_id == correlation_id)
            and (subject_id is None or e.subject_id == subject_id)
            and (tenant is None or e.tenant == tenant)
            and (outcome is None or e.outcome == outcome)
        )
