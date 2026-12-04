"""The legacy /topologies and /revisions routes follow scenario rights (invariant 16), hide
nothing from lineages no scenario owns, show an orphaned lineage to administrators only,
and refuse an over-budget topology on every validating path."""

from __future__ import annotations

import time
from typing import Any

import pytest

from ..core.harness import Person, SessionApp


def put(sapp: SessionApp, path: str, who: Person, body: Any) -> Any:
    return sapp.call("PUT", path, who, json=body)


def make_private(sapp: SessionApp, who: Person, document: dict[str, Any]) -> dict[str, Any]:
    made = sapp.post("/scenarios", who, {"title": "Secret", "topology": document})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    shared = put(sapp, f"/scenarios/{sid}/sharing", who, {"audience": "private"})
    assert shared.status_code == 200, shared.text
    view = shared.json()
    return {"id": sid, "topology_id": view["topology_id"], "revision_id": view["draft_revision_id"]}


def probes(ids: dict[str, Any], doc: dict[str, Any], against: str) -> list[tuple[str, str, Any]]:
    tid, rid = ids["topology_id"], ids["revision_id"]
    return [
        ("GET", f"/topologies/{tid}/revisions", None),
        ("POST", f"/topologies/{tid}/revisions", {"topology": doc}),
        ("GET", f"/revisions/{rid}", None),
        ("PUT", f"/revisions/{rid}", {"topology": doc}),
        ("GET", f"/revisions/{rid}/diagnostics", None),
        ("POST", f"/revisions/{rid}/approve", {}),
        ("POST", f"/revisions/{rid}/reject", {}),
        ("GET", f"/revisions/{rid}/diff?against={against}", None),
        ("GET", f"/revisions/{against}/diff?against={rid}", None),
    ]


def call(sapp: SessionApp, method: str, path: str, who: Person, body: Any) -> Any:
    kw = {"json": body} if body is not None else {}
    return sapp.call(method, path, who, **kw)


def test_a_private_scenario_is_invisible_on_every_legacy_route(
    sapp: SessionApp, alice: Person, bob: Person, document: dict[str, Any]
) -> None:
    ids = make_private(sapp, alice, document)
    open_lineage = sapp.post("/topologies", bob, {"topology": document}).json()  # bob's own
    listed = sapp.get("/topologies", bob).json()["items"]
    assert [i["topology_id"] for i in listed] == [open_lineage["topology_id"]]
    assert ids["topology_id"] not in str(sapp.get("/topologies", bob).json())
    before = sapp.get(f"/revisions/{ids['revision_id']}", alice).json()
    for method, path, body in probes(ids, document, open_lineage["id"]):
        refused = call(sapp, method, path, bob, body)
        assert refused.status_code == 404, (method, path, refused.text)
        kind = "topology" if path.startswith("/topologies") else "revision"
        assert refused.json()["code"] == f"{kind}_not_found"
        assert refused.json()["details"] == {}
    after = sapp.get(f"/revisions/{ids['revision_id']}", alice).json()
    assert after == before  # nothing was overwritten, approved or rejected
    assert after["status"] == "draft"
    # a missing object looks exactly the same
    missing = sapp.get("/revisions/rev_999999", bob)
    assert missing.status_code == 404 and missing.json()["code"] == "revision_not_found"
    # the owner still works
    assert sapp.get(f"/topologies/{ids['topology_id']}/revisions", alice).status_code == 200
    assert ids["topology_id"] in str(sapp.get("/topologies", alice).json())


def test_view_only_sharing_allows_reads_and_refuses_writes(
    sapp: SessionApp, alice: Person, bob: Person, document: dict[str, Any]
) -> None:
    ids = make_private(sapp, alice, document)
    shared = put(
        sapp, f"/scenarios/{ids['id']}/sharing", alice, {"audience": "tenant", "right": "view"}
    )
    assert shared.status_code == 200, shared.text
    rid, tid = ids["revision_id"], ids["topology_id"]
    assert sapp.get(f"/topologies/{tid}/revisions", bob).status_code == 200
    assert sapp.get(f"/revisions/{rid}", bob).status_code == 200
    assert tid in str(sapp.get("/topologies", bob).json())
    for method, path, body in (
        ("PUT", f"/revisions/{rid}", {"topology": document}),
        ("POST", f"/topologies/{tid}/revisions", {"topology": document}),
    ):
        denied = call(sapp, method, path, bob, body)
        assert denied.status_code == 403, (method, path, denied.text)
        assert denied.json()["code"] == "scenario_right_required"


