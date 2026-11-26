"""AC1: both ESXi adapters pass the T06 conformance suite against ``FakeVSphereClient``."""

from __future__ import annotations

import pytest

from cyberrange.adapters.conformance import CONFORMANCE_CHECKS, run_check, run_conformance
from cyberrange.domain import AdapterFamily
from cyberrange.providers.esxi.testing import esxi_subject_factory

ESXI_FAMILIES = (AdapterFamily.COMPUTE, AdapterFamily.NETWORK, AdapterFamily.TELEMETRY)


@pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
@pytest.mark.parametrize("family", ESXI_FAMILIES, ids=lambda f: f.value)
def test_esxi_adapters_conform(family: AdapterFamily, check: str) -> None:
    run_check(check, esxi_subject_factory(family))


@pytest.mark.parametrize("family", ESXI_FAMILIES, ids=lambda f: f.value)
def test_run_conformance_reports_every_check(family: AdapterFamily) -> None:
    report = run_conformance(esxi_subject_factory(family))
    assert report.passed, report.failures
    assert [r.check for r in report.results] == list(CONFORMANCE_CHECKS)
