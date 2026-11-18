"""Quota primitives: tenant/project limits, per-role limits, reservation approval gate."""

from __future__ import annotations

from types import SimpleNamespace

from cyberrange.domain import QuotaRequest, Role
from cyberrange.policy import (
    BundleQuotaLimits,
    PolicyEngine,
    default_bundle_text,
    load_bundle,
    role_limit,
)

from .conftest import TENANT, make_principal

QUOTA_YAML = """quotas:
  reservation_approval_required: true
  auto_approve_tenants: [dev-tenant]
  tenants:
    - tenant: tenant-a
      limit: {vcpu: 100, memory_mb: 100000, access_grants: 10}
      projects:
        - project: proj-x
          limit: {vcpu: 20}
"""


def engine_with_quotas() -> PolicyEngine:
    text = default_bundle_text()
    head, _, rest = text.partition("quotas:\n")
    roles = rest[rest.index("  roles:") :]
    return PolicyEngine(load_bundle(head + QUOTA_YAML + roles))


def test_limits_shape_matches_inventory_protocol() -> None:
    limits = engine_with_quotas().quota_limits()
    assert isinstance(limits, BundleQuotaLimits)
    assert limits.tenant_limit(TENANT) == QuotaRequest(vcpu=100, memory_mb=100000, access_grants=10)
    assert limits.project_limit(TENANT, "proj-x") == QuotaRequest(vcpu=20)
    assert limits.project_limit(TENANT, "proj-y") is None
    assert limits.tenant_limit("unknown") is None


def test_default_bundle_has_no_tenant_quota_and_denies(engine: PolicyEngine) -> None:
    decision = engine.evaluate_quota(
        make_principal("tom", Role.TRAINER), QuotaRequest(vcpu=1), tenant=TENANT
    )
    assert decision.denied and "quota.no_tenant_limit" in decision.rule_ids


def test_quota_decisions() -> None:
    engine = engine_with_quotas()
    trainer = make_principal("tom", Role.TRAINER)
    ok = engine.evaluate_quota(trainer, QuotaRequest(vcpu=10), tenant=TENANT, project="proj-x")
    assert ok.allowed and ok.rule_ids == ("quota.within_limits",)
    over_tenant = engine.evaluate_quota(
        trainer, QuotaRequest(vcpu=10), tenant=TENANT, tenant_in_use=QuotaRequest(vcpu=95)
    )
    assert over_tenant.denied and "quota.tenant_exceeded" in over_tenant.rule_ids
    over_project = engine.evaluate_quota(
        trainer,
        QuotaRequest(vcpu=10),
        tenant=TENANT,
        project="proj-x",
        project_in_use=QuotaRequest(vcpu=15),
    )
    assert "quota.project_exceeded" in over_project.rule_ids
    over_role = engine.evaluate_quota(trainer, QuotaRequest(vcpu=65), tenant=TENANT)
    assert "quota.role_exceeded" in over_role.rule_ids
    trainee = make_principal("tim", Role.TRAINEE)
    assert engine.evaluate_quota(trainee, QuotaRequest(vcpu=1), tenant=TENANT).denied
    auditor = make_principal("aud", Role.AUDITOR)
    no_role = engine.evaluate_quota(auditor, QuotaRequest(), tenant=TENANT)
    assert "quota.no_role_limit" in no_role.rule_ids
    other = make_principal("x", Role.TRAINER, tenant="tenant-b")
    assert (
        "quota.tenant_mismatch"
        in engine.evaluate_quota(other, QuotaRequest(), tenant=TENANT).rule_ids
    )


def test_role_limit_is_per_dimension_max() -> None:
    quotas = engine_with_quotas().bundle.quotas
    combined = role_limit(quotas, (Role.TRAINER, Role.EVALUATOR))
    assert combined is not None and combined.vcpu == 128
    assert role_limit(quotas, (Role.AUDITOR,)) is None


def test_reservation_approval_gate() -> None:
    gate = engine_with_quotas().reservation_approval_gate()
    assert gate.requires_approval(SimpleNamespace(tenant=TENANT))
    assert not gate.requires_approval(SimpleNamespace(tenant="dev-tenant"))
    default_gate = PolicyEngine.default().reservation_approval_gate()
    assert default_gate.requires_approval(SimpleNamespace(tenant="dev-tenant"))
