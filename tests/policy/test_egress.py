"""Acceptance 5: egress evaluation is default deny with exact approved prefixes only."""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.domain import EgressRule, Plane
from cyberrange.policy import Effect, EgressContext, EgressRequest, PolicyEngine

from .conftest import OTHER_TENANT, TENANT

APPROVED = EgressRule(
    id="enclave-https",
    destination="198.51.100.0/24",
    protocol="tcp",
    ports=(443,),
    justification="POC enclave web tier",
)
APPROVED_V6 = EgressRule(
    id="enclave-v6",
    destination="2001:db8:1:2::/64",
    protocol="udp",
    ports=(53,),
    justification="POC enclave resolver",
)


def context(**overrides: Any) -> EgressContext:
    data: dict[str, Any] = {
        "tenant": TENANT,
        "approved": (APPROVED, APPROVED_V6),
        "management_prefixes": ("192.0.2.0/24",),
        "tenant_prefixes": {TENANT: ("10.10.0.0/16",), OTHER_TENANT: ("203.0.113.0/24",)},
    }
    data.update(overrides)
    return EgressContext(**data)


def req(
    destination: str, protocol: str = "tcp", port: int | None = 443, **kw: Any
) -> EgressRequest:
    return EgressRequest(tenant=TENANT, destination=destination, protocol=protocol, port=port, **kw)


def test_exact_approved_prefix_allowed(engine: PolicyEngine) -> None:
    decision = engine.evaluate_egress(req("198.51.100.0/24"), context())
    assert decision.effect is Effect.ALLOW
    assert decision.rule_ids == ("egress.approved_prefix",)
    host = engine.evaluate_egress(req("198.51.100.7"), context())
    assert host.allowed
    v6 = engine.evaluate_egress(req("2001:db8:1:2::/64", "udp", 53), context())
    assert v6.allowed


@pytest.mark.parametrize(
    ("destination", "rule_id"),
    [
        ("0.0.0.0/0", "egress.default_route"),
        ("::/0", "egress.default_route"),
        ("10.0.0.0/8", "egress.private_wide"),
        ("172.16.0.0/12", "egress.private_wide"),
        ("192.168.0.0/16", "egress.private_wide"),
        ("172.0.0.0/8", "egress.private_wide"),
        ("fc00::/7", "egress.private_wide"),
        ("198.51.0.0/16", "egress.overbroad"),
        ("198.51.100.0/23", "egress.overbroad"),
        ("2001:db8::/32", "egress.overbroad"),
        ("169.254.169.254", "egress.reserved_destination"),
        ("127.0.0.1", "egress.reserved_destination"),
        ("224.0.0.0/24", "egress.reserved_destination"),
        ("fe80::/64", "egress.reserved_destination"),
        ("::ffff:192.0.2.0/120", "egress.reserved_destination"),
        ("::ffff:a00:0/104", "egress.reserved_destination"),
        ("64:ff9b::c000:200/120", "egress.reserved_destination"),
        ("2002:c000:200::/48", "egress.reserved_destination"),
        ("::1", "egress.reserved_destination"),
        ("192.0.2.0/24", "egress.management_plane"),
        ("192.0.2.10", "egress.management_plane"),
        ("203.0.113.5", "egress.cross_tenant"),
        ("not-an-ip", "egress.invalid_destination"),
        ("198.51.100.1/24", "egress.invalid_destination"),
    ],
)
def test_rejected_destinations(engine: PolicyEngine, destination: str, rule_id: str) -> None:
    decision = engine.evaluate_egress(req(destination), context())
    assert decision.effect is Effect.DENY
    assert rule_id in decision.rule_ids


def test_broad_destinations_rejected_even_if_approved(engine: PolicyEngine) -> None:
    """An allowance that is itself too broad never makes anything inside it reachable."""
    for prefix in ("0.0.0.0/0", "10.0.0.0/8", "100.64.0.0/10"):
        broad = EgressRule(
            id="broad", destination=prefix, protocol="tcp", ports=(443,), justification="x"
        )
        ctx = context(approved=(broad,))
        decision = engine.evaluate_egress(req("100.64.1.0/24"), ctx)
        assert decision.denied
        if prefix == "100.64.0.0/10":
            assert "egress.overbroad" in decision.rule_ids


