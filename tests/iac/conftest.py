"""Guards that keep the default gate away from real tools and the network.

* Every test runs with ``subprocess.Popen`` and ``socket.socket.connect`` replaced by
  functions that fail the test, unless it carries the ``fake_binary`` marker (runs a test-only
  script from ``tmp_path``, never a real engine) or the opt-in ``live_iac`` marker.
* ``live_iac`` tests are skipped unless ``CYBERRANGE_LIVE_IAC=1`` (see ``test_live_real.py`` and
  ``docs/runbooks/iac.md``).
"""

from __future__ import annotations

import socket
import subprocess
from collections.abc import Iterator

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "live_iac: opt-in; runs real IaC engines (CYBERRANGE_LIVE_IAC=1)"
    )
    config.addinivalue_line("markers", "fake_binary: runs a test-only fake engine script")


@pytest.fixture(autouse=True)
def _no_processes_or_network(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if request.node.get_closest_marker("fake_binary") or request.node.get_closest_marker(
        "live_iac"
    ):
        yield
        return

    def no_popen(*args: object, **kwargs: object) -> None:
        raise AssertionError("a default test started a process")

    def no_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("a default test opened a network connection")

    monkeypatch.setattr(subprocess, "Popen", no_popen)
    monkeypatch.setattr(socket.socket, "connect", no_connect)
    yield
