"""The launch gate (policy decision) and the integration pre-flight, which fails closed."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from cyberrange.domain import DEFAULT_EPOCH, HealthStatus, QuotaRequest, Role
from cyberrange.instances import LaunchGate, PreflightFailedError, preflight
from cyberrange.integrations import IntegrationKind, IntegrationUnavailableError

from .conftest import ADMIN, OWNER, TENANT, Stack, person


def decide(stack: Stack, who: Any, quota: QuotaRequest, gate: LaunchGate | None = None) -> Any:
    gate = gate or stack.instances._gate  # type: ignore[attr-defined]
    return gate.decide(
        who,
        instance_id="ins_000001",
        topology_hash="sha256:" + "b" * 64,
        requested=quota,
        project=None,
        at=DEFAULT_EPOCH,
    )


def test_a_standard_training_launch_is_auto_approved_by_rule(stack: Stack) -> None:
    decision = decide(stack, ADMIN, QuotaRequest(vcpu=4, memory_mb=4096, storage_gb=20))
    assert decision.allowed
    assert "launch.auto_approve.standard_training" in decision.rule_ids


def test_a_request_beyond_the_role_limit_is_denied_with_the_rule(stack: Stack) -> None:
    decision = decide(stack, OWNER, QuotaRequest(vcpu=100_000, memory_mb=1, storage_gb=1))
    assert not decision.allowed
    assert decision.rule_ids and decision.reasons


def test_the_deployment_tenant_quota_is_applied_when_the_bundle_has_none(stack: Stack) -> None:
    gate = stack.instances._gate  # type: ignore[attr-defined]
    over = decide(stack, person("a", Role.TENANT_ADMIN), QuotaRequest(vcpu=2_000), gate)
    assert not over.allowed


class Boom:
    """A health service whose subjects cannot be read."""

    policy = type("P", (), {"stale_after_seconds": 60})()

    def subjects(self) -> Any:
        raise OSError("disk gone with secret://x")


def test_an_unreadable_health_record_refuses_the_launch(stack: Stack) -> None:
    with pytest.raises(PreflightFailedError) as raised:
        preflight(Boom(), tenant=TENANT, connection=None)  # type: ignore[arg-type]
    assert raised.value.details == {"error": "OSError"}
    assert "secret://" not in str(raised.value) and "disk" not in str(raised.value)


def test_preflight_passes_with_a_healthy_platform(stack: Stack) -> None:
    assert preflight(stack.services.integration_health, tenant=TENANT, connection=None) == ()


def fake_health(status: HealthStatus, *, maintenance: bool = False) -> Any:
    state = SimpleNamespace(
        status=status,
        maintenance=maintenance,
        reason="probe_failed",
        last_checked_at=DEFAULT_EPOCH,
    )
    return SimpleNamespace(
        policy=SimpleNamespace(stale_after_seconds=3600),
        clock=SimpleNamespace(now=lambda: DEFAULT_EPOCH),
        subjects=lambda: [SimpleNamespace(kind=IntegrationKind.PLATFORM, id="platform.store")],
        store=SimpleNamespace(find=lambda _id: state),
        run_check=lambda _subject: state,
    )


@pytest.mark.parametrize(
    ("status", "maintenance", "shown"),
    [
        (HealthStatus.DOWN, False, "down"),
        (HealthStatus.UNKNOWN, False, "unknown"),
        (HealthStatus.HEALTHY, True, "maintenance"),
    ],
)
def test_preflight_refuses_a_platform_part_that_is_down_unknown_or_in_maintenance(
    status: HealthStatus, maintenance: bool, shown: str
) -> None:
    with pytest.raises(IntegrationUnavailableError) as raised:
        preflight(fake_health(status, maintenance=maintenance), tenant=TENANT, connection=None)  # type: ignore[arg-type]
    assert raised.value.details["status"] == shown
    assert raised.value.details["integration_id"] == "platform"  # the part's name stays private


def test_a_degraded_platform_part_warns_and_the_launch_goes_ahead() -> None:
    warnings = preflight(fake_health(HealthStatus.DEGRADED), tenant=TENANT, connection=None)  # type: ignore[arg-type]
    assert warnings == ("a platform part is degraded: probe_failed",)
