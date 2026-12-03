"""T39 review: a principal holding only a custom (non-built-in) role is denied, never a crash."""

from __future__ import annotations

import pytest

from cyberrange.domain import Principal
from cyberrange.policy import Action, Effect, PolicyEngine

from .conftest import INSIDE, PROJECT, TENANT, make_reservation, make_resource


@pytest.mark.parametrize("action", sorted(Action, key=str))
def test_custom_role_principal_is_denied_cleanly(engine: PolicyEngine, action: Action) -> None:
    principal = Principal.parse(
        {"id": "user-1", "tenant": TENANT, "roles": ["acme.soc_lead"], "projects": [PROJECT]}
    )
    resource = make_resource(make_reservation(grants=()))
    decision = engine.authorize(principal, action, resource, at=INSIDE)
    assert decision.effect is Effect.DENY
    assert decision.rule_ids[-1] == "default.deny"
    assert "acme.soc_lead" in " ".join(decision.reasons)
