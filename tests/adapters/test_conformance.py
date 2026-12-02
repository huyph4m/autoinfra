"""AC1: the mock adapters pass the conformance suite; broken adapters fail it."""

from __future__ import annotations

import pytest

from cyberrange.adapters import HealthCheckResult, HealthReport, HealthStatus, Observation
from cyberrange.adapters.conformance import (
    CONFORMANCE_CHECKS,
    ConformanceFailure,
    run_check,
    run_conformance,
)
from cyberrange.adapters.contract import Call
from cyberrange.adapters.mock import (
    FaultMode,
    MockAdapter,
    MockComputeAdapter,
    MockPhysicalLabAdapter,
)
from cyberrange.adapters.testing import make_env, req, subject_factory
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
# Each is judged with exactly the subject construction the correct mocks pass with
# (``subject_factory(family, adapter_cls=...)``): provider-truth inventory, seeded site
# infrastructure, timeout injection, health breaking.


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


class NonIdempotentStartAdapter(MockComputeAdapter):
    """Boots again (and counts it) whenever power_on runs, even for the same key."""

    def do_compute_workload_power_on(self, call: Call) -> None:
        workload = self._ready(call)
        boots = workload.attributes.get("boots", 0)
        self.update(call, workload, running=True, attributes={"power": "on", "boots": boots + 1})


class DupOnRetryAdapter(MockComputeAdapter):
    """A clone handler that ignores its idempotency key: every run makes a new VM."""

    def do_compute_vm_clone(self, call: Call) -> None:
        taken = {r.name for r in self.mock.inventory(call.reservation_id)}
        name, n = call.target, 0
        while name in taken:
            n += 1
            name = f"{call.target}-{n}"
        vm = self.mock.add(
            kind="vm",
            name=name,
            reservation_id=call.reservation_id,
            tenant=call.context.tenant,
            idempotency_key=call.key,
            attributes={"template": call.param("template"), "power": "off"},
        )
        call.record_created(vm)


class StopAllAdapter(MockComputeAdapter):
    """Its safe stop powers off every running VM at the site, any reservation's."""

    def do_lifecycle_stop(self, call: Call) -> None:
        for res in self.mock.inventory(kinds=("vm", "container")):
            if res.running:
                self.mock.replace(res.evolve(running=False))
                if res.reservation_id == call.reservation_id:
                    call.record_affected(res)


class EatsUnownedAdapter(MockComputeAdapter):
    """Its cleanup also deletes unowned VMs (site templates) it finds."""

    def do_lifecycle_cleanup(self, call: Call) -> None:
        super().do_lifecycle_cleanup(call)
        for res in self.mock.inventory(kinds=("vm",)):
            if res.reservation_id is None:
                self.mock.remove(res.id)


class PhysicalEatsDevicesAdapter(MockPhysicalLabAdapter):
    """Its cleanup also deletes the site's DUT devices it had leased."""

    def do_lifecycle_cleanup(self, call: Call) -> None:
        devices = [r.parent_id for r in self.provider_inventory(call.reservation_id) if r.parent_id]
        super().do_lifecycle_cleanup(call)
        for device_id in devices:
            if self.mock.find(device_id) is not None and self.mock.get(device_id).kind == "device":
                self.mock.remove(device_id)


class SickButHealthyAdapter(MockComputeAdapter):
    """Always reports healthy, whatever the backend says."""

    def check_health(self) -> tuple[HealthCheckResult, ...]:
        return (HealthCheckResult(name="provider_api", status=HealthStatus.HEALTHY),)


class OrphanOnTimeoutAdapter(MockComputeAdapter):
    """Models the vSphere failure: the clone completes but the timeout hits before the
    reservation tag is applied, leaving an untagged VM; the retry finds nothing by key or
    tag and clones again."""

    def do_compute_vm_clone(self, call: Call) -> None:
        if call.flags.get("fault") is FaultMode.TIMEOUT:
            self.mock.add(kind="vm", name=f"{call.target}-clone-untagged")
            return
        super().do_compute_vm_clone(call)


