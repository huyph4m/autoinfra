"""Topology lineages: revisions, parents, drafts, rejection, diff."""

from __future__ import annotations

import copy

from .conftest import (
    AUDITOR,
    AUTHOR,
    OPERATOR,
    OTHER_TRAINER,
    TRAINEE,
    TRAINER,
    Api,
    approved_revision,
    instantiate,
)


def test_a_lineage_numbers_its_approved_revisions(api: Api) -> None:
    document = instantiate(api)
    first = api.post("/topologies", AUTHOR, {"topology": document}).json()
    api.post(f"/revisions/{first['id']}/approve", AUTHOR, {})
    changed = copy.deepcopy(document)
    changed["name"] = "renamed"
    second = api.post(
        f"/topologies/{first['topology_id']}/revisions",
        AUTHOR,
        {"topology": changed, "parent_revision_id": first["id"], "comment": "rename"},
    )
    assert second.status_code == 201, second.text
    assert second.json()["parent_revision_id"] == first["id"]
    assert second.json()["topology_id"] == first["topology_id"]
    approved = api.post(f"/revisions/{second.json()['id']}/approve", OPERATOR, {})
    assert approved.status_code == 200 and approved.json()["number"] == 2
    listing = api.get(f"/topologies/{first['topology_id']}/revisions", AUDITOR).json()
    assert [r["number"] for r in listing["items"]] == [1, 2]
    assert all(r["topology"] is None for r in listing["items"])  # lists omit the documents
    summary = api.get("/topologies", AUDITOR).json()["items"]
    assert summary == [
        {
            "topology_id": first["topology_id"],
            "name": "renamed",
            "revisions": 2,
            "latest_revision_id": second.json()["id"],
            "latest_status": "approved",
            "latest_approved_number": 2,
            "updated_at": summary[0]["updated_at"],
        }
    ]


def test_diff_shows_what_changed_between_revisions(api: Api) -> None:
    document = instantiate(api)
    first = api.post("/topologies", AUTHOR, {"topology": document}).json()
    changed = copy.deepcopy(document)
    changed["nodes"] = [n for n in changed["nodes"] if n["id"] != "collector"]
    changed["links"] = [
        link
        for link in changed["links"]
        if "collector" not in {e["node"] for e in link["endpoints"]}
    ]
    second = api.post(
        f"/topologies/{first['topology_id']}/revisions", AUTHOR, {"topology": changed}
    ).json()
    diff = api.get(f"/revisions/{second['id']}/diff", AUTHOR, params={"against": first["id"]})
    assert diff.status_code == 200
    body = diff.json()
    assert body["old_revision_id"] == first["id"] and not body["is_empty"]
    assert any(c["kind"] == "removed" and c["entity"] == "node" for c in body["changes"]), body
    same = api.get(f"/revisions/{first['id']}/diff", AUTHOR, params={"against": first["id"]}).json()
    assert same["is_empty"] is True and same["changes"] == []
    assert api.get(f"/revisions/{first['id']}/diff", AUTHOR).status_code == 422  # against needed


def test_a_draft_can_be_replaced_until_it_is_approved(api: Api) -> None:
    document = instantiate(api)
    draft = api.post("/topologies", AUTHOR, {"topology": document}).json()
    renamed = dict(document, name="edited")
    edited = api.put(f"/revisions/{draft['id']}", AUTHOR, {"topology": renamed})
    assert edited.status_code == 200
    assert edited.json()["topology"]["name"] == "edited"
    assert edited.json()["content_hash"] != draft["content_hash"]
    assert api.put(f"/revisions/{draft['id']}", TRAINEE, {"topology": renamed}).status_code == 403
    rejected = api.post(f"/revisions/{draft['id']}/reject", OPERATOR, {"comment": "no"})
    assert rejected.status_code == 200 and rejected.json()["status"] == "rejected"
    assert rejected.json()["decided_by"] == OPERATOR.id and rejected.json()["number"] is None
    assert api.put(f"/revisions/{draft['id']}", AUTHOR, {"topology": renamed}).status_code == 409
    assert api.post(f"/revisions/{draft['id']}/approve", AUTHOR, {}).status_code == 409


def test_only_authors_and_approvers_write_topologies(api: Api) -> None:
    document = instantiate(api)
    assert api.post("/topologies", TRAINEE, {"topology": document}).status_code == 403
    assert api.post("/topologies", AUDITOR, {"topology": document}).status_code == 403
    draft = api.post("/topologies", TRAINER, {"topology": document}).json()
    assert api.post(f"/revisions/{draft['id']}/approve", TRAINER, {}).status_code == 403
    assert api.post(f"/revisions/{draft['id']}/approve", OPERATOR, {}).status_code == 200


def test_a_parent_or_lineage_of_another_tenant_is_not_found_not_a_conflict(api: Api) -> None:
    mine = approved_revision(api)
    theirs_doc = instantiate(api, who=OTHER_TRAINER)
    theirs = api.post("/topologies", OTHER_TRAINER, {"topology": theirs_doc}).json()
    for topology_id, parent in (
        (mine["topology_id"], theirs["id"]),  # a foreign parent on my lineage
        (theirs["topology_id"], mine["id"]),  # my parent on a foreign lineage
    ):
        response = api.post(
            f"/topologies/{topology_id}/revisions",
            AUTHOR,
            {"topology": mine["topology"], "parent_revision_id": parent},
        )
        assert response.status_code == 404, response.text
        assert "tenant_mismatch" not in response.text
    assert len(api.get("/topologies", OTHER_TRAINER).json()["items"]) == 1
    diff = api.get(f"/revisions/{mine['id']}/diff", AUTHOR, params={"against": theirs["id"]})
    assert diff.status_code == 404


def test_a_parent_from_another_lineage_is_a_conflict(api: Api) -> None:
    one = approved_revision(api)
    two = approved_revision(api)
    response = api.post(
        f"/topologies/{one['topology_id']}/revisions",
        AUTHOR,
        {"topology": one["topology"], "parent_revision_id": two["id"]},
    )
    assert response.status_code == 409 and response.json()["code"] == "parent_revision_mismatch"
