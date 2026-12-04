"""The ``instance_sweeper`` setting starts the sweeper thread with the app and stops it."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cyberrange.api import Settings, create_app
from cyberrange.instances import ExpirySweeper


def test_the_flag_is_off_by_default_and_read_from_the_environment() -> None:
    assert Settings().instance_sweeper is False
    assert Settings.from_env({}).instance_sweeper is False
    on = Settings.from_env(
        {
            "CYBERRANGE_INSTANCE_SWEEPER": "true",
            "CYBERRANGE_INSTANCE_SWEEPER_PERIOD_SECONDS": "0.5",
        }
    )
    assert on.instance_sweeper is True and on.instance_sweeper_period_seconds == 0.5
    with pytest.raises(ValidationError):
        Settings.from_env({"CYBERRANGE_INSTANCE_SWEEPER": "perhaps"})
    with pytest.raises(ValidationError):
        Settings(instance_sweeper_period_seconds=0)
    with pytest.raises(ValidationError):
        Settings(instance_sweeper_period_seconds=3601)


def test_default_app_starts_no_sweeper_thread() -> None:
    with TestClient(create_app(Settings())) as client:
        assert not hasattr(client.app.state, "instance_sweeper_thread")  # type: ignore[attr-defined]


def test_enabled_flag_runs_a_tick_and_shutdown_stops_the_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticked = threading.Event()
    real = ExpirySweeper.tick

    def spy(self: ExpirySweeper) -> Any:
        report = real(self)
        ticked.set()
        return report

    monkeypatch.setattr(ExpirySweeper, "tick", spy)
    app = create_app(Settings(instance_sweeper=True, instance_sweeper_period_seconds=0.05))
    with TestClient(app):
        assert ticked.wait(10)  # bounded: a tick ran while the app was up
        runner = app.state.instance_sweeper_thread
        assert runner.alive
    assert runner.alive is False  # the lifespan stopped and joined it
