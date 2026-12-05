"""T55 acceptance 1 and 3 through the API (publish, pin, use, launch)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH

from ..conftest import instantiate
from .conftest import (
    ADMIN,
    AUDITOR,
    AUTHOR,
    METADATA,
    OTHER_TRAINER,
    PEER,
    TRAINER,
    Api,
    Env,
    approved_scenario,
    expect_ok,
    publish,
    share,
)


def test_publishing_needs_the_publish_permission(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    body = {**METADATA, "scenario_id": scenario["id"]}
    for who in (TRAINER, AUDITOR):  # may read the library (trainer) or nothing (auditor)
        refused = api.post("/knowledge/entries", who, body)
        assert refused.status_code == 403 and refused.json()["code"] == "policy_denied"
    assert api.get("/knowledge/entries", AUTHOR).json()["total"] == 0


def test_publishing_needs_an_approved_revision(env: Env) -> None:
    api = env.api
    document = instantiate(api, "inline-dut", AUTHOR)
    draft = api.post("/scenarios", AUTHOR, {"title": "Draft", "topology": document}).json()
    refused = api.post("/knowledge/entries", AUTHOR, {**METADATA, "scenario_id": draft["id"]})
    assert refused.status_code == 409 and refused.json()["code"] == "scenario_not_approved"
    api.post(f"/scenarios/{draft['id']}/submit", AUTHOR, {})
    again = api.post("/knowledge/entries", AUTHOR, {**METADATA, "scenario_id": draft["id"]})
    assert again.status_code == 409  # in review is not approved
    assert api.get("/knowledge/entries", AUTHOR).json()["total"] == 0


def test_the_entry_pins_the_digest_and_later_source_changes_do_not_reach_it(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    pinned = api.get(f"/scenarios/{scenario['id']}", AUTHOR).json()
    entry = publish(api, scenario)
    assert entry["revision_digest"] == pinned["topology_hash"]
    assert entry["source_scenario_id"] == scenario["id"]
    assert entry["source_revision_id"] == scenario["revision"]
    assert entry["version"] == 1 and entry["status"] == "published"

    # edit the source: a new draft with another node, approved as revision 2
    draft = pinned["topology"]
    draft["name"] = "edited after publishing"
    saved = api.put(
        f"/scenarios/{scenario['id']}/draft",
        AUTHOR,
        {"topology": draft, "expected_version": pinned["version"]},
    )
    assert saved.status_code == 200, saved.text
    api.post(f"/scenarios/{scenario['id']}/submit", AUTHOR, {})
    api.post(f"/scenarios/{scenario['id']}/approve", AUTHOR, {})
    moved = api.get(f"/scenarios/{scenario['id']}", AUTHOR).json()
    assert moved["topology_hash"] != pinned["topology_hash"]

    again = api.get(f"/knowledge/entries/{entry['id']}", AUTHOR).json()
    assert again["revision_digest"] == pinned["topology_hash"]
    assert again["topology"] == entry["topology"]
    assert again["source_revision_id"] == scenario["revision"]


def test_publishing_is_idempotent_by_key(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    body = {**METADATA, "scenario_id": scenario["id"]}
    first = api.post("/knowledge/entries", AUTHOR, body, headers={"Idempotency-Key": "k-1"})
    again = api.post("/knowledge/entries", AUTHOR, body, headers={"Idempotency-Key": "k-1"})
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert again.headers["idempotent-replayed"] == "true"
    assert api.get("/knowledge/entries", AUTHOR).json()["total"] == 1


def test_a_scenario_of_someone_else_cannot_be_published(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api, AUTHOR)
    api.put(f"/scenarios/{scenario['id']}/sharing", AUTHOR, {"audience": "private"})
    hidden = api.post("/knowledge/entries", PEER, {**METADATA, "scenario_id": scenario["id"]})
    assert hidden.status_code == 404 and hidden.json()["code"] == "scenario_not_found"
    api.put(f"/scenarios/{scenario['id']}/sharing", AUTHOR, {"audience": "tenant", "right": "edit"})
    visible = api.post("/knowledge/entries", PEER, {**METADATA, "scenario_id": scenario["id"]})
    assert visible.status_code == 403 and visible.json()["code"] == "scenario_right_required"
    other = api.post(
        "/knowledge/entries", OTHER_TRAINER, {**METADATA, "scenario_id": scenario["id"]}
    )
    assert other.status_code == 404


def test_the_platform_audience_needs_the_manage_permission(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api)
    body = {
        **METADATA,
        "scenario_id": scenario["id"],
        "sharing": {"audience": "platform", "right": "view"},
    }
    refused = api.post("/knowledge/entries", AUTHOR, body)
    assert refused.status_code == 403
    assert refused.json()["code"] == "platform_audience_needs_manage"
    private = publish(api, scenario)
    assert (
        api.put(
            f"/knowledge/entries/{private['id']}/sharing", AUTHOR, {"audience": "platform"}
        ).status_code
        == 403
    )
    assert (
        api.put(
            f"/knowledge/entries/{private['id']}/sharing", ADMIN, {"audience": "platform"}
        ).status_code
        == 200
    )


def test_versions_are_listed_and_a_stale_expected_version_is_a_conflict(env: Env) -> None:
    api = env.api
    entry = publish(api)
    path = f"/knowledge/entries/{entry['id']}"
    second = api.post(
        f"{path}/versions", AUTHOR, {**METADATA, "title": "Renamed", "change_note": "title"}
    )
    assert second.status_code == 201 and second.json()["version"] == 2
    assert second.json()["revision_digest"] == entry["revision_digest"]
    stale = api.post(f"{path}/versions", AUTHOR, {**METADATA, "expected_version": 1})
    assert stale.status_code == 409 and stale.json()["details"]["current_version"] == 2
    listed = expect_ok(api.get(f"{path}/versions", AUTHOR))["items"]
    assert [v["number"] for v in listed] == [1, 2]
    assert [v["title"] for v in listed] == ["Inline IPS demo", "Renamed"]
    assert expect_ok(api.get(f"{path}/versions/1", AUTHOR))["title"] == "Inline IPS demo"
    assert api.get(f"{path}/versions/9", AUTHOR).status_code == 404


# ------------------------------------------------------------------------- use and launch


def window(days: int = 1) -> dict[str, str]:
    start = DEFAULT_EPOCH + timedelta(days=days)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}


def test_use_creates_an_independent_scenario_with_the_origin_recorded(env: Env) -> None:
    api = env.api
    entry = publish(api, right="use")
    used = expect_ok(api.post(f"/knowledge/entries/{entry['id']}/use", PEER, {}), 201)
    assert used["origin"]["kind"] == "library_entry" and used["origin"]["id"] == entry["id"]
    copy = expect_ok(api.get(f"/scenarios/{used['scenario_id']}", PEER))
    assert copy["owner"] == PEER.id and copy["sharing"]["audience"] == "private"
    assert copy["origin"]["topology_hash"] == entry["revision_digest"]
    assert copy["topology_id"] != entry["source_scenario_id"]
    # independent of the source and of the entry
    assert api.get(f"/scenarios/{used['scenario_id']}", AUTHOR).status_code == 404
    saved = api.put(
        f"/scenarios/{used['scenario_id']}/draft",
        PEER,
        {"topology": {**copy["topology"], "name": "mine"}, "expected_version": copy["version"]},
    )
    assert saved.status_code == 200, saved.text
    assert (
        api.get(f"/knowledge/entries/{entry['id']}", AUTHOR).json()["topology"] == entry["topology"]
    )


def test_use_needs_the_use_right_and_the_scenarios_route_agrees(env: Env) -> None:
    api = env.api
    entry = publish(api, right="view")
    refused = api.post(f"/knowledge/entries/{entry['id']}/use", PEER, {})
    assert refused.status_code == 403 and refused.json()["code"] == "library_right_required"
    # the scenario service's own library path gives the same answer as a missing entry
    direct = api.post("/scenarios", PEER, {"library_entry_id": entry["id"]})
    assert direct.status_code == 404
    share(api, entry["id"], audience="tenant", right="use")
    made = api.post("/scenarios", PEER, {"library_entry_id": entry["id"]})
    assert made.status_code == 201
    assert made.json()["origin"] == {
        "kind": "library_entry",
        "id": entry["id"],
        "topology_hash": entry["revision_digest"],
    }


def test_use_by_a_stranger_or_of_a_missing_entry_is_the_same_404(env: Env) -> None:
    api = env.api
    entry = publish(api, audience="private", right="view")
    hidden = api.post(f"/knowledge/entries/{entry['id']}/use", PEER, {})
    missing = api.post("/knowledge/entries/lib_999999/use", PEER, {})
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["code"] == missing.json()["code"] == "library_entry_not_found"
    assert hidden.json()["details"] == missing.json()["details"] == {}


def test_launch_from_an_entry_passes_the_normal_launch_checks(env: Env) -> None:
    api = env.api
    entry = publish(api, right="use")
    path = f"/knowledge/entries/{entry['id']}/launch"
    body: dict[str, Any] = {"window": window()}

    # no use right -> no copy, no instance
    share(api, entry["id"], audience="tenant", right="view")
    refused = api.post(path, PEER, body)
    assert refused.status_code == 403 and refused.json()["code"] == "library_right_required"
    assert api.get("/instances", PEER).json()["total"] == 0
    share(api, entry["id"], audience="tenant", right="use")

    # the normal launch checks still apply: a role that may not reserve is refused
    from ..conftest import AUDITOR as NO_RESERVE

    assert api.post(path, NO_RESERVE, body).status_code == 403

    # a window in the past is refused by the normal launch path, not waved through
    bad = api.post(
        path, PEER, {"window": {"start": "2020-01-01T00:00:00Z", "end": "2020-01-01T01:00:00Z"}}
    )
    assert bad.status_code >= 400
    assert api.get("/instances", PEER).json()["total"] == 0

    def copies() -> int:
        items = api.get("/scenarios", PEER).json()["items"]
        return sum(1 for s in items if s["origin"] and s["origin"]["id"] == entry["id"])

    before = copies()
    launched = api.post(path, PEER, body, headers={"Idempotency-Key": "go-1"})
    assert launched.status_code == 202, launched.text
    instance = launched.json()["instance"]
    assert instance["owner"] == PEER.id
    job = api.wait_job(launched.json()["job"]["id"], PEER)
    assert job["status"] == "succeeded", job
    # the instance runs the *copy*: its origin is the entry
    scenario = api.get(f"/scenarios/{instance['scenario_id']}", PEER).json()
    assert scenario["origin"]["id"] == entry["id"] and scenario["owner"] == PEER.id
    assert scenario["latest_approved_revision_id"] == instance["revision_id"]
    # a repeat with the same key returns the same instance and makes no second copy
    again = api.post(path, PEER, body, headers={"Idempotency-Key": "go-1"})
    assert again.status_code == 202 and again.json()["instance"]["id"] == instance["id"]
    assert copies() == before + 1


def test_a_caller_who_cannot_approve_gets_a_draft_copy_and_a_clear_answer(env: Env) -> None:
    api = env.api
    entry = publish(api, right="use")
    # TRAINER may edit and launch but holds neither submit nor approve: launch refuses drafts
    answer = api.post(f"/knowledge/entries/{entry['id']}/launch", TRAINER, {"window": window()})
    assert answer.status_code == 409 and answer.json()["code"] == "copy_needs_approval"
    draft = api.get(f"/scenarios/{answer.json()['details']['scenario_id']}", TRAINER).json()
    assert draft["status"] == "draft" and draft["origin"]["id"] == entry["id"]
    assert api.get("/instances", TRAINER).json()["total"] == 0


def test_launching_an_existing_copy_checks_that_it_came_from_the_entry(env: Env) -> None:
    api = env.api
    entry = publish(api, right="use")
    other = publish(api, right="use", title="Another")
    copy = expect_ok(api.post(f"/knowledge/entries/{other['id']}/use", PEER, {}), 201)
    wrong = api.post(
        f"/knowledge/entries/{entry['id']}/launch",
        PEER,
        {"window": window(), "scenario_id": copy["scenario_id"]},
    )
    assert wrong.status_code == 409 and wrong.json()["code"] == "scenario_not_from_entry"
    # an approved copy of the right entry launches
    own = expect_ok(api.post(f"/knowledge/entries/{entry['id']}/use", PEER, {}), 201)
    api.post(f"/scenarios/{own['scenario_id']}/submit", PEER, {})
    assert api.post(f"/scenarios/{own['scenario_id']}/approve", PEER, {}).status_code == 200
    fine = api.post(
        f"/knowledge/entries/{entry['id']}/launch",
        PEER,
        {"window": window(2), "scenario_id": own["scenario_id"]},
    )
    assert fine.status_code == 202, fine.text
    assert fine.json()["instance"]["scenario_id"] == own["scenario_id"]


_ = (Api,)
