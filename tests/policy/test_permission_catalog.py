"""T41 acceptance 1: every action maps to exactly one catalog permission; bundles fail closed."""

from __future__ import annotations

import pytest

from cyberrange.domain import DomainValidationError
from cyberrange.policy import (
    PERMISSION_CATALOG,
    Action,
    PolicyEngine,
    actions_for,
    catalog_by_area,
    default_bundle_text,
    load_bundle,
    permission_for,
)

RULE = "authorization:\n  - id: authz.extra\n    permissions: [catalog.view]\n    roles: [{role}]\n"


def test_every_action_maps_to_exactly_one_permission() -> None:
    mapped = [permission_for(a) for a in Action]
    assert len(set(mapped)) == len(mapped)
    assert set(mapped) == set(PERMISSION_CATALOG)
    for action in Action:
        assert actions_for(permission_for(action)) == (action,)


def test_every_bundle_rule_action_is_in_the_catalog(engine: PolicyEngine) -> None:
    for rule in engine.bundle.authorization:
        for action in rule.actions:
            assert permission_for(action) in PERMISSION_CATALOG


def test_catalog_is_grouped_and_described() -> None:
    groups = catalog_by_area()
    assert {"topology", "range", "run", "evidence", "governance"} <= set(groups)
    for specs in groups.values():
        for spec in specs:
            assert spec.description.strip()


def test_rule_naming_unknown_permission_fails_to_load() -> None:
    bad = default_bundle_text().replace(
        "authorization:\n",
        "authorization:\n  - id: authz.bogus\n    permissions: [topology.teleport]\n"
        "    roles: [trainer]\n",
        1,
    )
    with pytest.raises(DomainValidationError) as err:
        load_bundle(bad)
    assert "topology.teleport" in str(err.value.details) + err.value.message


def test_rule_naming_catalog_permission_loads_and_expands() -> None:
    text = default_bundle_text().replace(
        "authorization:\n",
        RULE.format(role="viewer_x"),
        1,
    )
    with pytest.raises(DomainValidationError):  # viewer_x is not a Role: still closed
        load_bundle(text)
    ok = default_bundle_text().replace(
        "authorization:\n",
        RULE.format(role="trainee"),
        1,
    )
    rule = next(r for r in load_bundle(ok).authorization if r.id == "authz.extra")
    assert [a.value for a in rule.actions] == ["catalog.view"]


def test_unknown_action_still_fails_to_load() -> None:
    bad = default_bundle_text().replace("actions: [catalog.view]", "actions: [catalog.nuke]", 1)
    with pytest.raises(DomainValidationError):
        load_bundle(bad)
