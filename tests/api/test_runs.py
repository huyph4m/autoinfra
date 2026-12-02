"""Run requests, approvals and start: server-side facts only, distinct approvers, windows."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, Role, SafetyClass

from .conftest import (
    OPERATOR,
    OTHER_ADMIN,
    OTHER_TRAINER,
    TRAINER,
    Who,
    World,
    active_range,
    approve_run,
    resolve,
)


def body(world: World, **extra: Any) -> dict[str, Any]:
    plan = resolve(world.api, world.ids["reservation"])
    return {
        "stimulus_plan_id": plan["plan_id"],
        "range_id": world.ids["range"],
        "seed": 1,
        **extra,
    }


def in_window(world: World) -> None:
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=1))


def test_a_run_is_requested_as_a_draft_pinned_to_the_plan(world: World) -> None:
    in_window(world)
    created = world.api.post("/runs", TRAINER, body(world))
    assert created.status_code == 201
    run = created.json()
    assert run["state"] == "draft" and run["requested_by"] == TRAINER.id
    assert run["range_id"] == world.ids["range"] and run["engines"] == []
    assert run["approval_required_roles"] and run["signed"] is False
    assert run["manifest_hash"].startswith("sha256:")
    assert run["test_case"]["test_case_id"] == "tcs_ipsBaselineHttp"
    assert created.headers["location"] == f"/api/v1/runs/{run['id']}"


def test_only_a_plan_the_resolver_produced_can_run(world: World) -> None:
    in_window(world)
    api = world.api
    unknown = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": "spl_424242", "range_id": world.ids["range"]}
    )
    assert unknown.status_code == 404 and unknown.json()["code"] == "stimulus_plan_not_found"
    # a client cannot send a plan, a manifest or snapshot receipts of its own
    for field in ("plan", "manifest", "snapshot_receipts", "reservation_id"):
        sneaky = api.post("/runs", TRAINER, {**body(world), field: {}})
        assert sneaky.status_code == 422 and sneaky.json()["code"] == "request_invalid"


def test_a_plan_is_bound_to_its_reservation_and_tenant(world: World) -> None:
    in_window(world)
    api = world.api
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=2))  # the sandbox window is open
    mismatched = api.post(
        "/runs",
        TRAINER,
        {
            "stimulus_plan_id": body(world)["stimulus_plan_id"],
            "range_id": world.ids["sandbox_range"],
        },
    )
    assert mismatched.status_code == 409
    assert mismatched.json()["code"] == "plan_reservation_mismatch"

    # another tenant's own active range cannot borrow this tenant's plan
    other_author = Who("author-b", (Role.TEMPLATE_OWNER, Role.TRAINER), "tenant-b")
    other_operator = Who("operator-b", (Role.RANGE_OPERATOR,), "tenant-b")
    _, other_held, other_range = active_range(
        api,
        world.env,
        "trainee-sandbox",
        owner=OTHER_TRAINER,
        author=other_author,
        approver=other_operator,
        days=5,
    )
    borrowed = api.post(
        "/runs",
        OTHER_TRAINER,
        {"stimulus_plan_id": body(world)["stimulus_plan_id"], "range_id": other_range},
    )
    assert borrowed.status_code == 404 and borrowed.json()["code"] == "stimulus_plan_not_found"
    assert other_held["tenant"] == "tenant-b"


def test_creating_a_run_needs_membership_and_the_window(world: World) -> None:
    api = world.api
    plan = body(world)
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=8))  # window closed
    closed = api.post("/runs", TRAINER, plan)
    assert closed.status_code == 403 and "window" in closed.json()["detail"]
    in_window(world)
    assert api.post("/runs", OPERATOR, plan).status_code == 403  # not a run executor
    assert api.post("/runs", OTHER_ADMIN, plan).status_code == 404


def test_a_run_needs_an_active_range_and_a_future_or_current_start(world: World) -> None:
    in_window(world)
    api = world.api
    plan = body(world)
    past = api.post("/runs", TRAINER, {**plan, "starts_at": "2025-12-31T00:00:00Z"})
    assert past.status_code == 422 and past.json()["code"] == "starts_at_in_past"
    torn = api.job_of(api.post(f"/ranges/{world.ids['range']}/teardown", TRAINER, {}), TRAINER)
    assert torn["status"] == "succeeded"
    after = api.post("/runs", TRAINER, plan)
    # T32: the gate tells the policy the reservation is released, so the policy refuses
    # (403) before the route's own closed-reservation check (409) is reached.
    assert after.status_code == 403
    assert after.json()["code"] == "policy_denied"
    assert any("released" in reason for reason in after.json()["details"]["reasons"])


def test_approvals_need_distinct_approvers_holding_the_role(world: World) -> None:
    in_window(world)
    api = world.api
    # the author both requests and holds the approver role: self-approval is refused
    own = api.post("/runs", TRAINER, body(world)).json()
    roles = own["approval_required_roles"]
    assert roles
    requester_who_approves = Who(TRAINER.id, (Role(roles[0]),))
    selfish = api.post(
        f"/runs/{own['id']}/approve",
        requester_who_approves,
        {"role": roles[0], "manifest_hash": own["manifest_hash"]},
    )
    assert selfish.status_code == 403 and selfish.json()["code"] == "self_approval_forbidden"

    # a principal cannot approve as a role they do not hold
    outsider = Who("approver-x", (Role.TEST_OWNER,))
    wrong = api.post(
        f"/runs/{own['id']}/approve",
        outsider,
        {"role": "security_approver", "manifest_hash": own["manifest_hash"]},
    )
    assert wrong.status_code == 403

    # an approval for other content is refused
    approver = Who("approver-y", (Role(roles[0]),))
    stale = api.post(
        f"/runs/{own['id']}/approve",
        approver,
        {"role": roles[0], "manifest_hash": "sha256:" + "1" * 64},
    )
    assert stale.status_code == 403 and stale.json()["code"] == "approval_subject_changed"
    assert api.get(f"/runs/{own['id']}", TRAINER).json()["state"] == "draft"

    # the right approvers, one role each, approve it; the roles still missing shrink
    seen = list(roles)
    run = own
    for role in roles:
        run = approve_run(api, {**run, "approval_required_roles": [role]})
        seen.remove(role)
        assert run["approval_required_roles"] == seen
    assert run["state"] == "approved" and run["signed"] is True
    assert len(run["approvals"]) == len(roles)


def test_a_run_cannot_start_until_its_window_opens(world: World) -> None:
    api = world.api
    in_window(world)
    run = approve_run(
        api,
        api.post(
            "/runs",
            TRAINER,
            body(world, starts_at=(DEFAULT_EPOCH + timedelta(days=1, hours=2)).isoformat()),
        ).json(),
    )
    early = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert early["status"] == "failed" and early["error"]["code"] == "run_window_closed"
    assert api.get(f"/runs/{run['id']}", TRAINER).json()["state"] == "approved"
    world.env.clock.set(DEFAULT_EPOCH + timedelta(days=1, hours=2, minutes=1))
    ok = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert ok["status"] == "succeeded" and ok["result"]["state"] == "closed"
    again = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert again["status"] == "succeeded"  # a second start never repeats the stimulus
    final = api.get(f"/runs/{run['id']}", TRAINER).json()
    assert final["state"] == "closed" and len(final["engines"]) >= 1


def test_runs_are_listed_only_for_those_who_may_see_them(world: World) -> None:
    api = world.api
    assert [r["id"] for r in api.get("/runs", TRAINER).json()["items"]] == [world.ids["run"]]
    assert api.get("/runs", OTHER_ADMIN).json()["items"] == []
    assert api.get("/runs", OPERATOR).json()["count"] == 1


def test_prohibited_safety_class_is_refused_by_the_controller(world: World) -> None:
    in_window(world)
    plan_id = body(world)["stimulus_plan_id"]
    stored = world.services.api_store.get_stimulus_plan(plan_id)
    assert stored is not None
    forged = stored[0].evolve(id="spl_777777", safety_class=SafetyClass.PROHIBITED)
    world.services.api_store.put_stimulus_plan(forged, reservation_id=stored[1])
    response = world.api.post(
        "/runs", TRAINER, {"stimulus_plan_id": "spl_777777", "range_id": world.ids["range"]}
    )
    assert response.status_code == 403 and response.json()["code"] == "prohibited_safety_class"
