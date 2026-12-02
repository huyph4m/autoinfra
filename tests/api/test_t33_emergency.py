"""T33 item 1: emergency disconnect and quarantine over the served API.

RBAC (``access.revoke``) and tenant scoping run before the access service; the route does
nothing but cut access (invariant 7: access first, addresses and compute untouched); it is
idempotent, audited, and fails loudly when a credential cannot be revoked."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.access import GrantStatus
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.domain import DEFAULT_EPOCH, RangeState

from .conftest import (
    ADMIN,
    AUDITOR,
    OPERATOR,
    OTHER_ADMIN,
    SEC_APPROVER,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    World,
    approved_revision,
    reservation,
)

REASON = {"reason": "suspected boundary violation"}


def _path(w: World, tail: str = "emergency-disconnect") -> str:
    return f"/reservations/{w.ids['sandbox_reservation']}/{tail}"


def _with_session(w: World) -> str:
    grant_id = w.ids["grant"]
    session = w.services.access.start_session(
        grant_id, peer_address="203.0.113.7", mfa_verified=True
    )
    return session.id


def _actions(w: World, subject: str) -> list[str]:
    return [r.event.action for r in w.services.audit.query(subject_id=subject)]


def test_an_operator_cuts_every_session_and_grant_and_quarantines(world: World) -> None:
    api = world.api
    session_id = _with_session(world)
    rid = world.ids["sandbox_reservation"]
    assert api.get(_path(world, "quarantine"), OPERATOR).json()["quarantined"] is False

    response = api.post(_path(world), OPERATOR, REASON)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["revoked_grants"] == [world.ids["grant"]]
    assert body["ended_sessions"] == [session_id]
    assert body["quarantined"] is True and body["active_grants"] == 0
    assert body["quarantine"]["actor"] == OPERATOR.id
    assert body["quarantine"]["reason"] == REASON["reason"]

    access = world.services.access
    assert access.active_grants(rid) == () and access.active_sessions(rid) == ()
    grant = access.get_grant(world.ids["grant"])
    assert grant.status is GrantStatus.REVOKED and grant.credentials_revoked
    state = api.get(_path(world, "quarantine"), AUDITOR).json()
    assert state["quarantined"] is True and state["quarantine"]["reason"] == REASON["reason"]
    # the owner's own listing shows the revoked grant and the config is gone
    assert api.get(f"/access-grants/{world.ids['grant']}/config", TRAINER).status_code != 200


def test_quarantine_refuses_new_grants_until_lifted(world: World) -> None:
    world.api.post(_path(world), OPERATOR, REASON)
    again = world.api.post(
        f"/reservations/{world.ids['sandbox_reservation']}/access-grants",
        TRAINER,
        {"protocol": "wireguard", "targets": ["seg-1"]},
    )
    assert again.status_code in (403, 409), again.text
    assert again.json()["code"] == "reservation_quarantined"


def test_the_route_only_cuts_access_and_touches_nothing_else(world: World) -> None:
    """Invariant 7 and plan 10.2: no address is released, nothing is torn down, evidence and
    the range stay; the audit trail shows access ended before the emergency record."""
    rid = world.ids["sandbox_reservation"]
    session_id = _with_session(world)
    held_before = world.services.reservations.get(rid).state
    allocations_before = world.services.reservations.allocations(rid)
    runs_before = world.api.get("/runs", OPERATOR).json()["count"]

    assert world.api.post(_path(world), OPERATOR, REASON).status_code == 200

    assert world.services.reservations.get(rid).state is held_before
    assert world.services.reservations.allocations(rid) == allocations_before
    assert allocations_before  # something would have been released by a teardown
    assert world.services.lifecycle.range_state(world.ids["sandbox_range"]) is RangeState.ACTIVE
    assert world.api.get("/runs", OPERATOR).json()["count"] == runs_before
    events = world.services.audit.query(tenant="tenant-a")
    names = [e.event.action for e in events]
    assert "access.session.end" in names and "access.emergency.disconnect" in names
    assert names.index("access.session.end") < names.index("access.emergency.disconnect")
    last = [e for e in events if e.event.action == "access.emergency.disconnect"][-1].event
    assert last.actor == OPERATOR.id and last.subject_id == rid
    assert list(last.details["ended_sessions"]) == [session_id]
    assert not any(n.startswith(("range.teardown", "reservation.release")) for n in names)
    assert world.services.audit.verify_chain().ok


@pytest.mark.parametrize("who", [OPERATOR, ADMIN, SEC_APPROVER, TRAINER])
def test_stop_authorities_and_the_reservation_trainer_may_disconnect(
    world: World, who: Who
) -> None:
    assert world.api.post(_path(world), who, REASON).status_code == 200


@pytest.mark.parametrize("who", [TRAINEE, AUDITOR])
def test_other_roles_are_refused_audited_and_nothing_changes(world: World, who: Who) -> None:
    response = world.api.post(_path(world), who, REASON)
    assert response.status_code == 403 and response.json()["code"] == "policy_denied"
    assert world.services.access.quarantine_of(world.ids["sandbox_reservation"]) is None
    assert len(world.services.access.active_grants(world.ids["sandbox_reservation"])) == 1
    denied = world.services.audit.query(tenant="tenant-a", actor=who.id)
    assert any(e.event.outcome.value == "denied" for e in denied)


def test_a_trainer_who_is_not_a_member_is_refused(world: World) -> None:
    stranger = Who("trainer-2", TRAINER.roles)
    assert world.api.post(_path(world), stranger, REASON).status_code == 403
    assert world.services.access.quarantine_of(world.ids["sandbox_reservation"]) is None


def test_a_foreign_and_a_missing_reservation_are_the_same_404(world: World) -> None:
    foreign = world.api.post(_path(world), OTHER_ADMIN, REASON)
    missing = world.api.post("/reservations/res_999999/emergency-disconnect", OTHER_ADMIN, REASON)
    assert foreign.status_code == missing.status_code == 404
    rid = world.ids["sandbox_reservation"]
    assert foreign.text.replace(rid, "ID").replace(foreign.json()["instance"], "I") == (
        missing.text.replace("res_999999", "ID").replace(missing.json()["instance"], "I")
    )
    # nothing happened to the real one, and the quarantine view is the same 404
    assert world.services.access.quarantine_of(rid) is None
    assert world.api.get(_path(world, "quarantine"), OTHER_ADMIN).status_code == 404
    assert (
        world.api.post("/reservations/not-an-id/emergency-disconnect", OPERATOR, REASON).status_code
        == 404
    )


def test_repeating_it_is_a_no_op_with_or_without_a_key(world: World) -> None:
    rid = world.ids["sandbox_reservation"]
    first = world.api.post(_path(world), OPERATOR, REASON)
    stamp = first.json()["quarantine"]["quarantined_at"]
    count = len([a for a in _actions(world, rid) if a == "access.emergency.disconnect"])
    assert count == 1

    again = world.api.post(_path(world), ADMIN, {"reason": "second report of the same thing"})
    assert again.status_code == 200
    assert again.json()["revoked_grants"] == [] and again.json()["ended_sessions"] == []
    # the original quarantine (who, when, why) is kept, not overwritten
    assert again.json()["quarantine"]["quarantined_at"] == stamp
    assert again.json()["quarantine"]["actor"] == OPERATOR.id

    headers = {"Idempotency-Key": "drill-1"}
    keyed = world.api.post(_path(world), OPERATOR, REASON, headers=headers)
    replay = world.api.post(_path(world), OPERATOR, REASON, headers=headers)
    assert replay.status_code == 200 and replay.headers["idempotent-replayed"] == "true"
    assert replay.json() == keyed.json()
    changed = world.api.post(_path(world), OPERATOR, {"reason": "other"}, headers=headers)
    assert changed.status_code == 409 and changed.json()["code"] == "idempotency_conflict"
    # the replay did not run the service again: one extra audit event per executed call only
    executed = [a for a in _actions(world, rid) if a == "access.emergency.disconnect"]
    assert len(executed) == 3


def test_disconnect_without_quarantine_cuts_access_only(world: World) -> None:
    body = {**REASON, "quarantine": False}
    response = world.api.post(_path(world), OPERATOR, body)
    assert response.status_code == 200
    assert response.json()["quarantined"] is False and response.json()["quarantine"] is None
    assert response.json()["revoked_grants"] == [world.ids["grant"]]
    state = world.api.get(_path(world, "quarantine"), OPERATOR).json()
    assert state == {
        "reservation_id": world.ids["sandbox_reservation"],
        "quarantined": False,
        "quarantine": None,
    }


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"reason": ""},
        {"reason": "x" * 501},
        {**REASON, "extra": 1},
        {**REASON, "quarantine": "maybe"},
    ],
)
def test_a_malformed_request_is_refused_and_changes_nothing(world: World, body: Any) -> None:
    assert world.api.post(_path(world), OPERATOR, body).status_code == 422
    assert world.services.access.quarantine_of(world.ids["sandbox_reservation"]) is None
    assert len(world.services.access.active_grants(world.ids["sandbox_reservation"])) == 1


def test_a_reservation_with_no_grants_is_quarantined_in_its_own_tenant(world: World) -> None:
    revision = approved_revision(world.api, "trainee-sandbox")
    held = reservation(world.api, revision["id"], world.env, TRAINER, days=5)
    response = world.api.post(f"/reservations/{held['id']}/emergency-disconnect", OPERATOR, REASON)
    assert response.status_code == 200 and response.json()["revoked_grants"] == []
    record = world.services.access.quarantine_of(held["id"])
    assert record is not None and record.tenant == "tenant-a"
    events = world.services.audit.query(subject_id=held["id"])
    assert [e.event.tenant for e in events if e.event.action == "access.emergency.disconnect"] == [
        "tenant-a"
    ]


def test_it_still_works_on_a_cancelled_reservation(world: World) -> None:
    """An emergency is never blocked by the reservation's state or window."""
    rid = world.ids["sandbox_reservation"]
    world.api.post(f"/reservations/{rid}/cancel", TRAINER)
    response = world.api.post(_path(world), OPERATOR, REASON)
    assert response.status_code == 200, response.text
    assert world.services.access.active_grants(rid) == ()


