"""Bundle loading: versioned, hashed, and fail-closed validation."""

from __future__ import annotations

import pytest

from cyberrange.domain import DomainValidationError, SafetyClass
from cyberrange.policy import (
    PolicyBundle,
    PolicyEngine,
    default_bundle_text,
    load_bundle,
    load_default_bundle,
)


def test_default_bundle_loads_with_version_and_hash() -> None:
    bundle = load_default_bundle()
    assert bundle.version == "2026.11.0"
    assert bundle.ref.content_hash == bundle.compute_hash()
    assert load_default_bundle().ref == bundle.ref
    assert PolicyEngine.default().ref == bundle.ref


def test_round_trip_keeps_hash() -> None:
    bundle = load_default_bundle()
    assert PolicyBundle.from_yaml(bundle.to_yaml()).ref == bundle.ref
    assert PolicyBundle.from_json(bundle.to_json()).ref == bundle.ref


def test_rule_order_does_not_change_hash() -> None:
    bundle = load_default_bundle()
    shuffled = bundle.evolve(authorization=tuple(reversed(bundle.authorization)))
    assert shuffled.compute_hash() == bundle.compute_hash()


def test_any_change_changes_hash() -> None:
    bundle = load_default_bundle()
    text = default_bundle_text().replace("max_rate_pps: 100000", "max_rate_pps: 50000")
    assert load_bundle(text).compute_hash() != bundle.compute_hash()


def bad(old: str, new: str, count: int = 1) -> str:
    text = default_bundle_text()
    assert old in text, old
    return text.replace(old, new, count)


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        (bad("actions: [catalog.view]", "actions: [catalog.destroy]"), "actions"),
        (bad("roles: [template_owner]\n", "roles: [superuser]\n"), "roles"),
        (bad("conditions: [project_member]", "conditions: [always]"), "conditions"),
        (bad('version: "2026.11.0"', 'version: "2026.11.0"\nallow_all: true'), "allow_all"),
        (
            bad("id: authz.template.publish", "id: authz.catalog.view"),
            "duplicate_rule_id",
        ),
        (
            bad(
                "    conditions: [reservation_member, within_window]\n  - id: authz.range.reset",
                "    conditions: [reservation_member]\n  - id: authz.range.reset",
            ),
            "range_access_requires_membership",
        ),
        (
            bad("approver_roles: [security_approver]\n", "approver_roles: [trainee]\n"),
            "not_an_approver_role",
        ),
        (
            bad("approver_roles: [template_owner]", "approver_roles: [test_owner]"),
            "below_safety_floor",
        ),
        (
            bad(
                "approver_roles: [security_approver, network_approver]",
                "approver_roles: [security_approver]",
            ),
            "below_safety_floor",
        ),
        (
            bad(
                "requirements: [named_target, bounded_duration]\n", "requirements: [named_target]\n"
            ),
            "below_safety_floor",
        ),
        (
            bad(
                "                   stop_authority, operator_visibility]",
                "                   operator_visibility]",
            ),
            "below_safety_floor",
        ),
        (
            bad(
                "safety:\n",
                "safety:\n  prohibited:\n    id: safety.prohibited\n"
                "    approver_roles: [security_approver]\n",
            ),
            "prohibited",
        ),
        (bad("min_prefixlen_v4: 24", "min_prefixlen_v4: 0"), "min_prefixlen_v4"),
        (bad("management_prefixes: []", 'management_prefixes: ["10.0.0.1/8"]'), "invalid_prefix"),
        (
            bad(
                "    roles: [template_owner]\n",
                "    roles: [template_owner]\n    roles: [trainer]\n",
            ),
            "duplicate",
        ),
    ],
)
def test_invalid_bundles_rejected(text: str, fragment: str) -> None:
    with pytest.raises(DomainValidationError) as info:
        load_bundle(text)
    assert info.value.code == "invalid_policy_bundle"
    assert fragment in str(info.value.details) + info.value.message


def test_bundle_can_strengthen_safety_rules() -> None:
    text = bad(
        "approver_roles: [template_owner]", "approver_roles: [template_owner, range_operator]"
    )
    engine = PolicyEngine(load_bundle(text))
    roles = engine.required_approver_roles(SafetyClass.STANDARD_TRAINING)
    assert len(roles) == 2


def test_empty_bundle_rejected() -> None:
    with pytest.raises(DomainValidationError):
        load_bundle("version: x\n")
