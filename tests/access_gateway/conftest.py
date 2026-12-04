"""Guards that keep the default gate away from real gateways and the network.

Every test runs with ``socket.socket.connect`` and ``subprocess.Popen`` replaced by functions
that fail the test, unless it carries the opt-in ``live_vpn_gateway`` marker (skipped unless
``CYBERRANGE_LIVE_VPN_GATEWAY=1``; see ``test_live_gateway.py`` and ``docs/runbooks/vpn.md``).
"""

from __future__ import annotations

import socket
import subprocess
from collections.abc import Iterator

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "live_vpn_gateway: opt-in; talks to a real WireGuard gateway agent "
        "(CYBERRANGE_LIVE_VPN_GATEWAY=1)",
    )


@pytest.fixture(autouse=True)
def _no_processes_or_network(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    if request.node.get_closest_marker("live_vpn_gateway"):
        yield
        return

    def no_popen(*args: object, **kwargs: object) -> None:
        raise AssertionError("a default test started a process")

    def no_connect(*args: object, **kwargs: object) -> None:
        raise AssertionError("a default test opened a network connection")

    monkeypatch.setattr(subprocess, "Popen", no_popen)
    monkeypatch.setattr(socket.socket, "connect", no_connect)
    yield
