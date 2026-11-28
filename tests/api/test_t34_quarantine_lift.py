"""T34 item 1: lifting a quarantine over the served API.

A separate action (``access.quarantine.lift``) held by tenant admin and security approver
only, never the member trainer whose lab was quarantined and not the operator who stops
labs; reasoned, audited, tenant-scoped, idempotent, and it restores no grant."""

from __future__ import annotations

from typing import Any

import pytest

from .conftest import (
    ADMIN,
    AUDITOR,
    OPERATOR,
    OTHER_ADMIN,
    SEC_APPROVER,
    TRAINEE,
    TRAINER,
    Who,
    World,
)

REASON = {"reason": "cause fixed, change signed off"}
STOP = {"reason": "suspected boundary violation"}


def _lift(w: World, who: Who, body: Any = REASON, **kw: Any) -> Any:
    rid = w.ids["sandbox_reservation"]
    return w.api.post(f"/reservations/{rid}/quarantine/lift", who, body, **kw)


def _quarantine(w: World) -> None:
    rid = w.ids["sandbox_reservation"]
    assert (
        w.api.post(f"/reservations/{rid}/emergency-disconnect", OPERATOR, STOP).status_code == 200
    )


def _actions(w: World) -> list[str]:
    rid = w.ids["sandbox_reservation"]
    return [r.event.action for r in w.services.audit.query(subject_id=rid)]


@pytest.mark.parametrize("who", [ADMIN, SEC_APPROVER])
def test_tenant_admin_and_security_approver_lift_and_it_is_audited(world: World, who: Who) -> None:
    _quarantine(world)
    rid = world.ids["sandbox_reservation"]
    response = _lift(world, who)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "reservation_id": rid,
        "lifted": True,
        "quarantined": False,
        "active_grants": 0,
    }
    assert world.services.access.quarantine_of(rid) is None
    lifts = [
        r.event
        for r in world.services.audit.query(subject_id=rid)
        if r.event.action == "access.quarantine.lift"
    ]
    assert len(lifts) == 1
    assert lifts[0].actor == who.id and lifts[0].tenant == "tenant-a"
    assert lifts[0].details["reason"] == REASON["reason"]
    assert world.services.audit.verify_chain().ok


def test_the_member_trainer_whose_lab_is_quarantined_can_never_lift_it(world: World) -> None:
    _quarantine(world)
    rid = world.ids["sandbox_reservation"]
    response = _lift(world, TRAINER)
    assert response.status_code == 403 and response.json()["code"] == "policy_denied"
    assert world.services.access.quarantine_of(rid) is not None
    denied = world.services.audit.query(tenant="tenant-a", actor=TRAINER.id)
    assert any(e.event.outcome.value == "denied" for e in denied)
    assert "access.quarantine.lift" not in _actions(world)


@pytest.mark.parametrize("who", [OPERATOR, TRAINEE, AUDITOR])
def test_other_roles_are_refused_and_the_quarantine_stays(world: World, who: Who) -> None:
    _quarantine(world)
    response = _lift(world, who)
    assert response.status_code == 403 and response.json()["code"] == "policy_denied"
    assert world.services.access.quarantine_of(world.ids["sandbox_reservation"]) is not None


def test_lifting_restores_no_grant_access_must_be_requested_again(world: World) -> None:
    _quarantine(world)
    rid = world.ids["sandbox_reservation"]
    assert _lift(world, ADMIN).status_code == 200
    assert world.services.access.active_grants(rid) == ()
    revoked = world.services.access.get_grant(world.ids["grant"])
    assert revoked.status.value == "revoked"
    again = world.api.post(
        f"/reservations/{rid}/access-grants",
        TRAINER,
        {"protocol": "wireguard", "targets": ["seg-1"]},
    )
    assert again.status_code == 201, again.text
    assert again.json()["id"] != world.ids["grant"]


def test_a_quarantine_blocks_new_grants_until_it_is_lifted(world: World) -> None:
    _quarantine(world)
    rid = world.ids["sandbox_reservation"]
    body = {"protocol": "wireguard", "targets": ["seg-1"]}
    path = f"/reservations/{rid}/access-grants"
    assert world.api.post(path, TRAINER, body).json()["code"] == "reservation_quarantined"
    _lift(world, SEC_APPROVER)
    assert world.api.post(path, TRAINER, body).status_code == 201


def test_lifting_an_unquarantined_lab_is_a_no_op(world: World) -> None:
    rid = world.ids["sandbox_reservation"]
    before = len(world.services.audit.query(subject_id=rid))
    response = _lift(world, ADMIN)
    assert response.status_code == 200
    assert response.json()["lifted"] is False and response.json()["quarantined"] is False
    assert len(world.services.audit.query(subject_id=rid)) == before
    assert len(world.services.access.active_grants(rid)) == 1


def test_a_repeat_lift_is_a_no_op_and_keeps_the_first_lift_record(world: World) -> None:
    _quarantine(world)
    rid = world.ids["sandbox_reservation"]
    assert _lift(world, ADMIN).json()["lifted"] is True
    assert _lift(world, SEC_APPROVER, {"reason": "again"}).json()["lifted"] is False
    assert _actions(world).count("access.quarantine.lift") == 1
    headers = {"Idempotency-Key": "lift-1"}
    first = _lift(world, ADMIN, headers=headers)
    replay = _lift(world, ADMIN, headers=headers)
    assert replay.headers["idempotent-replayed"] == "true" and replay.json() == first.json()
    changed = _lift(world, ADMIN, {"reason": "different"}, headers=headers)
    assert changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"
    assert world.services.access.quarantine_of(rid) is None


@pytest.mark.parametrize("body", [{}, {"reason": ""}, {"reason": "x" * 501}, {**REASON, "x": 1}])
def test_a_lift_needs_a_reason_and_nothing_else(world: World, body: Any) -> None:
    _quarantine(world)
    assert _lift(world, ADMIN, body).status_code == 422
    assert world.services.access.quarantine_of(world.ids["sandbox_reservation"]) is not None


def test_a_foreign_and_a_missing_reservation_are_the_same_404(world: World) -> None:
    _quarantine(world)
    rid = world.ids["sandbox_reservation"]
    foreign = _lift(world, OTHER_ADMIN)
    missing = world.api.post("/reservations/res_999999/quarantine/lift", OTHER_ADMIN, REASON)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.text.replace(rid, "ID").replace(foreign.json()["instance"], "I") == (
        missing.text.replace("res_999999", "ID").replace(missing.json()["instance"], "I")
    )
    assert world.services.access.quarantine_of(rid) is not None
    malformed = world.api.post("/reservations/not-an-id/quarantine/lift", ADMIN, REASON)
    assert malformed.status_code == 404
