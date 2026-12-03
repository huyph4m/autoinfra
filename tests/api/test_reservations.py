"""Reservation routes: quota, projects, conflicts, approval, cancel, extend."""

from __future__ import annotations

from typing import Any

from cyberrange.api import Settings
from cyberrange.inventory import ReservationState

from .conftest import (
    ADMIN,
    AUTHOR,
    OPERATOR,
    OTHER_ADMIN,
    TENANT,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    active_range,
    approved_revision,
    reservation,
    window,
)


def test_a_tenant_without_a_quota_is_denied(make_env: Any) -> None:
    env = make_env(settings=Settings(identity="test_headers"))  # no quotas anywhere
    revision = approved_revision(env.api)
    response = env.api.post(
        "/reservations", TRAINER, {"revision_id": revision["id"], "window": window(env)}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "policy_denied" or "quota" in response.text
    assert env.services.reservations.list() == ()  # nothing was held


def test_a_project_reservation_needs_project_membership(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    body = {"revision_id": revision["id"], "window": window(env), "project": "proj-x"}
    assert api.post("/reservations", TRAINER, body).status_code == 403
    member = Who("trainer-p", TRAINER.roles, projects=("proj-x",))
    created = api.post("/reservations", member, body)
    assert created.status_code == 201 and created.json()["project"] == "proj-x"
    rid = created.json()["id"]
    assert api.get(f"/reservations/{rid}", member).status_code == 200
    assert api.get(f"/reservations/{rid}", TRAINER).status_code == 403  # not in the project
    assert api.get("/reservations", TRAINER).json()["items"] == []


def test_exhausted_site_resources_are_refused_and_rolled_back(env: Env) -> None:
    api = env.api
    revision = approved_revision(api, "trainee-sandbox")
    body = {"revision_id": revision["id"], "window": window(env)}
    statuses = []
    for _ in range(12):
        response = api.post("/reservations", TRAINER, body)
        statuses.append(response.status_code)
        if response.status_code != 201:
            break
    assert statuses[0] == 201 and statuses[-1] == 409, statuses
    refused = response.json()
    assert refused["status"] == 409 and refused["code"] == "allocation_failed"
    held = env.services.reservations.list(tenant=TENANT, state=ReservationState.HELD)
    assert len(held) == len(statuses) - 1  # the refused request left nothing held
    leftovers = env.services.allocations.list()
    assert {a.reservation_id for a in leftovers} == {r.id for r in held}


def test_reject_frees_everything_it_held(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env, approve=False)
    assert (
        api.post(f"/reservations/{held['id']}/reject", TRAINER, {"reason": "x"}).status_code == 403
    )
    rejected = api.post(f"/reservations/{held['id']}/reject", OPERATOR, {"reason": "not now"})
    assert rejected.status_code == 200 and rejected.json()["state"] == "rejected"
    assert env.services.allocations.list(reservation_id=held["id"]) == ()
    again = reservation(api, revision["id"], env)  # the window is free again
    assert again["id"] != held["id"]


def test_approval_is_for_operators_and_admins_only(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env, approve=False)
    assert api.post(f"/reservations/{held['id']}/approve", TRAINER).status_code == 403
    assert api.post(f"/reservations/{held['id']}/approve", TRAINEE).status_code == 403
    assert api.post(f"/reservations/{held['id']}/approve", OTHER_ADMIN).status_code == 404
    approved = api.post(f"/reservations/{held['id']}/approve", ADMIN)
    assert approved.status_code == 200 and approved.json()["approval_status"] == "approved"
    again = api.post(f"/reservations/{held['id']}/approve", OPERATOR)
    assert again.status_code == 409 and again.json()["code"] == "invalid_approval_state"


def test_cancel_never_frees_a_live_range(env: Env) -> None:
    api = env.api
    _, held, range_id = active_range(api, env)
    refused = api.post(f"/reservations/{held['id']}/cancel", TRAINER)
    assert refused.status_code == 409 and refused.json()["code"] == "range_exists"
    assert refused.json()["details"]["range_id"] == range_id
    assert api.get(f"/reservations/{held['id']}", TRAINER).json()["state"] == "held"
    assert env.services.allocations.list(reservation_id=held["id"])
    api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
    closed = api.post(f"/reservations/{held['id']}/cancel", TRAINER)
    assert closed.status_code == 409 and closed.json()["code"] == "reservation_closed"


def test_cancel_releases_a_reservation_without_a_range(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env)
    assert api.post(f"/reservations/{held['id']}/cancel", TRAINEE).status_code == 403
    cancelled = api.post(f"/reservations/{held['id']}/cancel", TRAINER)
    assert cancelled.status_code == 200 and cancelled.json()["state"] == "released"
    assert cancelled.json()["close_reason"] == "cancelled by trainer-1"
    assert env.services.allocations.list(reservation_id=held["id"]) == ()


def test_extension_is_limited_by_the_reservations_policy(env: Env) -> None:
    """A compiled reservation carries the default expiry policy (T44): three extensions are
    allowed, the fourth is refused with ``extension_limit``."""
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env)
    for hour in (8, 9, 10):
        ok = api.post(
            f"/reservations/{held['id']}/extend",
            OPERATOR,
            {"new_end": f"2026-01-02T{hour:02d}:00:00Z"},
        )
        assert ok.status_code == 200, ok.text
    response = api.post(
        f"/reservations/{held['id']}/extend", OPERATOR, {"new_end": "2026-01-02T11:00:00Z"}
    )
    assert response.status_code == 409 and response.json()["code"] == "extension_limit"
    assert (
        api.post(
            f"/reservations/{held['id']}/extend", TRAINER, {"new_end": "2026-01-02T12:00:00Z"}
        ).status_code
        == 403
    )


def test_plan_view_lists_every_step_and_membership_gates_the_reservation(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env)
    plan = api.get(f"/reservations/{held['id']}/plan", TRAINER).json()
    stages = {s["stage"] for s in plan["step_details"]}
    assert len(stages) > 3 and plan["plan_hash"].startswith("sha256:")
    assert all({"id", "operation", "target", "depends_on"} <= set(s) for s in plan["step_details"])
    assert plan["steps"] == sum(plan["stages"].values())
    assert api.get(f"/reservations/{held['id']}", TRAINEE).status_code == 403  # not a member
    assert api.get(f"/reservations/{held['id']}", AUTHOR).status_code == 200  # tenant trainers
