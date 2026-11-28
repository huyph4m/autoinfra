"""OPT-IN live smoke test against a real vCenter (distributed switch) site (amendment A1).

Skipped unless ``CYBERRANGE_LIVE_VCENTER=1`` and everything the gate needs is set (see
``docs/runbooks/live-vcenter-smoke.md``). It is the only test that mutates real
infrastructure; it never runs in CI by default (CI sets none of these variables) and it
removes every object it creates (see ``live_smoke.run_smoke``).
"""

from __future__ import annotations

import os

import pytest

from cyberrange.api import Settings, build_services
from cyberrange.domain import RandomIdFactory, SystemClock

from .harness import BIG_QUOTA, TENANT
from .live_smoke import DEFAULT_TEMPLATE, TEMPLATE_VAR, SmokeSkipped, live_vcenter_gate, run_smoke

_GATE = live_vcenter_gate(os.environ)

pytestmark = pytest.mark.skipif(not _GATE.ok, reason=_GATE.reason)


def test_vcenter_provision_and_full_deprovision() -> None:
    # Real clock, real random IDs (so object names never collide with an earlier run), and
    # the real PyVmomiClient for exactly the one opted-in site (Settings.from_env reads
    # CYBERRANGE_ESXI_REAL_SITES and CYBERRANGE_INVENTORY_FILE).
    settings = Settings.from_env(
        {**os.environ, "CYBERRANGE_JOB_EXECUTOR": "inline", "CYBERRANGE_STORAGE": "memory"}
    ).model_copy(update={"tenant_quotas": {TENANT: BIG_QUOTA}})
    assert set(settings.esxi_sites) == {_GATE.site}
    services = build_services(settings, clock=SystemClock(), ids=RandomIdFactory())
    try:
        try:
            report = run_smoke(
                services,
                site=str(_GATE.site),
                template=os.environ.get(TEMPLATE_VAR, DEFAULT_TEMPLATE),
            )
        except SmokeSkipped as skipped:
            pytest.skip(str(skipped))
        assert report.torn_down_state == "archived" and report.leftovers == ()
    finally:
        services.close()
