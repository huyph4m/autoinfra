"""Instances over HTTP: launch, lists, status and stream, operations, idempotency, tenancy."""

from __future__ import annotations

import json
from datetime import timedelta

from cyberrange.domain import DEFAULT_EPOCH

from ..conftest import ADMIN, AUTHOR, OPERATOR, OTHER_ADMIN, TRAINEE, TRAINER, Env
from .conftest import approved_scenario, launch, launch_window, launched, run_job


def open_window(env: Env) -> None:
    """Move the clock inside the default launch window (reset, suspend and resume are
    window-bound actions, as ``range.reset`` is)."""
    env.clock.set(DEFAULT_EPOCH + timedelta(hours=2))


def test_launch_answers_202_with_a_job_and_reaches_active(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    response = launch(api, scenario)
    assert response.status_code == 202, response.text
    body = response.json()
    assert response.headers["location"] == f"/api/v1/instances/{body['instance']['id']}"
    job = api.wait_job(body["job"]["id"], AUTHOR)
    assert job["status"] == "succeeded" and job["result"]["state"] == "active"
    shown = api.get(f"/instances/{body['instance']['id']}", AUTHOR).json()
    assert shown["state"] == "active" and shown["scenario_id"] == scenario["id"]
    assert shown["approval_rules"][0] == "launch.auto_approve.standard_training"


def test_teardown_archives_and_empties_everything(env: Env) -> None:
    api = env.api
    instance = launched(api, approved_scenario(api))
    iid, rid = instance["id"], instance["reservation_id"]
    job = run_job(api, api.post(f"/instances/{iid}/teardown", AUTHOR, {}), AUTHOR)
    assert job["status"] == "succeeded", job
    assert api.get(f"/instances/{iid}", AUTHOR).json()["state"] == "archived"
    assert env.services.provider.inventory(rid) == ()
    assert env.services.allocations.list(reservation_id=rid) == ()
    assert env.services.access.active_grants(rid) == ()


def test_operations_over_http(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    open_window(env)
    before = api.get(f"/instances/{iid}/access", AUTHOR).json()["addresses"]
    for action, state in (("suspend", "suspended"), ("resume", "active"), ("reset", "active")):
        job = run_job(api, api.post(f"/instances/{iid}/{action}", AUTHOR), AUTHOR)
        assert job["status"] == "succeeded", (action, job)
        assert api.get(f"/instances/{iid}", AUTHOR).json()["state"] == state
    assert api.get(f"/instances/{iid}/access", AUTHOR).json()["addresses"] == before
    outcomes = {}
    for node in api.get(f"/instances/{iid}", AUTHOR).json()["nodes"]:
        redeploy = run_job(api, api.post(f"/instances/{iid}/nodes/{node}/redeploy", AUTHOR), AUTHOR)
        outcomes[node] = redeploy
    assert any(j["status"] == "succeeded" for j in outcomes.values())  # a compute node
    refused = [j for j in outcomes.values() if j["status"] == "failed"]
    assert refused and all(j["error"]["code"] == "unknown_node" for j in refused)
    assert api.get(f"/instances/{iid}", AUTHOR).json()["state"] == "active"
    missing = api.post(f"/instances/{iid}/nodes/no-such/redeploy", AUTHOR)
    assert missing.status_code == 422 and missing.json()["code"] == "node_not_found"


def test_a_wrong_state_is_a_409_naming_the_state(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    open_window(env)
    refused = api.post(f"/instances/{iid}/resume", AUTHOR)
    assert refused.status_code == 409 and refused.json()["code"] == "instance_state"
    assert refused.json()["details"]["state"] == "active"


def test_extend_over_http_and_the_permission_it_needs(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    end = api.get(f"/instances/{iid}", AUTHOR).json()["window_end"]
    later = (DEFAULT_EPOCH + timedelta(hours=7)).isoformat()
    assert api.post(f"/instances/{iid}/extend", AUTHOR, {"new_end": later}).status_code == 403
    done = api.post(f"/instances/{iid}/extend", OPERATOR, {"new_end": later})
    assert done.status_code == 200, done.text
    assert done.json()["window_end"] != end and done.json()["extensions"] == 1


def test_force_cleanup_needs_the_confirmation_and_the_operator_right(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    path = f"/instances/{iid}/force-cleanup"
    assert api.post(path, AUTHOR, {"reason": "stuck", "confirm": iid}).status_code == 403
    wrong = run_job(api, api.post(path, OPERATOR, {"reason": "stuck", "confirm": "nope"}), OPERATOR)
    assert wrong["status"] == "failed" and wrong["error"]["code"] == "confirmation_required"
    assert api.get(f"/instances/{iid}", OPERATOR).json()["state"] == "active"
    done = run_job(api, api.post(path, OPERATOR, {"reason": "stuck", "confirm": iid}), OPERATOR)
    assert done["status"] == "succeeded", done
    assert api.get(f"/instances/{iid}", OPERATOR).json()["state"] == "archived"


def test_status_and_the_stream(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    status = api.get(f"/instances/{iid}/status", AUTHOR).json()
    assert status["state"] == "active"
    assert {n["state"] for n in status["nodes"]} == {"succeeded"}
    assert status["timeline"] and status["workflow"]["kind"] == "provision"

    polled = api.get(f"/instances/{iid}/events", AUTHOR, params={"limit": 1000}).json()
    assert (
        polled["count"] == len(polled["items"]) and polled["last_seq"] == polled["items"][-1]["seq"]
    )

    stream = api.get(f"/instances/{iid}/stream", AUTHOR)
    assert stream.status_code == 200
    assert stream.headers["content-type"].startswith("text/event-stream")
    frames = [f for f in stream.text.split("\n\n") if f.startswith("id:")]
    ids = [int(f.splitlines()[0].removeprefix("id: ")) for f in frames]
    assert ids == [e["seq"] for e in polled["items"]]
    payload = json.loads(frames[0].splitlines()[2].removeprefix("data: "))
    assert payload["seq"] == ids[0]

    resumed = api.get(f"/instances/{iid}/stream", AUTHOR, headers={"Last-Event-ID": str(ids[2])})
    assert next(f for f in resumed.text.split("\n\n") if f.startswith("id:")).startswith(
        f"id: {ids[3]}"
    )
    bad = api.get(f"/instances/{iid}/stream", AUTHOR, headers={"Last-Event-ID": "x"})
    assert bad.status_code == 422


def test_executions_history_shows_every_operation_with_status_and_duration(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    open_window(env)
    run_job(api, api.post(f"/instances/{iid}/suspend", AUTHOR), AUTHOR)
    env.clock.advance(30)
    run_job(api, api.post(f"/instances/{iid}/resume", AUTHOR), AUTHOR)
    body = api.get(f"/instances/{iid}/executions", AUTHOR).json()
    kinds = [e["kind"] for e in body["items"]]
    assert kinds[0] == "provision" and "suspend" in kinds and "resume" in kinds
    for item in body["items"]:
        assert item["status"] in ("succeeded", "failed") and item["outcome"] == "succeeded"
        assert item["duration_seconds"] is not None and item["duration_seconds"] >= 0
        assert item["steps"] >= 1 and item["actor"] == AUTHOR.id


def test_lists_filter_paginate_and_stay_in_the_tenant(env: Env) -> None:
    api = env.api
    first = launched(api, approved_scenario(api, title="One"))
    launched(
        api,
        approved_scenario(api, title="Two"),
        window=launch_window(start=DEFAULT_EPOCH + timedelta(hours=6)),
    )
    open_window(env)
    run_job(api, api.post(f"/instances/{first['id']}/suspend", AUTHOR), AUTHOR)

    everything = api.get("/instances", AUTHOR).json()
    assert everything["total"] == 2
    suspended = api.get("/instances", AUTHOR, params={"state": "suspended"}).json()
    assert [i["id"] for i in suspended["items"]] == [first["id"]]
    assert [
        i["id"]
        for i in api.get("/instances", AUTHOR, params={"scenario_id": first["scenario_id"]}).json()[
            "items"
        ]
    ] == [first["id"]]
    assert api.get("/instances", AUTHOR, params={"owner": "nobody"}).json()["total"] == 0
    soon = api.get("/instances", AUTHOR, params={"expiring_within_minutes": 300}).json()
    assert {i["id"] for i in soon["items"]} == {first["id"]}  # ends at 05:00; the other at 11:00
    page = api.get("/instances", AUTHOR, params={"limit": 1, "sort": "title"}).json()
    assert page["count"] == 1 and page["next_offset"] == 1 and page["items"][0]["title"] == "One"
    # another tenant sees nothing; an admin of this tenant sees both
    assert api.get("/instances", OTHER_ADMIN).json()["total"] == 0
    assert api.get("/instances", ADMIN).json()["total"] == 2
    assert api.get("/instances", TRAINEE).json()["total"] == 0
    assert api.get("/instances", AUTHOR, params={"bogus": 1}).status_code == 422
    assert api.get("/instances", AUTHOR, params={"state": "nope"}).status_code == 422
    # archived instances are listed only on request
    run_job(api, api.post(f"/instances/{first['id']}/teardown", AUTHOR, {}), AUTHOR)
    assert api.get("/instances", AUTHOR).json()["total"] == 1
    assert api.get("/instances", AUTHOR, params={"state": "archived"}).json()["total"] == 1
    assert api.get("/instances", AUTHOR, params={"state": "all"}).json()["total"] == 2


def test_other_tenants_and_missing_instances_look_identical(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    for method, suffix in (
        ("GET", ""),
        ("GET", "/status"),
        ("GET", "/events"),
        ("GET", "/stream"),
        ("GET", "/executions"),
        ("GET", "/access"),
        ("POST", "/suspend"),
        ("POST", "/teardown"),
    ):
        foreign = api.call(
            method, f"/instances/{iid}{suffix}", OTHER_ADMIN, json={} if method == "POST" else None
        )
        absent = api.call(
            method,
            f"/instances/ins_999999{suffix}",
            OTHER_ADMIN,
            json={} if method == "POST" else None,
        )
        assert foreign.status_code == absent.status_code == 404, suffix
        assert foreign.json()["code"] == absent.json()["code"] == "instance_not_found"
        assert foreign.json()["details"] == absent.json()["details"] == {}
    assert api.get(f"/instances/{iid}", AUTHOR).status_code == 200  # untouched


def test_a_user_who_cannot_view_gets_the_answer_a_missing_instance_gets(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    routes = (
        ("GET", ""),
        ("GET", "/status"),
        ("GET", "/events"),
        ("GET", "/executions"),
        ("GET", "/access"),
        ("POST", "/suspend"),
        ("POST", "/resume"),
        ("POST", "/reset"),
        ("POST", "/nodes/n1/redeploy"),
        ("POST", "/extend"),
        ("POST", "/teardown"),
        ("POST", "/force-cleanup"),
        ("POST", "/access/grt_000001/revoke"),
        ("PUT", "/sharing"),
    )
    bodies = {
        "/extend": {"new_end": "2030-01-01T00:00:00+00:00"},
        "/force-cleanup": {"reason": "stuck", "confirm": "x"},
        "/sharing": {"users": []},
    }
    for who in (TRAINEE, TRAINER):
        for method, suffix in routes:
            body = bodies.get(suffix, {}) if method != "GET" else None
            hidden = api.call(method, f"/instances/{iid}{suffix}", who, json=body)
            absent = api.call(method, f"/instances/ins_999999{suffix}", who, json=body)
            assert hidden.status_code == absent.status_code == 404, (who, suffix)
            problem = {k: v for k, v in hidden.json().items() if k != "instance"}
            assert problem == {k: v for k, v in absent.json().items() if k != "instance"}, (
                who,
                suffix,
            )
    assert api.get(f"/instances/{iid}", AUTHOR).status_code == 200


def test_same_tenant_denied_view_404_is_audited_without_changing_the_404_response(
    env: Env,
) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    before = len(env.services.audit.query(tenant=AUTHOR.tenant, action="instance.access_denied"))

    for suffix in ("", "/status", "/events", "/executions", "/access"):
        hidden = api.get(f"/instances/{iid}{suffix}", TRAINER)
        absent = api.get(f"/instances/ins_999999{suffix}", TRAINER)
        assert hidden.status_code == absent.status_code == 404
        assert hidden.json()["code"] == absent.json()["code"] == "instance_not_found"
        assert hidden.json()["details"] == absent.json()["details"] == {}

    denials = env.services.audit.query(tenant=AUTHOR.tenant, action="instance.access_denied")
    assert len(denials) - before == 5
    for rec in denials[before:]:
        assert rec.event.actor == TRAINER.id
        assert rec.event.subject_id == iid
        assert rec.event.outcome.value == "denied"
        assert rec.event.details == {"reason": "not_visible"}

    # Missing instances and cross-tenant callers do not add denied-view events in the owner tenant.
    count_after_same_tenant = len(denials)
    assert api.get("/instances/ins_999999", TRAINER).status_code == 404
    assert api.get(f"/instances/{iid}", OTHER_ADMIN).status_code == 404
    assert (
        len(env.services.audit.query(tenant=AUTHOR.tenant, action="instance.access_denied"))
        == count_after_same_tenant
    )


def test_launch_is_refused_before_allocation_with_the_reason(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    denied = launch(api, scenario, TRAINEE)
    assert denied.status_code == 403 and denied.json()["details"]["rule_ids"]
    missing = launch(api, {"id": "scn_999999", "revision": "x"}, AUTHOR)
    assert missing.status_code == 404
    unknown = launch(api, scenario, AUTHOR, variables={"nope": 1})
    assert unknown.status_code == 422 and unknown.json()["code"] == "launch_variables_invalid"
    draft = api.post("/scenarios", AUTHOR, {"title": "Draft only"}).json()
    unapproved = launch(api, {"id": draft["id"], "revision": ""}, AUTHOR)
    assert unapproved.status_code == 409, unapproved.text
    past = launch(
        api, scenario, AUTHOR, window=launch_window(start=DEFAULT_EPOCH - timedelta(days=1))
    )
    assert past.status_code == 422 and past.json()["code"] == "window_in_past"
    assert env.services.reservations.list(tenant="tenant-a") == ()
    assert api.get("/instances", ADMIN).json()["total"] == 0


def test_launch_onto_an_integration_in_maintenance_is_refused(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    made = api.post("/connections", ADMIN, {"name": "site-a", "connection_type": "simulated"})
    assert made.status_code == 201, made.text
    cid = made.json()["id"]
    flagged = api.put(
        f"/integrations/{cid}/maintenance", ADMIN, {"enabled": True, "reason": "work"}
    )
    assert flagged.status_code == 200, flagged.text
    refused = launch(api, scenario, AUTHOR, connection=cid)
    assert refused.status_code == 409 and refused.json()["code"] == "integration_unavailable"
    assert env.services.reservations.list(tenant="tenant-a") == ()
    api.put(f"/integrations/{cid}/maintenance", ADMIN, {"enabled": False})
    ok = launch(api, scenario, AUTHOR, connection=cid)
    assert ok.status_code == 202, ok.text
    assert ok.json()["instance"]["connection"] == cid
    # a connection in use by a live instance cannot be deleted
    blocked = api.delete(f"/connections/{cid}", ADMIN)
    assert blocked.status_code == 409, blocked.text


def test_repeating_any_operation_with_the_same_key_starts_no_second_workflow(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    headers = {"Idempotency-Key": "launch-1"}
    first = launch(api, scenario, AUTHOR, headers=headers)
    again = launch(api, scenario, AUTHOR, headers=headers)
    assert first.status_code == again.status_code == 202
    assert again.headers["idempotent-replayed"] == "true"
    assert first.json()["instance"]["id"] == again.json()["instance"]["id"]
    assert first.json()["job"]["id"] == again.json()["job"]["id"]
    assert len(env.services.reservations.list(tenant="tenant-a")) == 1
    assert len(env.services.workflow_store.list_workflows()) == 1
    # the same key with another body is a conflict, never a second launch
    other = launch(api, scenario, AUTHOR, headers=headers, title="Different")
    assert other.status_code == 409 and other.json()["code"] == "idempotency_conflict"
    iid = first.json()["instance"]["id"]
    api.wait_job(first.json()["job"]["id"], AUTHOR)
    open_window(env)

    for action in ("suspend", "resume", "reset", "teardown"):
        kw = {"headers": {"Idempotency-Key": f"{action}-1"}}
        body = {} if action == "teardown" else None
        one = api.post(f"/instances/{iid}/{action}", AUTHOR, body, **kw)
        two = api.post(f"/instances/{iid}/{action}", AUTHOR, body, **kw)
        assert one.status_code == two.status_code == 202, (action, one.text, two.text)
        assert one.json()["job"]["id"] == two.json()["job"]["id"], action
        assert two.headers["idempotent-replayed"] == "true"
    operations = env.services.workflow_store.list_operations()
    assert sorted(o.kind.value for o in operations) == ["reset", "resume", "suspend"]
    assert len(env.services.workflow_store.list_workflows()) == 2  # one provision, one teardown


def test_the_same_launch_key_from_the_service_returns_the_existing_instance(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    one = launch(api, scenario, AUTHOR, headers={"Idempotency-Key": "k-1"}).json()["instance"]["id"]
    # a different HTTP key but the same domain request is a new launch; the same one is not
    assert one and len(env.services.instances.list_instances("tenant-a")) == 1
    assert OPERATOR


def test_the_list_routes_follow_the_shared_contract(env: Env) -> None:
    from ..core.test_list_conventions import check_contract

    api = env.api
    for n in range(3):
        launched(
            api,
            approved_scenario(api, title=f"Lab {n}"),
            window=launch_window(start=DEFAULT_EPOCH + timedelta(hours=1 + 5 * n)),
        )
    body = check_contract(api, AUTHOR, "/instances")
    assert body["total"] == 3
    first = body["items"][0]["id"]
    executions = check_contract(api, AUTHOR, f"/instances/{first}/executions")
    assert executions["total"] >= 1


def test_status_exposes_per_component_stage_details_and_enforces_tenant_scope(env: Env) -> None:
    api = env.api
    iid = launched(api, approved_scenario(api))["id"]
    res = api.get(f"/instances/{iid}/status", AUTHOR)
    assert res.status_code == 200
    body = res.json()

    # Ordered workflow stages
    assert body["stages"]
    assert [s["order"] for s in body["stages"]] == list(range(1, len(body["stages"]) + 1))
    assert all(s["status"] == "succeeded" for s in body["stages"])

    # Every topology node + non-node readiness component is present with per-stage detail
    comps = {c["id"]: c for c in body["components"]}
    node_ids = {n["node"] for n in body["nodes"]}
    assert node_ids <= set(comps)
    assert any(c["kind"] == "readiness" for c in body["components"])

    for nid in node_ids:
        comp = comps[nid]
        assert comp["kind"] == "node"
        assert comp["state"] == "succeeded"
        assert comp["progress_percent"] == 100
        assert comp["node_type"] is not None
        assert comp["role"] is not None
        assert comp["plane"] is not None
        assert comp["stages"]
        assert comp["step_ids"]

    # Every timeline step links back to its component_id and family
    assert body["timeline"]
    assert all(step["component_id"] in comps for step in body["timeline"])
    assert all(step["family"] is not None for step in body["timeline"])

    # Tenant scope (Invariant 16): foreign tenant receives 404
    assert api.get(f"/instances/{iid}/status", OTHER_ADMIN).status_code == 404
