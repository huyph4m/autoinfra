"""The ``health_scheduler`` setting starts the scheduler thread with the app and stops it."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cyberrange.api import Settings, create_app
from cyberrange.integrations import HealthScheduler


def test_the_flag_is_off_by_default_and_read_from_the_environment() -> None:
    assert Settings().health_scheduler is False
    assert Settings.from_env({}).health_scheduler is False
    on = Settings.from_env(
        {"CYBERRANGE_HEALTH_SCHEDULER": "true", "CYBERRANGE_HEALTH_PERIOD_SECONDS": "0.5"}
    )
    assert on.health_scheduler is True and on.health_period_seconds == 0.5
    with pytest.raises(ValidationError):
        Settings.from_env({"CYBERRANGE_HEALTH_SCHEDULER": "perhaps"})
    with pytest.raises(ValidationError):
        Settings(health_period_seconds=0)


def test_default_app_starts_no_scheduler_thread() -> None:
    with TestClient(create_app(Settings())) as client:
        assert not hasattr(client.app.state, "health_thread")  # type: ignore[attr-defined]


def test_enabled_flag_runs_a_tick_and_shutdown_stops_the_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ticked = threading.Event()
    real = HealthScheduler.tick

    def spy(self: HealthScheduler) -> Any:
        report = real(self)
        ticked.set()
        return report

    monkeypatch.setattr(HealthScheduler, "tick", spy)
    app = create_app(Settings(health_scheduler=True, health_period_seconds=0.05))
    with TestClient(app):
        assert ticked.wait(10)  # bounded: a tick ran while the app was up
        runner = app.state.health_thread
        assert runner.alive
        states = app.state.services.integration_health.store.list_states()
        assert {s.integration_id for s in states} >= {"plt_database"}
    assert runner.alive is False  # the lifespan stopped and joined it
