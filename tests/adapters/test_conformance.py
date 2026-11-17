"""AC1: the mock adapters pass the conformance suite; broken adapters fail it."""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.adapters import ExecutionReceipt, InMemoryReceiptStore
from cyberrange.adapters.conformance import (
    CONFORMANCE_CHECKS,
    ConformanceFailure,
    ConformanceSubject,
    run_check,
    run_conformance,
)
from cyberrange.adapters.contract import Call
from cyberrange.adapters.mock import MockComputeAdapter, mock_manifest
from cyberrange.adapters.testing import approve, compute_scenario, make_env, req, subject_factory
from cyberrange.domain import AdapterFamily

MOCK_FAMILIES = (
    AdapterFamily.COMPUTE,
    AdapterFamily.NETWORK,
    AdapterFamily.PHYSICAL_LAB,
    AdapterFamily.TELEMETRY,
)


@pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
@pytest.mark.parametrize("family", MOCK_FAMILIES, ids=lambda f: f.value)
def test_mock_adapters_conform(family: AdapterFamily, check: str) -> None:
    run_check(check, subject_factory(family))


def test_run_conformance_reports_every_check() -> None:
    report = run_conformance(subject_factory(AdapterFamily.COMPUTE))
    assert report.passed, report.failures
    assert [r.check for r in report.results] == list(CONFORMANCE_CHECKS)


# -- deliberately broken sample adapters ---------------------------------------------


class LeakyComputeAdapter(MockComputeAdapter):
    """Creates a hidden scratch disk with every clone, never reports it, never cleans it."""

    def do_compute_vm_clone(self, call: Call) -> None:
        super().do_compute_vm_clone(call)
        if self.mock.by_name(call.reservation_id, f"{call.target}-scratch", ("disk",)) is None:
            self.mock.add(
                kind="disk",
                name=f"{call.target}-scratch",
                reservation_id=call.reservation_id,
                tenant=call.context.tenant,
            )


class ForgetfulStore(InMemoryReceiptStore):
    """Never remembers power-on receipts."""

    def put(self, receipt: ExecutionReceipt) -> None:
        if receipt.operation != "compute.workload.power_on":
            super().put(receipt)


class NonIdempotentStartAdapter(MockComputeAdapter):
    """Boots again (and counts it) every time power_on is repeated with the same key."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            receipts=ForgetfulStore(), **{k: v for k, v in kwargs.items() if k != "receipts"}
        )

    def do_compute_workload_power_on(self, call: Call) -> None:
        workload = self._ready(call)
        boots = workload.attributes.get("boots", 0)
        self.update(call, workload, running=True, attributes={"power": "on", "boots": boots + 1})


def _broken_subject(cls: type[MockComputeAdapter]) -> ConformanceSubject:
    env = make_env()
    adapter = cls(
        provider=env.provider,
        manifest=approve(mock_manifest(AdapterFamily.COMPUTE), env.clock, env.ids),
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
    )
    return ConformanceSubject(
        adapter=adapter,
        clock=env.clock,
        context=env.ctx_a,
        other_context=env.ctx_b,
        scenario=compute_scenario,
        start=req("compute.workload.power_on", "c.web.on", "web"),
        inventory=env.provider.inventory,  # provider truth, not the adapter's own view
    )


def test_leaky_adapter_fails_conformance() -> None:
    report = run_conformance(lambda: _broken_subject(LeakyComputeAdapter))
    failed = {r.check for r in report.failures}
    assert {"created_resources_reported", "cleanup_receipts"} <= failed
    with pytest.raises(ConformanceFailure, match=r"does not list|remain after cleanup"):
        run_check("cleanup_receipts", lambda: _broken_subject(LeakyComputeAdapter))


def test_non_idempotent_start_fails_conformance() -> None:
    report = run_conformance(lambda: _broken_subject(NonIdempotentStartAdapter))
    failed = {r.check for r in report.failures}
    assert "idempotent_repeat" in failed
    with pytest.raises(ConformanceFailure, match=r"compute\.workload\.power_on"):
        run_check("idempotent_repeat", lambda: _broken_subject(NonIdempotentStartAdapter))