def _sandbox_world(env: Env) -> dict[str, str]:
    """A sandbox reservation with an active range and the trainer's grant, on ``env``."""
    api = env.api
    revision = approved_revision(api, "trainee-sandbox")
    held = reservation(api, revision["id"], env, TRAINER, days=2)
    job = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert job["status"] == "succeeded", job
    env.clock.set(DEFAULT_EPOCH + timedelta(days=2))
    grant = api.post(
        f"/reservations/{held['id']}/access-grants",
        TRAINER,
        {"protocol": "wireguard", "targets": ["seg-1"]},
    )
    assert grant.status_code == 201, grant.text
    return {"reservation": held["id"], "grant": grant.json()["id"]}


def test_a_credential_revocation_failure_is_502_access_is_cut_and_a_retry_finishes(
    make_env: Any,
) -> None:
    keys = FakeKeyProvider()
    env = make_env(keys=keys)
    ids = _sandbox_world(env)
    w = World(env, {"sandbox_reservation": ids["reservation"], "grant": ids["grant"]}, {})
    rid = ids["reservation"]
    keys.fail("revoke")
    headers = {"Idempotency-Key": "retry-1"}
    failed = w.api.post(_path(w), OPERATOR, REASON, headers=headers)
    assert failed.status_code == 502
    assert failed.json()["code"] == "credential_revocation_failed"
    assert failed.json()["details"]["grant_ids"] == [w.ids["grant"]]
    # access is cut and quarantined regardless
    assert w.services.access.active_grants(rid) == ()
    assert w.services.access.quarantine_of(rid) is not None
    assert not w.services.access.get_grant(w.ids["grant"]).credentials_revoked
    failure_events = [
        e.event
        for e in w.services.audit.query(subject_id=rid)
        if e.event.action == "access.emergency.disconnect"
    ]
    assert failure_events[-1].outcome.value == "failure"

    retry = w.api.post(_path(w), OPERATOR, REASON, headers=headers)  # same key: not replayed
    assert retry.status_code == 200 and "idempotent-replayed" in retry.headers
    assert retry.headers["idempotent-replayed"] == "false"
    assert w.services.access.get_grant(w.ids["grant"]).credentials_revoked