class ObserveLiesAdapter(MockComputeAdapter):
    """health() is truthful, but lifecycle.observe always reports healthy."""

    def do_lifecycle_observe(self, call: Call) -> None:
        call.observation = Observation(
            health=HealthReport.from_checks(
                adapter=self.name,
                checks=(HealthCheckResult(name="provider_api", status=HealthStatus.HEALTHY),),
                observed_at=self.clock.now(),
            ),
            progress=self.progress(call.context),
        )


class ImpureExportAdapter(MockComputeAdapter):
    """Its export_artifacts (a read) powers the reservation's VMs off."""

    def do_lifecycle_export_artifacts(self, call: Call) -> None:
        for res in self.provider_inventory(call.reservation_id):
            if res.running:
                self.mock.replace(res.evolve(running=False))


BROKEN: list[tuple[type[MockAdapter], AdapterFamily, set[str]]] = [
    (OrphanOnTimeoutAdapter, AdapterFamily.COMPUTE, {"retry_after_timeout"}),
    (ObserveLiesAdapter, AdapterFamily.COMPUTE, {"health"}),
    (ImpureExportAdapter, AdapterFamily.COMPUTE, {"reads_are_pure"}),
    (
        LeakyComputeAdapter,
        AdapterFamily.COMPUTE,
        {"created_resources_reported", "cleanup_receipts"},
    ),
    (NonIdempotentStartAdapter, AdapterFamily.COMPUTE, {"idempotent_replay"}),
    (DupOnRetryAdapter, AdapterFamily.COMPUTE, {"idempotent_replay", "retry_after_timeout"}),
    (StopAllAdapter, AdapterFamily.COMPUTE, {"safe_stop"}),
    (EatsUnownedAdapter, AdapterFamily.COMPUTE, {"cleanup_isolated"}),
    (PhysicalEatsDevicesAdapter, AdapterFamily.PHYSICAL_LAB, {"cleanup_isolated"}),
    (SickButHealthyAdapter, AdapterFamily.COMPUTE, {"health"}),
]


@pytest.mark.parametrize(
    ("cls", "family", "expected"), BROKEN, ids=lambda v: getattr(v, "__name__", None)
)
def test_broken_adapter_fails_conformance(
    cls: type[MockAdapter], family: AdapterFamily, expected: set[str]
) -> None:
    report = run_conformance(subject_factory(family, adapter_cls=cls))
    failed = {r.check for r in report.failures}
    assert expected <= failed, (failed, [r.message for r in report.failures])
    for check in expected:
        with pytest.raises(ConformanceFailure):
            run_check(check, subject_factory(family, adapter_cls=cls))


def test_dup_on_retry_really_duplicates_after_timeout() -> None:
    """What the retry check guards against, shown directly."""
    env = make_env()
    adapter = DupOnRetryAdapter(
        provider=env.provider,
        manifest=env.site.compute.manifest,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
    )
    env.provider.faults.inject(FaultMode.TIMEOUT, operation="compute.vm.clone")
    request = req("compute.vm.clone", "k", "web", template="t")
    assert not adapter.execute(env.ctx_a, request).ok
    assert adapter.execute(env.ctx_a, request).ok
    assert len(env.provider.inventory(env.ctx_a.reservation_id)) == 2


def test_subject_without_unowned_infrastructure_fails_isolation_checks() -> None:
    def make():  # type: ignore[no-untyped-def]
        subject = subject_factory(AdapterFamily.COMPUTE)()
        subject.seed_unowned = None
        subject.inventory = lambda: [
            r for r in subject.adapter.provider_inventory() if r.reservation_id is not None
        ]
        return subject

    with pytest.raises(ConformanceFailure, match="unowned"):
        run_check("cleanup_isolated", make)
    with pytest.raises(ConformanceFailure, match="unowned"):
        run_check("safe_stop", make)


def test_retry_check_requires_timeout_injection() -> None:
    def make():  # type: ignore[no-untyped-def]
        subject = subject_factory(AdapterFamily.COMPUTE)()
        subject.inject_timeout = None
        return subject

    with pytest.raises(ConformanceFailure, match="inject_timeout"):
        run_check("retry_after_timeout", make)
