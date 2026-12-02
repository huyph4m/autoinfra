"""Injectable clocks.

Library code never reads the wall clock directly; it takes a :class:`Clock`. Production
wiring uses :class:`SystemClock`; tests use :class:`FixedClock`, which only moves when told
to (``advance``/``set``/``sleep``) and records every ``sleep`` so retry back-off can be
asserted.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Protocol, runtime_checkable

from cyberrange.domain.common.errors import DomainValidationError

DEFAULT_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
"""Start time of a :class:`FixedClock` when none is given."""


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` converted to UTC; naive datetimes are rejected (ambiguous)."""
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise DomainValidationError(
            "naive datetime is ambiguous; a timezone-aware datetime is required",
            code="naive_datetime",
        )
    return value.astimezone(UTC)


@runtime_checkable
class Clock(Protocol):
    """Source of the current time (always timezone-aware UTC)."""

    def now(self) -> datetime: ...

    def sleep(self, seconds: float) -> None: ...


class SystemClock:
    """The real clock. The only place in the code base that reads wall-clock time."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        if seconds < 0:
            raise DomainValidationError("cannot sleep a negative duration", code="negative_sleep")
        time.sleep(seconds)


class FixedClock:
    """A deterministic, manually advanced clock for tests. Thread-safe."""

    def __init__(self, start: datetime = DEFAULT_EPOCH) -> None:
        self._now = ensure_utc(start)
        self._sleeps: list[float] = []
        self._lock = threading.Lock()

    def now(self) -> datetime:
        with self._lock:
            return self._now

    def advance(self, seconds: float = 0.0, *, delta: timedelta | None = None) -> datetime:
        """Move time forward and return the new time. Time never moves backwards here."""
        step = delta if delta is not None else timedelta(seconds=seconds)
        if step < timedelta(0):
            raise DomainValidationError(
                "FixedClock.advance cannot move backwards; use set()", code="negative_advance"
            )
        with self._lock:
            self._now = self._now + step
            return self._now

    def set(self, value: datetime) -> None:
        """Jump to an absolute time (may be earlier, e.g. to simulate clock drift)."""
        with self._lock:
            self._now = ensure_utc(value)

    def sleep(self, seconds: float) -> None:
        """Record the sleep and advance time by it instead of blocking."""
        if seconds < 0:
            raise DomainValidationError("cannot sleep a negative duration", code="negative_sleep")
        with self._lock:
            self._sleeps.append(float(seconds))
            self._now = self._now + timedelta(seconds=seconds)

    @property
    def sleeps(self) -> tuple[float, ...]:
        """Every duration passed to :meth:`sleep`, in call order."""
        with self._lock:
            return tuple(self._sleeps)
