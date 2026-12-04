"""Reserving or chartering a scenario's revision needs the USE right on the scenario; the
legacy approve and reject routes leave scenario-owned lineages to the scenario routes."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH

from ..core.harness import Person, SessionApp
from ..poc_world import charter_content


def put(sapp: SessionApp, path: str, who: Person, body: Any) -> Any:
    return sapp.call("PUT", path, who, json=body)


def window() -> dict[str, str]:
    start = DEFAULT_EPOCH + timedelta(days=1)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}


def scenario(sapp: SessionApp, owner: Person, document: dict[str, Any], audience: str) -> dict:
    made = sapp.post("/scenarios", owner, {"title": "Lab", "topology": document})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    draft = made.json()["draft_revision_id"]
    assert sapp.post(f"/scenarios/{sid}/submit", owner, {}).status_code == 200
    approved = sapp.post(f"/scenarios/{sid}/approve", owner, {})
    assert approved.status_code == 200, approved.text
    shared = put(sapp, f"/scenarios/{sid}/sharing", owner, {"audience": audience})
    assert shared.status_code == 200, shared.text
    return {"id": sid, "revision": approved.json()["latest_approved_revision_id"], "draft": draft}


def test_reserving_a_private_scenario_is_the_same_404_as_a_missing_revision(
    sapp: SessionApp, root: Person, alice: Person, carol: Person, document: dict[str, Any]
) -> None:
    ids = scenario(sapp, alice, document, "private")
    body = {"window": window()}
    missing = sapp.post("/reservations", carol, {**body, "revision_id": "rev_999999"})
    assert missing.status_code == 404
    # the approved revision, and (before any status check) an unapproved draft revision
    open_draft = sapp.post("/scenarios", alice, {"title": "Second", "topology": document}).json()
    put(sapp, f"/scenarios/{open_draft['id']}/sharing", alice, {"audience": "private"})
    for revision in (ids["revision"], open_draft["draft_revision_id"]):
        refused = sapp.post("/reservations", carol, {**body, "revision_id": revision})
        assert refused.status_code == 404, refused.text
        assert refused.json()["code"] == missing.json()["code"] == "revision_not_found"
        assert refused.json()["details"] == missing.json()["details"] == {}
    assert sapp.get("/reservations", carol).json()["total"] == 0
    # an administrator (who may see every scenario) can reserve it
    ok = sapp.post("/reservations", root, {**body, "revision_id": ids["revision"]})
    assert ok.status_code == 201, ok.text


def test_reserving_needs_the_use_right(
    sapp: SessionApp, alice: Person, carol: Person, document: dict[str, Any]
) -> None:
    ids = scenario(sapp, alice, document, "tenant")  # tenant audience, view only
    body = {"window": window(), "revision_id": ids["revision"]}
    denied = sapp.post("/reservations", carol, body)
    assert denied.status_code == 403, denied.text
    assert denied.json()["code"] == "scenario_right_required"
    assert sapp.get("/reservations", carol).json()["total"] == 0
    shared = put(
        sapp, f"/scenarios/{ids['id']}/sharing", alice, {"audience": "tenant", "right": "use"}
    )
    assert shared.status_code == 200, shared.text
    ok = sapp.post("/reservations", carol, body)
    assert ok.status_code == 201, ok.text


def test_a_poc_charter_cannot_pin_a_scenario_the_caller_cannot_use(
    sapp: SessionApp, alice: Person, carol: Person, document: dict[str, Any]
) -> None:
    ids = scenario(sapp, alice, document, "private")
    charter = {"charter": charter_content()}
    missing = sapp.post("/poc/charters", carol, {**charter, "topology_revision_id": "rev_999999"})
    pinned = {**charter, "topology_revision_id": ids["revision"]}
    refused = sapp.post("/poc/charters", carol, pinned)
    assert refused.status_code == 404 == missing.status_code, refused.text
    assert refused.json()["code"] == missing.json()["code"]
    assert refused.json()["details"] == missing.json()["details"] == {}
    put(sapp, f"/scenarios/{ids['id']}/sharing", alice, {"audience": "tenant", "right": "view"})
    denied = sapp.post("/poc/charters", carol, pinned)
    assert denied.status_code == 403 and denied.json()["code"] == "scenario_right_required"


def test_legacy_approve_and_reject_leave_scenario_lineages_to_the_scenario_routes(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    made = sapp.post("/scenarios", alice, {"title": "Owned", "topology": document}).json()
    rid = made["draft_revision_id"]
    for action in ("approve", "reject"):
        refused = sapp.post(f"/revisions/{rid}/{action}", alice, {})
        assert refused.status_code == 409, refused.text
        assert refused.json()["code"] == "use_scenario_route"
    assert sapp.get(f"/scenarios/{made['id']}", alice).json()["status"] == "draft"
    assert sapp.get(f"/revisions/{rid}", alice).json()["status"] == "draft"
    # the scenario route still works, and a lineage no scenario owns keeps the legacy route
    assert sapp.post(f"/scenarios/{made['id']}/submit", alice, {}).status_code == 200
    assert sapp.post(f"/scenarios/{made['id']}/reject", alice, {}).status_code == 200
    plain = sapp.post("/topologies", alice, {"topology": document}).json()
    approved = sapp.post(f"/revisions/{plain['id']}/approve", alice, {})
    assert approved.status_code == 200 and approved.json()["status"] == "approved"
