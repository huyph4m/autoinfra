"""AC1: all four stimulus adapters pass the T06 conformance suite.

Each adapter is judged with the default subject construction from ``conftest`` (shared
simulated provider, provider-truth inventory, seeded site infrastructure, timeout
injection and health breaking).
"""

from __future__ import annotations

import pytest

from cyberrange.adapters.conformance import CONFORMANCE_CHECKS, run_check, run_conformance

from .conftest import STIMULUS_TOOLS, stimulus_subject_factory


@pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
@pytest.mark.parametrize("tool", STIMULUS_TOOLS)
def test_stimulus_adapter_conforms(tool: str, check: str) -> None:
    run_check(check, stimulus_subject_factory(tool))


@pytest.mark.parametrize("tool", STIMULUS_TOOLS)
def test_run_conformance_reports_every_check(tool: str) -> None:
    report = run_conformance(stimulus_subject_factory(tool))
    assert report.passed, report.failures
    assert [r.check for r in report.results] == list(CONFORMANCE_CHECKS)
