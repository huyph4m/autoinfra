"""Audit emission shared by the access services (reservation correlation ID on every event)."""

from __future__ import annotations

import re
from typing import Any

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    DomainValidationError,
    IdFactory,
)

_ACTOR = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_REASON = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.,:;()/-]{0,199}$")


def check_actor(actor: str) -> str:
    if not isinstance(actor, str) or not _ACTOR.match(actor):
        raise DomainValidationError("actor must be a plain identifier", code="invalid_actor")
    return actor


def check_reason(reason: str) -> str:
    if not isinstance(reason, str) or not _REASON.match(reason):
        raise DomainValidationError(
            "reason must be short plain words (no credentials or commands)", code="invalid_reason"
        )
    return reason


class Auditor:
    def __init__(self, sink: AuditSink, clock: Clock, ids: IdFactory) -> None:
        self._sink, self._clock, self._ids = sink, clock, ids

    def emit(
        self,
        *,
        actor: str,
        action: str,
        subject_type: str,
        subject_id: str,
        tenant: str | None,
        correlation_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: dict[str, Any] | None = None,
    ) -> None:
        self._sink.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type=subject_type,
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=details,
            )
        )
