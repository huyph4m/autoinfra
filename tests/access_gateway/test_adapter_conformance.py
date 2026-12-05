"""Criterion 2: the gateway adapter passes the T06 conformance suite on the simulated gateway."""

from __future__ import annotations

import pytest

from cyberrange.adapters.conformance import CONFORMANCE_CHECKS, ConformanceSubject, run_check
from cyberrange.adapters.mock import FaultMode
from cyberrange.adapters.testing import RES_A, RES_B

from .harness import build, grant_request


def subject() -> ConformanceSubject:
    rig = build()
    return ConformanceSubject(
        adapter=rig.adapter,
        clock=rig.clock,
        context=rig.ctx(RES_A, "cor_000001"),
        other_context=rig.ctx(RES_B, "cor_000002"),
        scenario=(
            grant_request("alice"),
            grant_request("bob", ("10.20.1.10/32",)),
        ),
        inventory=rig.provider.inventory,
        seed_unowned=lambda: rig.provider.add(kind="grant", name="site-spare", running=True),
        inject_timeout=lambda op: rig.provider.faults.inject(FaultMode.TIMEOUT, operation=op),
        make_unhealthy=lambda: rig.gateway.set_healthy(False),
    )


@pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
def test_gateway_adapter_conforms(check: str) -> None:
    run_check(check, subject)