def test_management_and_cross_tenant_rejected_even_if_approved(engine: PolicyEngine) -> None:
    mgmt = EgressRule(
        id="mgmt", destination="192.0.2.0/24", protocol="tcp", ports=(443,), justification="x"
    )
    other = EgressRule(
        id="other", destination="203.0.113.0/24", protocol="tcp", ports=(443,), justification="x"
    )
    ctx = context(approved=(mgmt, other))
    assert "egress.management_plane" in engine.evaluate_egress(req("192.0.2.0/24"), ctx).rule_ids
    assert "egress.cross_tenant" in engine.evaluate_egress(req("203.0.113.0/24"), ctx).rule_ids


def test_bundle_management_prefixes_apply(engine: PolicyEngine) -> None:
    from cyberrange.policy import default_bundle_text, load_bundle

    text = default_bundle_text().replace(
        "  management_prefixes: []", '  management_prefixes: ["198.51.100.0/25"]'
    )
    strict = PolicyEngine(load_bundle(text))
    decision = strict.evaluate_egress(req("198.51.100.7"), context())
    assert decision.denied and "egress.management_plane" in decision.rule_ids


def test_default_deny_when_nothing_approved(engine: PolicyEngine) -> None:
    decision = engine.evaluate_egress(req("198.51.100.0/24"), context(approved=()))
    assert decision.denied
    assert decision.rule_ids == ("egress.default_deny",)


@pytest.mark.parametrize(
    ("destination", "protocol", "port"),
    [
        ("198.51.100.0/24", "tcp", 80),  # wrong port
        ("198.51.100.0/24", "udp", 443),  # wrong protocol
        ("198.51.101.0/24", "tcp", 443),  # outside the allowance
        ("198.51.100.0/24", "tcp", None),  # no port
        ("198.51.100.0/24", "any", None),  # no protocol
    ],
)
def test_non_matching_requests_denied(
    engine: PolicyEngine, destination: str, protocol: str, port: int | None
) -> None:
    assert engine.evaluate_egress(req(destination, protocol, port), context()).denied


@pytest.mark.parametrize("plane", [Plane.MANAGEMENT, Plane.CONTROL, Plane.EVIDENCE, Plane.ACCESS])
def test_restricted_planes_denied(engine: PolicyEngine, plane: Plane) -> None:
    decision = engine.evaluate_egress(req("198.51.100.0/24", destination_plane=plane), context())
    assert decision.denied and "egress.restricted_plane" in decision.rule_ids


def test_unbounded_allowance_is_unusable(engine: PolicyEngine) -> None:
    portless = EgressRule(
        id="portless", destination="198.51.100.0/24", protocol="tcp", justification="x"
    )
    assert engine.evaluate_egress(req("198.51.100.0/24"), context(approved=(portless,))).denied
    any_proto = EgressRule(
        id="any", destination="198.51.100.0/24", protocol="any", justification="x"
    )
    assert engine.evaluate_egress(
        req("198.51.100.0/24", "any", None), context(approved=(any_proto,))
    ).denied


def test_request_for_other_tenant_context_denied(engine: PolicyEngine) -> None:
    request = EgressRequest(
        tenant=OTHER_TENANT, destination="198.51.100.0/24", protocol="tcp", port=443
    )
    assert "egress.tenant_mismatch" in engine.evaluate_egress(request, context()).rule_ids


def test_rule_set_evaluation(engine: PolicyEngine) -> None:
    ok = engine.evaluate_egress_rules([APPROVED, APPROVED_V6], context())
    assert ok.allowed and ok.rule_ids == ("egress.allowances_valid",)
    halves = [
        EgressRule(
            id=f"h{i}",
            destination=f"198.51.{i}.0/24",
            protocol="tcp",
            ports=(443,),
            justification="x",
        )
        for i in range(256)
    ]
    aggregate = engine.evaluate_egress_rules(halves, context())
    assert aggregate.denied and "egress.aggregate_overbroad" in aggregate.rule_ids
    default = EgressRule(
        id="all", destination="0.0.0.0/0", protocol="tcp", ports=(443,), justification="x"
    )
    assert "egress.default_route" in engine.evaluate_egress_rules([default], context()).rule_ids
