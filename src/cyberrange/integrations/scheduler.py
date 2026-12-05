"""The health scheduler (task T50): driven by the injected clock, never by a timer.

:meth:`HealthScheduler.tick` checks every integration whose ``next_check_at`` has passed (or
that was never checked), in ID order, one after another. A check that fails unexpectedly
(a store error, say) is counted in the report by integration ID and never stops the others.
:meth:`serve` is the loop a deployment runs on a thread, with ``sleep`` and ``stopped``
injected; tests call ``tick`` after advancing a ``FixedClock``.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable

from cyberrange.integrations.service import IntegrationHealthService, TickReport


class HealthScheduler:
    def __init__(self, service: IntegrationHealthService) -> None:
        self.service = service
        self.last_error: str | None = None
        """Class name of the last exception :meth:`serve` survived (never its message)."""

    def tick(self) -> TickReport:
        pruned = self.service.prune()
        checked: list[str] = []
        errors: list[str] = []
        for subject in self.service.due():
            try:
                self.service.run_check(subject)
            except Exception:  # isolate: one integration never stops the others
                errors.append(subject.id)
            else:
                checked.append(subject.id)
        return TickReport(tuple(checked), tuple(errors), pruned)

    def serve(
        self,
        *,
        stopped: Callable[[], bool],
        sleep: Callable[[float], None],
        period_seconds: float = 5.0,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """Tick until ``stopped``. An exception from any step of a tick (``prune``, ``due``, a
        store error) never ends the loop: it is handed to ``on_error`` (which must itself not
        raise; a failing handler is ignored) and the next tick runs after the usual pause, so
        the health thread cannot die silently."""
        while not stopped():
            try:
                self.tick()
            except Exception as exc:
                self.last_error = type(exc).__name__
                if on_error is not None:
                    with contextlib.suppress(Exception):  # a broken handler must not stop the loop
                        on_error(exc)
            sleep(period_seconds)


class SchedulerThread:
    """Runs :meth:`HealthScheduler.serve` on a daemon thread and stops it cleanly.

    ``sleep`` defaults to waiting on the stop event, so :meth:`stop` wakes the loop at once;
    tests inject a fake ``sleep``. ``stop`` returns whether the thread ended within
    ``join_seconds`` (a check in flight is bounded by the probe deadline)."""

    def __init__(
        self,
        scheduler: HealthScheduler,
        *,
        period_seconds: float,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._scheduler = scheduler
        self._period = period_seconds
        self._stop = threading.Event()
        self._sleep = sleep or self._wait
        self._thread = threading.Thread(target=self._run, name="integration-health", daemon=True)

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)

    def _run(self) -> None:
        self._scheduler.serve(
            stopped=self._stop.is_set, sleep=self._sleep, period_seconds=self._period
        )

    def start(self) -> None:
        self._thread.start()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def stop(self, join_seconds: float = 10.0) -> bool:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(join_seconds)
        return not self._thread.is_alive()
