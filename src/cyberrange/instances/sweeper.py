"""The expiry sweeper (task T53): warns and tears down instances past their window.

Driven by the injected clock: :meth:`ExpirySweeper.tick` runs one pass of
:meth:`InstanceService.sweep`; :meth:`serve` is the loop a deployment runs on a thread, and an
exception from a pass never ends it (it is handed to ``on_error`` and the next pass runs).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable

from cyberrange.instances.service import InstanceService, SweepReport


class ExpirySweeper:
    def __init__(self, service: InstanceService) -> None:
        self._service = service
        self.last_error: str | None = None
        """Class name of the last exception :meth:`serve` survived (never its message)."""

    def tick(self) -> SweepReport:
        return self._service.sweep()

    def serve(
        self,
        *,
        stopped: Callable[[], bool],
        sleep: Callable[[float], None],
        period_seconds: float = 30.0,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        while not stopped():
            try:
                self.tick()
            except Exception as exc:
                self.last_error = type(exc).__name__
                if on_error is not None:
                    with contextlib.suppress(Exception):  # a broken handler must not stop the loop
                        on_error(exc)
            sleep(period_seconds)
