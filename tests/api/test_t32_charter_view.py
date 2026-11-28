"""T32 item 2: charter reads ask the dedicated ``poc.charter_view`` action, not a composite."""

from __future__ import annotations

from cyberrange.policy import Action

from .conftest import ADMIN, AUDITOR, TRAINEE, TRAINER, Env, approved_revision
from .poc_world import EVALUATOR_WHO, create_charter


def _spy(env: Env) -> list[Action]:
    asked: list[Action] = []
    policy = env.services.policy
    real = policy.authorize

    def authorize(principal, action, resource, **kwargs):  # type: ignore[no-untyped-def]
        asked.append(action)
        return real(principal, action, resource, **kwargs)

    policy.authorize = authorize  # type: ignore[method-assign]
    return asked


def test_charter_reads_use_the_dedicated_view_action(env: Env) -> None:
    created = create_charter(env.api, approved_revision(env.api)["id"])
    charter_id = created.json()["id"]
    asked = _spy(env)
    assert env.api.get(f"/poc/charters/{charter_id}", AUDITOR).status_code == 200
    assert env.api.get("/poc/charters", ADMIN).status_code == 200
    assert Action.POC_CHARTER_VIEW in asked
    assert Action.POC_CHARTER_APPROVE not in asked
    assert Action.AUDIT_VIEW not in asked
    assert Action.POC_CHARTER_CREATE not in asked


def test_a_refused_reader_is_refused_on_the_view_action_and_a_named_party_still_reads(
    env: Env,
) -> None:
    created = create_charter(env.api, approved_revision(env.api)["id"])
    charter_id = created.json()["id"]
    asked = _spy(env)
    assert env.api.get(f"/poc/charters/{charter_id}", TRAINEE).status_code == 403
    assert asked == [Action.POC_CHARTER_VIEW, Action.POC_CHARTER_VIEW]
    assert env.api.get(f"/poc/charters/{charter_id}", EVALUATOR_WHO).status_code == 200
    assert env.api.get(f"/poc/charters/{charter_id}", TRAINER).status_code == 200
