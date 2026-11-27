"""T31 item 1: a closed reservation is never approved, whatever its approval status says.

A released reservation keeps ``approval_status=approved`` (only expiry, rejection and
revocation change it), so the policy needs the stored lifecycle state to fail closed."""

from __future__ import annotations

import pytest

from cyberrange.domain import Role
from cyberrange.policy import Action, PolicyEngine

from .conftest import INSIDE, make_principal, make_reservation, make_resource

WINDOW_ACTIONS = (
    Action.RANGE_CONNECT,
    Action.ACCESS_REQUEST,
    Action.RANGE_RESET,
    Action.RUN_CREATE,
    Action.RUN_START,
)


def _ask(engine: PolicyEngine, state: str | None, action: Action, role: Role = Role.TRAINER):
    reservation = make_reservation(owner="alice", grants=(("alice", role),))
    resource = make_resource(reservation, reservation_state=state)
    return engine.authorize(make_principal("alice", role), action, resource, at=INSIDE)


@pytest.mark.parametrize("action", WINDOW_ACTIONS)
def test_a_held_reservation_is_allowed_as_before(engine: PolicyEngine, action: Action) -> None:
    assert _ask(engine, "held", action).allowed
    assert _ask(engine, None, action).allowed  # no stored record to consult: approval status only


@pytest.mark.parametrize("state", ["released", "expired", "revoked", "rejected", "unheard-of"])
@pytest.mark.parametrize("action", WINDOW_ACTIONS)
def test_a_reservation_that_is_not_held_is_never_active(
    engine: PolicyEngine, action: Action, state: str
) -> None:
    decision = _ask(engine, state, action)
    assert decision.denied
    assert any(f"is {state}, not held" in r for r in decision.reasons)


def test_reading_a_closed_reservations_range_is_still_allowed(engine: PolicyEngine) -> None:
    # evidence and status stay viewable after release (safety invariant 5)
    assert _ask(engine, "released", Action.RANGE_VIEW).allowed
    assert _ask(engine, "released", Action.RUN_VIEW).allowed
