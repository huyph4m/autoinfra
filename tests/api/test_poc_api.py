"""T29: the /poc routes. Acceptance 2 (a charter from creation to closeout, RBAC and tenant
scoping as in T16) and 3 (no route takes a run record, receipt, scorecard or reservation from
the request body)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import pytest

from cyberrange.domain import AuditOutcome

from .conftest import (
    ADMIN,
    AUDITOR,
    OPERATOR,
    OTHER_ADMIN,
    TRAINEE,
    TRAINER,
    Env,
    Who,
    approve_run,
    approved_revision,
)
from .poc_routes_table import POC_ROUTES, PocRoute
from .poc_world import (
    LICENCE,
    NET_APPROVER,
    SEC_APPROVER,
    SECRET_REF,
    VENDOR,
    PocApiWorld,
    approve_charter,
    approved_charter,
    create_charter,
    enter_window,
    inject_vendor_grant,
    inject_vendor_member,
    open_bakeoff,
    open_session,
    prepare_reservation,
    provision_session,
    record_baseline,
    request_run,
    run_to_close,
)

FORBIDDEN_FIELDS = {
    "run",
    "runs",
    "run_record",
    "receipt",
    "receipts",
    "restore_receipts",
    "scorecard",
    "scorecards",
    "reservation",
    "reservation_record",
    "plan",
    "range",
    "range_id",
    "session",
}


# ---------------------------------------------------------------------------- acceptance 2


def test_a_charter_is_driven_from_creation_through_closeout(env: Env) -> None:
    api = env.api
    revision = approved_revision(api)
    held, plan = prepare_reservation(env, revision)
    enter_window(env)

    # create: the server owns id, tenant and the topology pin
    created = create_charter(api, revision["id"])
    assert created.status_code == 201, created.text
    charter = created.json()
    assert charter["tenant"] == "tenant-a" and charter["approved"] is False
    assert charter["charter"]["topology"]["id"] == revision["id"]
    assert created.headers["location"] == f"/api/v1/poc/charters/{charter['id']}"
    assert api.get(f"/poc/charters/{charter['id']}", TRAINER).json()["id"] == charter["id"]
    assert [c["id"] for c in api.get("/poc/charters", TRAINER).json()["items"]] == [charter["id"]]

    # an unapproved charter provisions nothing
    refused = api.post(
        f"/poc/reservations/{held['id']}/provision", TRAINER, {"charter_id": charter["id"]}
    )
    assert refused.status_code == 403 and refused.json()["code"] == "charter_not_submitted"
    assert api.get("/ranges", OPERATOR).json()["count"] == 0

    # submit, approve (distinct approvers), provision under the charter
    approve_charter(api, charter["id"])
    approved = api.get(f"/poc/charters/{charter['id']}", TRAINER).json()
    assert approved["approved"] is True and approved["required_approver_roles"] == []
    w = provision_session(env, revision, held, plan, charter["id"])
    session = api.get(f"/poc/reservations/{w.reservation_id}/session", TRAINER).json()
    assert session["charter_id"] == charter["id"] and session["range_id"] == w.range_id
    assert session["baseline_healthy"] is False

    # gates: no baseline yet, so negative stimulus is not open; the design gate passes
    design = api.get(f"/poc/reservations/{w.reservation_id}/gate?stage=design", TRAINER).json()
    assert design["passed"] is True and design["stage"] == "design"
    negative = api.get(f"/poc/reservations/{w.reservation_id}/gate", TRAINER).json()
    assert negative["passed"] is False and "poc.baseline_healthy" in negative["failed"]
    assert (
        api.get(f"/poc/reservations/{w.reservation_id}/gate?stage=nope", TRAINER).status_code == 422
    )

    # an operator records the baseline; a run goes through the session service and closes
    baseline = record_baseline(w)
    assert baseline.status_code == 200 and baseline.json()["baseline_healthy"] is True
    run = run_to_close(w)
    assert run["state"] == "closed" and run["result"]["validity"] == "valid"
    session = api.get(f"/poc/reservations/{w.reservation_id}/session", TRAINER).json()
    assert [r["run_id"] for r in session["session"]["runs"]] == [run["id"]]
    assert session["session"]["runs"][0]["package_verified"] is True

    # the vendor cannot ask for access to a boundary that is not separate (and a stranger
    # who is not a reservation member is refused by policy)
    stranger = api.post(
        f"/poc/reservations/{w.reservation_id}/vendor-access",
        VENDOR,
        {"targets": ["dut"], "duration_seconds": 60},
    )
    assert stranger.status_code == 403 and stranger.json()["code"] == "policy_denied"
    inject_vendor_member(env, w.reservation_id)
    boundary = api.post(
        f"/poc/reservations/{w.reservation_id}/vendor-access",
        VENDOR,
        {"targets": ["dut"], "duration_seconds": 60},
    )
    assert boundary.status_code == 403
    assert boundary.json()["code"] == "vendor_boundary_not_separate"

    # closeout: out of order is refused; each step is recorded; release tears the range down
    closeout = f"/poc/reservations/{w.reservation_id}/closeout"
    early = api.post(f"{closeout}/release", OPERATOR)
    assert early.status_code == 409 and early.json()["code"] == "closeout_steps_open"
    no_restore = api.post(f"{closeout}/restore", OPERATOR, {})
    assert no_restore.status_code == 409  # vendor access is not revoked yet (closeout order)
    assert api.post(f"{closeout}/revoke-vendor-access", OPERATOR).status_code == 200
    assert api.post(f"{closeout}/evidence-retained", OPERATOR).status_code == 200
    unproven = api.post(f"{closeout}/restore", OPERATOR, {})
    assert unproven.status_code == 409  # no restore receipts yet: nothing is invented
    assert unproven.json()["code"] == "dut_not_restored"
    job = api.job_of(api.post(f"/ranges/{w.range_id}/reset", TRAINER), TRAINER)
    assert job["status"] == "succeeded"
    assert api.post(f"{closeout}/restore", OPERATOR, {}).status_code == 200
    assert api.post(f"{closeout}/secrets-removed", OPERATOR, {"removed": []}).status_code == 409
    assert (
        api.post(f"{closeout}/secrets-removed", OPERATOR, {"removed": [SECRET_REF]}).status_code
        == 200
    )
    assert (
        api.post(f"{closeout}/licences-removed", OPERATOR, {"removed": [LICENCE]}).status_code
        == 200
    )
    view = api.get(closeout, OPERATOR).json()
    assert view["open_steps"] == ["range_released"] and view["complete"] is False
    released = api.job_of(api.post(f"{closeout}/release", OPERATOR), OPERATOR)
    assert released["status"] == "succeeded", released
    assert released["result"]["state"] == "archived"
    assert released["result"]["reservation_released"] is True
    assert released["result"]["closeout_complete"] is True
    done = api.get(closeout, OPERATOR).json()
    assert done["complete"] is True and done["open_steps"] == []

    # evidence is kept and still verifies after teardown (invariant 5)
    evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
    assert evidence["verified"] is True and evidence["validity"] == "valid"
    actions = {e.event.action for e in env.services.audit.query(tenant="tenant-a")}
    assert {
        "poc.charter.create",
        "poc.session.open",
        "poc.run.request",
        "poc.run.result",
    } <= actions


def test_the_session_is_idempotent_to_provision_again(env: Env) -> None:
    w = open_session(env)
    again = env.api.post(
        f"/poc/reservations/{w.reservation_id}/provision", TRAINER, {"charter_id": w.charter_id}
    )
    job = env.api.job_of(again, TRAINER)
    assert job["status"] == "succeeded" and job["result"]["range_id"] == w.range_id
    assert env.api.get("/ranges", OPERATOR).json()["count"] == 1


def test_charter_creation_is_idempotent_and_owns_its_server_side_fields(env: Env) -> None:
    api = env.api
    from .poc_world import charter_content

    headers = {"Idempotency-Key": "charter-1"}
    body = {"charter": charter_content()}
    first = api.post("/poc/charters", TRAINER, body, headers=headers)
    second = api.post("/poc/charters", TRAINER, body, headers=headers)
    assert first.status_code == second.status_code == 201
    assert second.headers["idempotent-replayed"] == "true"
    assert second.json()["id"] == first.json()["id"]
    assert len(api.get("/poc/charters", TRAINER).json()["items"]) == 1
    for owned in ("id", "tenant", "topology"):
        sneaky = api.post("/poc/charters", TRAINER, {"charter": {**body["charter"], owned: "x"}})
        assert sneaky.status_code == 422
        assert sneaky.json()["code"] == "charter_field_server_owned"
    bad = api.post("/poc/charters", TRAINER, {"charter": {"title": "incomplete"}})
    assert bad.status_code == 422
    unapproved = api.post(
        "/poc/charters", TRAINER, {"charter": body["charter"], "topology_revision_id": "rev_999999"}
    )
    assert unapproved.status_code == 404


# --------------------------------------------------------------------- RBAC and tenancy


def _send(w: PocApiWorld, route: PocRoute, who: Who | None) -> Any:
    body = route.body(w) if route.body else None
    return w.api.call(route.method, route.target(w), who, json=body)


@pytest.fixture
def full(env: Env) -> PocApiWorld:
    """Two sessions of one charter, a closed run, a vendor grant and a prepared bake-off."""
    revision = approved_revision(env.api)
    held_a, plan_a = prepare_reservation(env, revision)
    held_b, plan_b = prepare_reservation(env, revision)
    enter_window(env)
    charter_id = approved_charter(env, revision)
    w = provision_session(env, revision, held_a, plan_a, charter_id)
    second = provision_session(env, revision, held_b, plan_b, charter_id)
    run = run_to_close(w)
    w.ids["run"] = run["id"]
    w.ids["grant"] = inject_vendor_grant(env, w)
    bakeoff = open_bakeoff(w, second)
    w.ids["bakeoff"] = bakeoff["id"]
    w.ids["second_reservation"] = second.reservation_id
    w.ids["second_plan"] = second.plan_id
    w.ids["bakeoff_body"] = {
        "charter_id": w.charter_id,
        "test_case_id": "tcs_ipsBaselineHttp",
        "candidates": [
            {
                "id": "x-a",
                "vendor": "v",
                "product": "p",
                "version": "1",
                "reservation_id": w.reservation_id,
            },
            {
                "id": "x-b",
                "vendor": "v",
                "product": "p",
                "version": "2",
                "reservation_id": second.reservation_id,
            },
        ],
    }
    return w


def test_the_table_lists_every_poc_route(full: PocApiWorld) -> None:
    schema = full.api.client.get("/api/openapi.json").json()
    documented = {
        (method.upper(), re.sub(r"\{[a-z_]+\}", "{}", path.removeprefix("/api/v1")))
        for path, item in schema["paths"].items()
        for method in item
        if path.startswith("/api/v1/poc/")
    }
    tabled = {(r.method, re.sub(r"\{[a-z_]+\}", "{}", r.path)) for r in POC_ROUTES}
    assert documented == tabled


def test_every_poc_route_rejects_a_missing_identity(full: PocApiWorld) -> None:
    for route in POC_ROUTES:
        response = _send(full, route, None)
        assert response.status_code == 401, (route.method, route.path, response.text)
        assert response.json()["code"] == "unauthenticated"


def test_a_principal_without_a_role_is_forbidden_on_every_poc_route(full: PocApiWorld) -> None:
    for route in POC_ROUTES:
        if route.filtered_list:
            continue
        response = _send(full, route, TRAINEE)
        assert response.status_code == 403, (route.method, route.path, response.text)
        assert response.json()["code"] in {"policy_denied", "attestation_not_permitted"}, (
            route.method,
            route.path,
            response.text,
        )
    assert full.api.get("/poc/charters", TRAINEE).json()["items"] == []


def test_other_tenants_resources_are_not_found_on_every_poc_route(full: PocApiWorld) -> None:
    for route in POC_ROUTES:
        if not route.resource:
            continue
        response = _send(full, route, OTHER_ADMIN)
        assert response.status_code == 404, (route.method, route.path, response.text)
        body = response.json()
        assert body["code"].endswith("_not_found") and body["details"] == {}, route.path
    assert full.api.get("/poc/charters", OTHER_ADMIN).json()["items"] == []


def test_a_foreign_poc_resource_looks_exactly_like_a_missing_one(full: PocApiWorld) -> None:
    pairs = {
        "/poc/charters/{}": (full.charter_id, "poc_999999"),
        "/poc/reservations/{}/session": (full.reservation_id, "res_999999"),
        "/poc/reservations/{}/closeout": (full.reservation_id, "res_999999"),
        "/poc/bakeoffs/{}": (full.ids["bakeoff"], "poc_999998"),
    }
    for template, (real, absent) in pairs.items():
        foreign = full.api.get(template.format(real), OTHER_ADMIN)
        missing = full.api.get(template.format(absent), OTHER_ADMIN)
        assert foreign.status_code == missing.status_code == 404
        # the code may name the kind (charter vs reservation) but never the difference
        shape = lambda r, x: r.text.replace(x, "ID").replace(r.json()["instance"], "I")  # noqa: E731
        assert shape(foreign, real) == shape(missing, absent), template
    probes = full.services.audit.query(tenant="tenant-b", action="api.cross_tenant_access")
    assert probes and all(p.event.actor == OTHER_ADMIN.id for p in probes)


def test_oversight_roles_read_but_do_not_act(full: PocApiWorld) -> None:
    for who in (AUDITOR, ADMIN, OPERATOR):
        assert full.api.get(f"/poc/charters/{full.charter_id}", who).status_code == 200
    session = f"/poc/reservations/{full.reservation_id}/session"
    assert full.api.get(session, AUDITOR).status_code == 200
    assert (
        full.api.post(
            f"/poc/reservations/{full.reservation_id}/baseline",
            AUDITOR,
            {"readings": []},
        ).status_code
        == 403
    )


# ------------------------------------------------------------------------ attestations


def test_the_charter_evaluator_is_mapped_to_the_evaluator_role(env: Env) -> None:
    from .poc_world import EVALUATOR_WHO

    w = open_session(env)
    path = f"/poc/reservations/{w.reservation_id}/baseline"
    readings = {"readings": []}
    # the evaluator named in the charter holds only a trainee role, yet may attest
    ok = w.api.post(path, EVALUATOR_WHO, readings)
    assert ok.status_code == 200
    assert ok.json()["session"]["baseline"]["recorded_by"] == EVALUATOR_WHO.id
    # another trainee, not named anywhere, may not: refused and audited
    other = Who("trainee-9", EVALUATOR_WHO.roles)
    denied = w.api.post(path, other, readings)
    assert denied.status_code == 403 and denied.json()["code"] == "attestation_not_permitted"
    events = [
        e.event
        for e in w.services.audit.query(tenant="tenant-a", action="poc.baseline.record")
        if e.event.outcome is AuditOutcome.DENIED
    ]
    assert [e.actor for e in events] == ["trainee-9"]
    # a named stop authority attests without any attesting role, a vendor never does
    assert w.api.post(path, TRAINER, readings).status_code == 200
    assert w.api.post(path, VENDOR, readings).status_code == 403


def test_a_vendor_named_as_evaluator_is_never_mapped(env: Env) -> None:
    w = open_session(env, evaluator=VENDOR.id)
    path = f"/poc/reservations/{w.reservation_id}/baseline"
    denied = w.api.post(path, VENDOR, {"readings": []})
    assert denied.status_code == 403 and denied.json()["code"] == "attestation_not_permitted"


def test_enforcement_is_requested_approved_and_enabled_only_through_the_gate(env: Env) -> None:
    w = open_session(env)
    api = w.api
    base = f"/poc/reservations/{w.reservation_id}"
    # nothing is solicited for a range that is not ready
    early = api.post(f"{base}/enforcement/request", OPERATOR)
    assert early.status_code == 403 and early.json()["code"] == "poc_gate_failed"
    assert api.post(f"{base}/enforcement/enable", OPERATOR).status_code == 403
    gate = api.get(f"{base}/gate?stage=enforcement", OPERATOR).json()
    assert gate["passed"] is False
    assert "poc.observe_only_completed" in gate["failed"]
    bypass = api.post(
        f"{base}/observations",
        OPERATOR,
        {
            "bypass_test": {
                "path": "hw-bypass",
                "induced_failure": "power_loss",
                "traffic_forwarded_when_failed": False,
            }
        },
    )
    assert bypass.status_code == 200
    assert bypass.json()["session"]["observations"]["bypass_test"]["observed_at"]
    assert api.post(f"{base}/enforcement/disable", OPERATOR, {"reason": "x"}).status_code == 200
    revoked = api.post(f"{base}/baseline/revoke", OPERATOR, {"reason": "drift"})
    assert revoked.status_code == 200 and revoked.json()["baseline_healthy"] is False


# ------------------------------------------------------------------------ acceptance 3


def test_no_poc_route_accepts_a_run_receipt_scorecard_or_reservation(full: PocApiWorld) -> None:
    schema = full.api.client.get("/api/openapi.json").json()
    components = schema["components"]["schemas"]

    def properties(node: Any, seen: set[str]) -> set[str]:
        names: set[str] = set()
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[-1]
                if name not in seen:
                    seen.add(name)
                    names |= properties(components[name], seen)
            for key, value in node.items():
                if key == "properties":
                    names |= set(value)
                    for sub in value.values():
                        names |= properties(sub, seen)
                elif key != "$ref":
                    names |= properties(value, seen)
        elif isinstance(node, list):
            for item in node:
                names |= properties(item, seen)
        return names

    checked = 0
    for path, item in schema["paths"].items():
        if not path.startswith("/api/v1/poc/"):
            continue
        for method, operation in item.items():
            body = operation.get("requestBody")
            if body is None:
                continue
            checked += 1
            fields = properties(body, set())
            assert not (fields & FORBIDDEN_FIELDS), (method, path, fields & FORBIDDEN_FIELDS)
    assert checked >= 15


def test_a_body_that_carries_such_a_record_is_rejected(full: PocApiWorld) -> None:
    api = full.api
    sneaks = ("run", "runs", "receipts", "scorecard", "scorecards", "reservation", "range_id")
    posts = {
        f"/poc/reservations/{full.reservation_id}/runs": {"stimulus_plan_id": full.plan_id},
        f"/poc/reservations/{full.reservation_id}/provision": {"charter_id": full.charter_id},
        f"/poc/reservations/{full.reservation_id}/closeout/restore": {},
        f"/poc/reservations/{full.reservation_id}/baseline": {"readings": []},
        "/poc/bakeoffs": full.ids["bakeoff_body"],
    }
    for path, body in posts.items():
        for field in sneaks:
            response = api.post(path, TRAINER, {**body, field: {}})
            assert response.status_code == 422, (path, field, response.text)
            assert response.json()["code"] == "request_invalid"
    compare = api.post(f"/poc/bakeoffs/{full.ids['bakeoff']}/compare", TRAINER, {"runs": []})
    assert compare.status_code in (409, 422)  # a body is not part of this route
    forged = api.post(
        f"/poc/bakeoffs/{full.ids['bakeoff']}/compare", TRAINER, {"scorecards": {"x": {}}}
    )
    assert forged.status_code in (409, 422)


def test_restore_receipts_come_from_the_receipt_store_not_the_body(env: Env) -> None:
    w = open_session(env)
    closeout = f"/poc/reservations/{w.reservation_id}/closeout"
    api = w.api
    assert api.post(f"{closeout}/revoke-vendor-access", OPERATOR).status_code == 200
    forged = api.post(
        f"{closeout}/restore", OPERATOR, {"receipts": [{"node": "dut", "receipt_ids": ["rct_1"]}]}
    )
    assert forged.status_code == 422
    # without a reset there are no revert receipts in the store: restore is not proven
    unproven = api.post(f"{closeout}/restore", OPERATOR, {})
    assert unproven.status_code == 409 and unproven.json()["code"] == "dut_not_restored"


def test_a_run_comes_from_the_session_range_and_a_foreign_plan_is_refused(env: Env) -> None:
    w = open_session(env)
    enter_window(env)
    record_baseline(w)
    unknown = request_run(w, plan_id="spl_424242")
    assert unknown.status_code == 404 and unknown.json()["code"] == "stimulus_plan_not_found"
    created = request_run(w)
    assert created.status_code == 201
    assert created.json()["range_id"] == w.range_id  # recorded at provisioning, not supplied
    assert created.json()["requested_by"] == TRAINER.id
    # a plan resolved for another reservation does not run on this session
    revision = approved_revision(w.api)
    other, other_plan = prepare_reservation(env, revision, days=2)
    mismatch = request_run(w, plan_id=other_plan["plan_id"])
    assert mismatch.status_code == 409 and mismatch.json()["code"] == "plan_reservation_mismatch"
    assert other["id"] != w.reservation_id


def test_a_run_outside_the_charter_is_refused_and_creates_nothing(env: Env) -> None:
    w = open_session(env)
    enter_window(env)
    stored = env.services.api_store.get_stimulus_plan(w.plan_id)
    assert stored is not None
    from cyberrange.domain import SafetyClass

    live_fire = stored[0].evolve(id="spl_888888", safety_class=SafetyClass.LIVE_FIRE_POC)
    env.services.api_store.put_stimulus_plan(live_fire, reservation_id=stored[1])
    refused = request_run(w, plan_id="spl_888888")
    assert refused.status_code == 403
    assert refused.json()["code"] == "safety_class_outside_charter"
    assert w.api.get("/runs", OPERATOR).json()["count"] == 0
    assert approve_run  # (imported for the sibling tests)


# --------------------------------------------------------------------------- bake-off


def test_a_bake_off_compares_the_closed_runs_of_the_candidates_own_ranges(
    full: PocApiWorld,
) -> None:
    api = full.api
    bakeoff = api.get(f"/poc/bakeoffs/{full.ids['bakeoff']}", TRAINER).json()
    assert set(bakeoff["runs"]) == {"cand-a", "cand-b"}
    assert [c["id"] for c in bakeoff["candidates"]] == ["cand-a", "cand-b"]

    # nothing is compared around a run that has not closed
    early = api.post(f"/poc/bakeoffs/{bakeoff['id']}/compare", TRAINER)
    assert early.status_code == 409 and early.json()["code"] == "evidence_not_ready"

    for cand in bakeoff["candidates"]:
        run_id = bakeoff["runs"][cand["id"]]
        run = api.get(f"/runs/{run_id}", TRAINER).json()
        approve_run(api, run)
        full.env.clock.set(max(full.env.clock.now(), _starts_at(api, run_id)))
        started = api.job_of(api.post(f"/poc/runs/{run_id}/start", TRAINER), TRAINER)
        assert started["status"] == "succeeded", started["error"]

    report = api.post(f"/poc/bakeoffs/{bakeoff['id']}/compare", TRAINER)
    assert report.status_code == 200, report.text
    body = report.json()["report"]
    assert {c["candidate_id"] for c in body["candidates"]} == {"cand-a", "cand-b"}
    assert all(c["validity"] == "valid" for c in body["candidates"])
    assert body["pinned_hash"].startswith("sha256:")
    assert {c["run_id"] for c in body["candidates"]} == set(bakeoff["runs"].values())


def test_a_bake_off_refuses_candidates_that_share_a_reservation(full: PocApiWorld) -> None:
    body = dict(full.ids["bakeoff_body"])
    body["candidates"] = [
        {**body["candidates"][0]},
        {**body["candidates"][1], "reservation_id": full.reservation_id},
    ]
    refused = full.api.post("/poc/bakeoffs", TRAINER, body)
    assert refused.status_code == 409 and refused.json()["code"] == "bakeoff_candidates_invalid"


def _starts_at(api: Any, run_id: str) -> datetime:
    request = api.services.controller.get(run_id).request
    return request.starts_at


# ------------------------------------------------------------------------- vendor grants


def test_a_vendor_grant_is_approved_activated_used_and_revoked(env: Env) -> None:
    w = open_session(env)
    inject_vendor_member(env, w.reservation_id)
    grant_id = inject_vendor_grant(env, w)
    api = w.api
    base = f"/poc/vendor-grants/{grant_id}"
    not_yet = api.post(f"{base}/activate", VENDOR)
    assert not_yet.status_code == 403 and not_yet.json()["code"] == "vendor_access_not_approved"
    # the requester cannot approve; a security approver can
    assert api.post(f"{base}/approve", VENDOR, {"role": "security_approver"}).status_code == 403
    approved = api.post(f"{base}/approve", SEC_APPROVER, {"role": "security_approver"})
    assert approved.status_code == 200, approved.text
    active = api.post(f"{base}/activate", VENDOR)
    assert active.status_code == 200 and active.json()["status"] == "active"
    assert api.post(f"{base}/check", VENDOR, {"target": "dut"}).status_code == 200
    generator = api.post(f"{base}/check", VENDOR, {"target": "gen"})
    assert generator.status_code == 403 and generator.json()["code"] == "vendor_target_not_granted"
    listed = api.get(f"/poc/reservations/{w.reservation_id}/vendor-access", OPERATOR).json()
    assert [g["id"] for g in listed["items"]] == [grant_id]
    revoked = api.post(f"{base}/revoke", OPERATOR, {"reason": "done"})
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    after = api.post(f"{base}/check", VENDOR, {"target": "dut"})
    assert after.status_code == 403 and after.json()["code"] == "vendor_access_revoked"
    # access is revoked before closeout can proceed, and nothing grants it again
    assert (
        api.post(
            f"/poc/reservations/{w.reservation_id}/closeout/revoke-vendor-access", OPERATOR
        ).status_code
        == 200
    )
    assert NET_APPROVER and create_charter and approved_charter
