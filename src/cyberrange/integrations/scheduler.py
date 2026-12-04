"""The health scheduler (task T50): driven by the injected clock, never by a timer.

:meth:`HealthScheduler.tick` checks every integration whose ``next_check_at`` has passed (or
that was never checked), in ID order, one after another. A check that fails unexpectedly
(a store error, say) is counted in the report by integration ID and never stops the others.
:meth:`serve` is the loop a deployment runs on a thread, with ``sleep`` and ``stopped``
injected; tests call ``tick`` after advancing a ``FixedClock``.
"""

from __future__ import annotations

from collections.abc import Callable

from cyberrange.integrations.service import IntegrationHealthService, TickReport


class HealthScheduler:
    def __init__(self, service: IntegrationHealthService) -> None:
        self.service = service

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
    ) -> None:
        while not stopped():
            self.tick()
            sleep(period_seconds)
