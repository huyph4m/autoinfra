"""T46 acceptance 9: the extended conformance suite (health probe, connection reference), and
the building blocks it checks."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from cyberrange.adapters import (
    BUILTIN_CONNECTION_TYPES,
    PROBE_REASONS,
    ConnectionRef,
    ConnectionRequirement,
    ProbeResult,
    ProbeTarget,
    SettingSpec,
)
from cyberrange.adapters.conformance import (
    CONFORMANCE_CHECKS,
    ConformanceFailure,
    ConformanceSubject,
    run_check,
)
from cyberrange.adapters.connection_types import VCENTER
from cyberrange.adapters.mock import MockComputeAdapter
from cyberrange.adapters.model import HealthStatus as AdapterHealth
from cyberrange.adapters.testing import make_context, make_env, subject_factory
from cyberrange.domain import AdapterFamily, AuditEvent, DomainValidationError, HealthStatus

NOW = datetime(2026, 1, 1, tzinfo=UTC)
REF = ConnectionRef(connection_id="con_000001", connection_type="simulated", secret_version=1)


def test_the_suite_has_the_two_new_checks() -> None:
    assert {"probe", "connection_reference"} <= set(CONFORMANCE_CHECKS)


# ---------------------------------------------------------------------- broken adapters


class MutatingProbe(MockComputeAdapter):
    def probe(self, target: ProbeTarget | None = None, **kw: Any) -> ProbeResult:
        self.mock.add(kind="vm", name="probe-scratch", reservation_id=None, running=False)
        return super().probe(target, **kw)


class AlwaysHealthy(MockComputeAdapter):
    def probe(self, target: ProbeTarget | None = None, **kw: Any) -> ProbeResult:
        return ProbeResult(status=HealthStatus.HEALTHY, reason="ok", observed_at=self.clock.now())


class NotAResult(MockComputeAdapter):
    def probe(self, target: ProbeTarget | None = None, **kw: Any) -> Any:
        return {"status": "healthy"}


class AcceptsAnyConnection(MockComputeAdapter):
    def probe(self, target: ProbeTarget | None = None, **kw: Any) -> ProbeResult:
        return ProbeResult(status=HealthStatus.HEALTHY, reason="ok", observed_at=self.clock.now())

    def health(self) -> Any:  # irrelevant to the probe check
        return super().health()


class AuditingProbe(MockComputeAdapter):
    def probe(self, target: ProbeTarget | None = None, **kw: Any) -> ProbeResult:
        self.audit.emit(
            AuditEvent.new(
                clock=self.clock,
                ids=self.ids,
                actor="probe",
                action="adapter.probe",
                subject_type="adapter",
                subject_id=self.name,
                tenant=None,
                correlation_id="cor_000001",
            )
        )
        return super().probe(target, **kw)


@pytest.mark.parametrize("broken", [MutatingProbe, AlwaysHealthy, NotAResult, AuditingProbe])
def test_the_probe_check_catches_broken_probes(broken: type[MockComputeAdapter]) -> None:
    with pytest.raises(ConformanceFailure):
        run_check("probe", subject_factory(AdapterFamily.COMPUTE, broken))


def test_the_probe_check_passes_the_correct_mock() -> None:
    run_check("probe", subject_factory(AdapterFamily.COMPUTE))


def _required_connection_subject() -> ConformanceSubject:
    base = subject_factory(AdapterFamily.COMPUTE)()
    manifest = base.adapter.manifest.evolve(connection=VCENTER).sealed()
    adapter = MockComputeAdapter(
        provider=base.adapter.mock,  # type: ignore[attr-defined]
        manifest=manifest,
        clock=base.clock,
        ids=base.adapter.ids,
        audit=base.adapter.audit,
    )
    base.adapter = adapter
    return base


def test_an_adapter_that_requires_a_connection_refuses_a_context_without_one() -> None:
    run_check("connection_reference", _required_connection_subject)


def test_an_adapter_that_ignores_the_requirement_fails_the_check() -> None:
    class Lax(MockComputeAdapter):
        def _check_context(self, context: Any, now: Any) -> None:
            super()._check_context(context.evolve(connections=dict(context.connections)), now)

    def make() -> ConformanceSubject:
        subject = _required_connection_subject()
        manifest = subject.adapter.manifest
        subject.adapter = Lax(
            provider=subject.adapter.mock,  # type: ignore[attr-defined]
            manifest=manifest,
            clock=subject.clock,
            ids=subject.adapter.ids,
            audit=subject.adapter.audit,
        )
        object.__setattr__(subject.adapter, "_check_context", lambda c, n: None)
        return subject

    with pytest.raises(ConformanceFailure):
        run_check("connection_reference", make)


def test_a_required_wrong_typed_reference_is_refused_by_the_adapter() -> None:
    subject = _required_connection_subject()
    ctx = subject.context.evolve(
        connections={
            "vcenter": ConnectionRef(connection_id="con_000002", connection_type="git_source")
        }
    )
    receipt = subject.adapter.discover(ctx, "k1")
    assert receipt.error_code == "connection_type_mismatch"


# ------------------------------------------------------------------- mock probe outcomes


@pytest.mark.parametrize(
    "settings,verify,status,reason",
    [
        ({"simulate": "healthy"}, True, HealthStatus.HEALTHY, "ok"),
        ({"simulate": "degraded"}, True, HealthStatus.DEGRADED, "degraded"),
        ({"simulate": "down"}, True, HealthStatus.DOWN, "unhealthy"),
        ({"simulate": "unreachable"}, True, HealthStatus.DOWN, "unreachable"),
        ({"simulate": "timeout"}, True, HealthStatus.DOWN, "timeout"),
        ({"simulate": "auth_failure"}, True, HealthStatus.DOWN, "auth_failed"),
        ({"simulate": "tls_failure"}, True, HealthStatus.DOWN, "tls_verification_failed"),
        ({"simulate": "tls_failure"}, False, HealthStatus.DEGRADED, "tls_verification_disabled"),
        ({"simulate": "healthy"}, False, HealthStatus.DEGRADED, "tls_verification_disabled"),
    ],
)
def test_the_mock_probe_answers_each_simulated_outcome(
    settings: dict[str, Any], verify: bool, status: HealthStatus, reason: str
) -> None:
    adapter = make_env().site.compute
    result = adapter.probe(
        ProbeTarget(ref=REF, endpoint="mock.invalid", settings=settings, tls_verify=verify)
    )
    assert (result.status, result.reason) == (status, reason)
    assert result.reason in PROBE_REASONS


def test_the_mock_probe_reports_the_simulated_latency_and_resolves_the_credential() -> None:
    adapter = make_env().site.compute
    calls: list[int] = []

    def credential() -> str:
        calls.append(1)
        return "opaque"

    result = adapter.probe(
        ProbeTarget(ref=REF, endpoint=None, settings={"latency_ms": 42}, credential=credential)
    )
    assert result.latency_ms == 42 and calls == [1]
    assert "opaque" not in result.model_dump_json()


def test_the_default_probe_follows_the_adapters_health() -> None:
    env = make_env()
    assert env.site.network.probe().reason == "ok"
    env.provider.set_health("provider_api", AdapterHealth.DEGRADED)
    assert env.site.network.probe().status is HealthStatus.DEGRADED
    env.provider.set_health("provider_api", AdapterHealth.UNHEALTHY)
    result = env.site.network.probe()
    assert (result.status, result.reason) == (HealthStatus.DOWN, "unhealthy")


def test_a_probe_for_a_foreign_connection_type_is_a_mismatch() -> None:
    adapter = make_env().site.compute
    other = ConnectionRef(connection_id="con_000003", connection_type="vcenter")
    result = adapter.probe(ProbeTarget(ref=other, endpoint=None))
    assert result.reason == "connection_type_mismatch"


# ------------------------------------------------------------ requirement and result models


def test_every_builtin_type_is_well_formed_and_named_once() -> None:
    names = [t.connection_type for t in BUILTIN_CONNECTION_TYPES]
    assert sorted(names) == sorted(set(names))
    assert {"simulated", "vcenter", "container_host", "vpn_gateway", "git_source"} == set(names)
    for requirement in BUILTIN_CONNECTION_TYPES:
        assert requirement.endpoint_setting is not None


def test_the_mock_manifests_declare_the_simulated_type_as_optional() -> None:
    env = make_env()
    for adapter in env.site.adapters:
        requirement = adapter.manifest.connection
        assert requirement is not None and requirement.connection_type == "simulated"
        assert requirement.required is False
        assert adapter.manifest.checksum_ok()


def test_a_manifest_without_a_connection_still_works() -> None:
    manifest = make_env().site.compute.manifest.evolve(connection=None).sealed()
    assert manifest.connection is None and manifest.checksum_ok()


def test_requirement_normalise_applies_defaults_and_rejects_everything_else() -> None:
    requirement = ConnectionRequirement(
        connection_type="demo",
        label="Demo",
        settings=(
            SettingSpec(name="host", required=True, is_endpoint=True),
            SettingSpec(name="mode", choices=("a", "b"), default="a"),
            SettingSpec(name="port", kind="integer", minimum=1, maximum=65535),
            SettingSpec(name="strict", kind="boolean", default=True),
        ),
    )
    assert requirement.normalise({"host": "h.example", "port": 22}) == {
        "host": "h.example",
        "mode": "a",
        "port": 22,
        "strict": True,
    }
    with pytest.raises(DomainValidationError) as caught:
        requirement.normalise({"host": "h", "mode": "z", "port": 0, "strict": "yes", "x": 1})
    codes = {(p["path"], p["code"]) for p in caught.value.details["problems"]}
    assert codes == {
        ("mode", "setting_not_allowed"),
        ("port", "setting_out_of_range"),
        ("strict", "invalid_setting_type"),
        ("x", "unknown_setting"),
    }


def test_requirement_models_reject_bad_declarations() -> None:
    with pytest.raises(ValidationError):
        ConnectionRequirement(
            connection_type="d",
            label="d",
            settings=(SettingSpec(name="a"), SettingSpec(name="a")),
        )
    with pytest.raises(ValidationError):
        SettingSpec(name="a", pattern="(")
    with pytest.raises(ValidationError):
        SettingSpec(name="a", choices=("x",), default="y")
    with pytest.raises(ValidationError):
        ConnectionRequirement(
            connection_type="d",
            label="d",
            settings=(
                SettingSpec(name="a", is_endpoint=True),
                SettingSpec(name="b", is_endpoint=True),
            ),
        )


def test_a_probe_result_needs_a_stable_consistent_reason() -> None:
    with pytest.raises(ValidationError):
        ProbeResult(status=HealthStatus.DOWN, reason="it exploded: 10.0.0.1", observed_at=NOW)
    with pytest.raises(ValidationError):
        ProbeResult(status=HealthStatus.DOWN, reason="ok", observed_at=NOW)
    with pytest.raises(ValidationError):
        ProbeResult(status=HealthStatus.HEALTHY, reason="degraded", observed_at=NOW)
    assert ProbeResult(status=HealthStatus.HEALTHY, reason="ok", observed_at=NOW).latency_ms == 0


def test_a_probe_target_hides_its_endpoint_and_credential_in_repr() -> None:
    target = ProbeTarget(
        ref=REF, endpoint="secret-host.example", credential=lambda: "hunter2-MARKER"
    )
    assert "secret-host" not in repr(target) and "hunter2" not in repr(target)
    assert "secret-host" not in str(target)


def test_a_context_carries_only_a_reference() -> None:
    ctx = make_context(make_env().clock, connections={"simulated": REF})
    dumped = ctx.model_dump_json()
    assert "con_000001" in dumped
    with pytest.raises(DomainValidationError):
        make_context(
            make_env().clock,
            connections={
                "simulated": {
                    "connection_id": "con_000001",
                    "connection_type": "x",
                    "endpoint": "h",
                }
            },
        )


def test_a_manifest_sealed_before_t46_still_verifies() -> None:
    """The esxi compute manifest digest computed on the base commit (9f56be1), before the
    optional ``connection`` field existed, is unchanged while ``connection`` is None."""
    from cyberrange.providers.esxi.manifests import esxi_compute_manifest

    manifest = esxi_compute_manifest()
    assert manifest.connection is None
    pre_t46 = "sha256:027107b64eecf12a8a01d8d48211d0bb6d1c5239315ec0a5fa5fcc41ac89065e"
    assert manifest.content_hash() == pre_t46
    assert manifest.evolve(checksum=pre_t46).checksum_ok()
