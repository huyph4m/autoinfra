"""AC1: the runner passes the T06 conformance suite against the simulated engine."""

from __future__ import annotations

import pytest

from cyberrange.adapters.conformance import CONFORMANCE_CHECKS, run_check, run_conformance
from cyberrange.iac.testing import iac_subject_factory


@pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
def test_iac_adapter_conforms(check: str, tmp_path) -> None:
    run_check(check, iac_subject_factory(tmp_path))


def test_run_conformance_reports_every_check(tmp_path) -> None:
    report = run_conformance(iac_subject_factory(tmp_path))
    assert report.passed, report.failures
    assert [r.check for r in report.results] == list(CONFORMANCE_CHECKS)
