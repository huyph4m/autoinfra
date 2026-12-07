"""The two gates a launch passes before anything is allocated (task T53, decision D14):
the policy decision and the integration pre-flight.

Policy (:class:`LaunchGate`)
    ``evaluate_launch`` (T41) approves the lowest safety class within quota by rule
    (``launch.auto_approve.standard_training``, recorded on the instance); a higher class keeps
    the plan section 11 approvers and a launch with unmet approvals is refused here, since an
    instance is never created pending someone else's approval. An instance of a scenario runs
    no stimulus: the launch itself generates no traffic (declared as the minimum rate), and a
    run on it is gated again by the run controller's own safety evaluation. Tenant limits that
    the deployment configures outside the policy bundle (``Settings.tenant_quotas``) are the
    limits the reservation service enforces, so they stand in for the bundle's own tenant entry
    here; the bundle's role limits and approval rules are never relaxed.

Pre-flight (:func:`preflight`)
    The target connection (if the launch names one) and every platform part the deployment
    monitors must be shown available: an integration in maintenance or down is a refusal, a
    degraded one is a warning recorded on the instance, and one that cannot be read at all is a
    refusal (``preflight_failed``): fail closed.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from cyberrange.domain import (
    CyberRangeError,
    HealthStatus,
    Principal,
    QuotaRequest,
    SafetyClass,
)
from cyberrange.instances.errors import PreflightFailedError
from cyberrange.integrations import (
    IntegrationHealthService,
    IntegrationKind,
    IntegrationUnavailableError,
    PreflightDecision,
)
from cyberrange.inventory import QuotaLimits
from cyberrange.policy import PolicyDecision, PolicyEngine, SafetyContext, evaluate_launch
from cyberrange.policy.bundle import QuotaPolicy, TenantQuota

APPROVAL_ACTOR = "policy.launch"
"""The actor recorded on the reservation approval that a launch decision made by rule."""
LAUNCH_SUBJECT = "instance"


class LaunchGate:
    """Decides a launch with ``evaluate_launch`` against the engine's bundle."""

    def __init__(self, engine: PolicyEngine, limits: QuotaLimits | None = None) -> None:
        self._engine = engine
        self._limits = limits

    def decide(
        self,
        principal: Principal,
        *,
        instance_id: str,
        topology_hash: str,
        requested: QuotaRequest,
        project: str | None,
        at: datetime,
    ) -> PolicyDecision:
        bundle = self._engine.bundle
        tenant = principal.tenant
        if self._limits is not None:
            limit = self._limits.tenant_limit(tenant)
            existing = bundle.quotas.tenant_entry(tenant)
            if limit is not None:
                others = tuple(t for t in bundle.quotas.tenants if t.tenant != tenant)
                projects = existing.projects if existing is not None else ()
                quotas: QuotaPolicy = bundle.quotas.evolve(
                    tenants=(*others, TenantQuota(tenant=tenant, limit=limit, projects=projects))
                )
                bundle = bundle.evolve(quotas=quotas)
            elif existing is not None:
                others = tuple(t for t in bundle.quotas.tenants if t.tenant != tenant)
                bundle = bundle.evolve(quotas=bundle.quotas.evolve(tenants=others))
        context = SafetyContext(
            subject_type=LAUNCH_SUBJECT,
            subject_id=instance_id,
            subject_hash=topology_hash,
            tenant=tenant,
            safety_class=SafetyClass.STANDARD_TRAINING,
            requested_by=principal.id,
            range_isolated=True,
            rate_pps=1,
        )
        return evaluate_launch(
            bundle,
            self._engine.ref,
            principal,
            context,
            requested,
            project=project,
            at=at,
        )


def preflight(
    health: IntegrationHealthService, *, tenant: str, connection: str | None
) -> tuple[str, ...]:
    """Check what the launch depends on; return the warnings to record, or raise.

    A refusal is :class:`~cyberrange.integrations.IntegrationUnavailableError` (the
    integration's own, naming its status and reason); a connection the tenant may not use is
    the integration service's single 404; anything unexpected is
    :class:`PreflightFailedError`, never an allow."""
    warnings: list[str] = []
    try:
        if connection is not None:
            result = health.require_launch(tenant, connection)
            warnings.extend(result.warnings)
            if result.decision is PreflightDecision.WARN and not result.warnings:
                warnings.append(f"integration {connection} is {result.status.value}")
        warnings.extend(_platform_parts(health))
    except CyberRangeError:
        raise
    except Exception as exc:
        raise PreflightFailedError(
            "the integration pre-flight could not be completed",
            details={"error": type(exc).__name__},
        ) from None
    return tuple(dict.fromkeys(warnings))


def _platform_parts(health: IntegrationHealthService) -> list[str]:
    """The platform parts the deployment monitors: down or unknown (after a fresh check) or in
    maintenance refuses the launch; degraded warns. Stale or missing records are re-checked."""
    warnings: list[str] = []
    stale = timedelta(seconds=health.policy.stale_after_seconds)
    for subject in health.subjects():
        if subject.kind is not IntegrationKind.PLATFORM:
            continue
        state = health.store.find(subject.id)
        if (
            state is None
            or state.last_checked_at is None
            or state.status is HealthStatus.UNKNOWN
            or health.clock.now() - state.last_checked_at > stale
        ):
            state = health.run_check(subject)
        if state.maintenance or state.status in (HealthStatus.DOWN, HealthStatus.UNKNOWN):
            raise IntegrationUnavailableError(
                "a platform part is not available for a new launch",
                details={
                    "integration_id": "platform",  # the part's name is for platform admins
                    "status": "maintenance" if state.maintenance else state.status.value,
                    "reason": "maintenance" if state.maintenance else state.reason,
                },
            )
        if state.status is HealthStatus.DEGRADED:
            warnings.append(f"a platform part is degraded: {state.reason}")
    return warnings