def test_a_lineage_no_scenario_owns_keeps_the_legacy_behaviour(
    sapp: SessionApp, alice: Person, bob: Person, document: dict[str, Any]
) -> None:
    plain = sapp.post("/topologies", alice, {"topology": document}).json()
    assert sapp.get(f"/revisions/{plain['id']}", bob).status_code == 200
    assert plain["topology_id"] in str(sapp.get("/topologies", bob).json())
    assert (
        sapp.call("PUT", f"/revisions/{plain['id']}", bob, json={"topology": document}).status_code
        == 200
    )


def test_an_orphaned_lineage_is_visible_to_administrators_only(
    sapp: SessionApp, root: Person, alice: Person, bob: Person, document: dict[str, Any]
) -> None:
    made = sapp.post("/scenarios", alice, {"title": "Gone", "topology": document}).json()
    sid, tid = made["id"], made["topology_id"]
    assert sapp.post(f"/scenarios/{sid}/submit", alice, {}).status_code == 200
    approved = sapp.post(f"/scenarios/{sid}/approve", alice, {}).json()
    rid = approved["latest_approved_revision_id"]
    assert sapp.get(f"/revisions/{rid}", bob).status_code == 200  # tenant audience, alive
    assert sapp.delete(f"/scenarios/{sid}", alice).status_code == 204
    for who in (bob, alice):
        assert tid not in str(sapp.get("/topologies", who).json())
        for path in (f"/topologies/{tid}/revisions", f"/revisions/{rid}"):
            refused = sapp.get(path, who)
            assert refused.status_code == 404, (who.login, path, refused.text)
    assert tid in str(sapp.get("/topologies", root).json())
    assert sapp.get(f"/topologies/{tid}/revisions", root).status_code == 200
    assert sapp.get(f"/revisions/{rid}", root).status_code == 200


# --------------------------------------------------------------- the validation budget

SLOW = "[a-z]*[a-z]*[a-z]*[0-9]"
PORTS = [{"id": "mgmt", "type": "management"}]


@pytest.fixture
def slow_pin(sapp: SessionApp, root: Person, alice: Person) -> dict[str, Any]:
    """An approved definition whose schema has an expensive pattern (author alice, approver
    a security approver: two identities)."""
    manifest = {
        "id": "acme-slow",
        "version": "1.0.0",
        "display_name": "Slow",
        "category": "security",
        "kind": "sensor",
        "ports": PORTS,
        "parameter_schema": {
            "type": "object",
            "properties": {"tag": {"type": "string", "pattern": SLOW}},
        },
        "engine": {"name": "simulated", "entry_point": "iac/main.sim.yaml"},
    }
    body = {"manifest": manifest, "files": {"iac/main.sim.yaml": "engine: simulated\n"}}
    record = sapp.post("/definitions", alice, body)
    assert record.status_code == 201, record.text
    did = record.json()["id"]
    assert sapp.post(f"/definitions/{did}/submit", alice).status_code == 200
    approver = sapp.invite(root, "approver", "security_approver")
    done = sapp.post(f"/definitions/{did}/approve", approver)
    assert done.status_code == 200, done.text
    return {"id": manifest["id"], "version": manifest["version"], "digest": done.json()["digest"]}


def slow_document(pin: dict[str, Any], count: int) -> dict[str, Any]:
    nodes = [
        {
            "id": f"s{i}",
            "type": "sensor",
            "role": "passive_sensor",
            "ports": PORTS,
            "definition": pin,
            "config": {"tag": "a" * 256},
        }
        for i in range(count)
    ]
    return {"name": "Slow lab", "nodes": nodes}


def test_every_legacy_validating_path_refuses_an_over_budget_topology_fast(
    sapp: SessionApp, alice: Person, slow_pin: dict[str, Any], document: dict[str, Any]
) -> None:
    heavy = slow_document(slow_pin, 12)  # 12 x 256**4 work units: far over the budget
    light = slow_document(slow_pin, 1)
    own = sapp.post("/topologies", alice, {"topology": light})
    assert own.status_code == 201, own.text
    rid, tid = own.json()["id"], own.json()["topology_id"]
    started = time.monotonic()
    attempts = [
        ("POST", "/topologies/validate", {"topology": heavy}),
        ("POST", "/topologies", {"topology": heavy}),
        ("POST", f"/topologies/{tid}/revisions", {"topology": heavy}),
        ("PUT", f"/revisions/{rid}", {"topology": heavy}),
        ("POST", "/scenarios", {"title": "slow", "topology": heavy}),
    ]
    for method, path, body in attempts:
        refused = call(sapp, method, path, alice, body)
        assert refused.status_code == 422, (method, path, refused.text)
        assert refused.json()["code"] == "validation_budget_exceeded", (path, refused.text)
        assert "a" * 200 not in refused.text
    assert time.monotonic() - started < 5.0
    assert sapp.get(f"/revisions/{rid}", alice).json()["topology"]["nodes"][0]["id"] == "s0"
    assert len(sapp.get(f"/topologies/{tid}/revisions", alice).json()["items"]) == 1
