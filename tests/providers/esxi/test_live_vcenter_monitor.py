"""T74 criterion 6: OPT-IN live read-only poll against a real vCenter Server.

Skipped in all default gates unless ``CYBERRANGE_LIVE_VCENTER_MONITOR=1`` and a valid
vCenter endpoint, resolvable ``secret://`` credential variables, and the optional
``pyVmomi`` extra are present. Performs one read-only ``connect()`` and ``snapshot()``
and disconnects cleanly without modifying vCenter.
"""

from __future__ import annotations

import os

import pytest

from cyberrange.domain import SystemClock
from cyberrange.providers.esxi import (
    PyVmomiMonitorReader,
    VSphereMonitorSnapshot,
    live_vcenter_monitor_gate,
)

_GATE = live_vcenter_monitor_gate(os.environ)

pytestmark = pytest.mark.skipif(not _GATE.ok, reason=_GATE.reason)


def test_live_vcenter_read_only_monitor_snapshot() -> None:
    assert _GATE.endpoint is not None and _GATE.credential_ref is not None
    reader = PyVmomiMonitorReader(
        endpoint=_GATE.endpoint,
        credential_ref=_GATE.credential_ref,
        verify_tls=_GATE.verify_tls,
        clock=SystemClock(),
    )
    try:
        about = reader.connect()
        assert about.api_type == "VirtualCenter"
        snapshot = reader.snapshot()
        assert isinstance(snapshot, VSphereMonitorSnapshot)
        assert snapshot.platform.api_type == "VirtualCenter"
        assert snapshot.simulated is False
        assert snapshot.endpoint == _GATE.endpoint
    finally:
        reader.disconnect()
