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
        period_seconds: float | Callable[[], float] = 30.0,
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
            period = period_seconds() if callable(period_seconds) else period_seconds
            sleep(period)


class SweeperThread:
    """Runs :meth:`ExpirySweeper.serve` on a daemon thread and stops it cleanly.

    ``period_seconds`` may be a fixed number or an injected live provider callable (task T71).
    ``sleep`` defaults to waiting on an internal condition variable, so :meth:`stop` and
    :meth:`wake` wake the loop at once; tests inject a fake ``sleep``. ``stop`` returns whether
    the thread ended in time."""

    def __init__(
        self,
        sweeper: ExpirySweeper,
        *,
        period_seconds: float | Callable[[], float],
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._sweeper = sweeper
        self._period = period_seconds
        self._cond = threading.Condition()
        self._stopped = False
        self._woken = False
        self._sleep = sleep or self._wait
        self._thread = threading.Thread(target=self._run, name="instance-sweeper", daemon=True)

    def _is_stopped(self) -> bool:
        with self._cond:
            return self._stopped

    def _wait(self, seconds: float) -> None:
        with self._cond:
            if self._stopped:
                return
            if self._woken:
                self._woken = False
                return
            self._cond.wait(timeout=seconds)
            self._woken = False

    def _run(self) -> None:
        self._sweeper.serve(
            stopped=self._is_stopped, sleep=self._sleep, period_seconds=self._period
        )

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        """Wake an in-progress wait early (e.g. when the sweeper period changes live)."""
        with self._cond:
            self._woken = True
            self._cond.notify_all()

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def stop(self, join_seconds: float = 10.0) -> bool:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if self._thread.is_alive():
            self._thread.join(join_seconds)
        return not self._thread.is_alive()
