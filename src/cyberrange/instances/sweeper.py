"""The expiry sweeper (task T53): warns and tears down instances past their window.

Driven by the injected clock: :meth:`ExpirySweeper.tick` runs one pass of
:meth:`InstanceService.sweep`; :meth:`serve` is the loop a deployment runs on a thread, and an
exception from a pass never ends it (it is handed to ``on_error`` and the next pass runs).
"""

from __future__ import annotations

import contextlib
import threading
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


class SweeperThread:
    """Runs :meth:`ExpirySweeper.serve` on a daemon thread and stops it cleanly.

    ``sleep`` defaults to waiting on the stop event, so :meth:`stop` wakes the loop at once;
    tests inject a fake ``sleep``. ``stop`` returns whether the thread ended in time."""

    def __init__(
        self,
        sweeper: ExpirySweeper,
        *,
        period_seconds: float,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._sweeper = sweeper
        self._period = period_seconds
        self._stop = threading.Event()
        self._sleep = sleep or self._wait
        self._thread = threading.Thread(target=self._run, name="instance-sweeper", daemon=True)

    def _wait(self, seconds: float) -> None:
        self._stop.wait(seconds)

    def _run(self) -> None:
        self._sweeper.serve(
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
