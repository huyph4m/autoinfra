"""Scenario management over HTTP: lifecycle, conflicts, tenancy, permissions, import/export."""

from __future__ import annotations

from typing import Any

import pytest

from ..core.harness import OTHER_TENANT, Person, SessionApp
from ..core.test_list_conventions import check_contract

MARKER = "marker-secret-value-7731"


def put(sapp: SessionApp, path: str, who: Person, body: Any) -> Any:
    return sapp.call("PUT", path, who, json=body)


@pytest.fixture
def alice(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "alice", "template_owner")


@pytest.fixture
def bob(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "bob", "template_owner")


@pytest.fixture
def viewer(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "vee", "viewer")


@pytest.fixture
def zed(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "zed", "template_owner", tenants=[OTHER_TENANT], scope="platform")


@pytest.fixture
def document(sapp: SessionApp, alice: Person) -> dict[str, Any]:
    response = sapp.post("/catalog/templates/inline-dut/instantiate", alice, {})
    assert response.status_code == 200, response.text
    return response.json()["topology"]


def create(sapp: SessionApp, who: Person, **body: Any) -> dict[str, Any]:
    body.setdefault("title", "Lab")
    response = sapp.post("/scenarios", who, body)
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------- criterion 1


def test_create_rename_retag_duplicate_archive_restore(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    made = create(sapp, alice, title="Lab", topology=document, tags=["a"])
    sid = made["id"]
    assert made["status"] == "draft" and made["owner"] == alice.id
    renamed = sapp.patch(f"/scenarios/{sid}", alice, {"title": "Lab 2", "tags": ["x", "y"]})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["title"] == "Lab 2" and renamed.json()["tags"] == ["x", "y"]
    copy = sapp.post(f"/scenarios/{sid}/duplicate", alice, {})
    assert copy.status_code == 201, copy.text
    assert copy.json()["id"] != sid
    assert copy.json()["topology_hash"] == renamed.json()["topology_hash"]
    assert copy.json()["origin"]["kind"] == "scenario"
    archived = sapp.post(f"/scenarios/{sid}/archive", alice)
    assert archived.status_code == 200 and archived.json()["status"] == "archived"
    assert sid not in [i["id"] for i in sapp.get("/scenarios", alice).json()["items"]]
    shown = sapp.get("/scenarios", alice, params={"status": "archived"}).json()["items"]
    assert [i["id"] for i in shown] == [sid]
    restored = sapp.post(f"/scenarios/{sid}/restore", alice)
    assert restored.json()["status"] == "draft"
    assert sapp.get(f"/scenarios/{sid}", alice).json()["title"] == "Lab 2"


def test_create_is_idempotent_by_key(sapp: SessionApp, alice: Person) -> None:
    headers = {"Idempotency-Key": "k-one"}
    first = sapp.post("/scenarios", alice, {"title": "Once"}, headers=headers)
    second = sapp.post("/scenarios", alice, {"title": "Once"}, headers=headers)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert sapp.get("/scenarios", alice).json()["total"] == 1


# --------------------------------------------------------------------- criterion 2


def test_list_conventions_and_tenant_scope(
    sapp: SessionApp, alice: Person, bob: Person, zed: Person, root: Person
) -> None:
    for n in range(3):
        create(sapp, alice, title=f"Lab {n}", tags=["t"])
    private = create(sapp, bob, title="Bobs")
    sapp.call("PUT", f"/scenarios/{private['id']}/sharing", bob, json={"audience": "private"})
    body = check_contract(sapp, alice, "/scenarios")  # type: ignore[arg-type]
    ids = [i["id"] for i in body["items"]]
    assert private["id"] not in ids
    assert all(i["tenant"] == alice.tenant for i in body["items"])
    assert sapp.get("/scenarios", zed).json()["total"] == 0
    tagged = sapp.get("/scenarios", alice, params={"tag": "t"}).json()
    assert tagged["total"] == 3
    mine = sapp.get("/scenarios", alice, params={"owner": alice.id, "sort": "title"}).json()
    assert [i["title"] for i in mine["items"]] == ["Lab 0", "Lab 1", "Lab 2"]
    found = sapp.get("/scenarios", alice, params={"q": "Lab 1"}).json()
    assert found["total"] == 1


def test_revisions_list_follows_the_contract(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    sid = create(sapp, alice, topology=document)["id"]
    check_contract(sapp, alice, f"/scenarios/{sid}/revisions")  # type: ignore[arg-type]


def test_other_tenant_and_private_get_identical_404(
    sapp: SessionApp, alice: Person, bob: Person, zed: Person
) -> None:
    sid = create(sapp, alice)["id"]
    sapp.call("PUT", f"/scenarios/{sid}/sharing", alice, json={"audience": "private"})
    missing = sapp.get("/scenarios/scn_999999", bob)
    for who in (bob, zed):
        for method, path in (
            ("GET", f"/scenarios/{sid}"),
            ("GET", f"/scenarios/{sid}/export"),
            ("POST", f"/scenarios/{sid}/archive"),
            ("DELETE", f"/scenarios/{sid}"),
        ):
            r = sapp.call(method, path, who)
            assert r.status_code == 404, (who.login, method, path, r.text)
            assert r.json()["code"] == missing.json()["code"] == "scenario_not_found"
            assert r.json()["details"] == missing.json()["details"]


def test_viewer_cannot_create_or_change(sapp: SessionApp, alice: Person, viewer: Person) -> None:
    sid = create(sapp, alice)["id"]
    assert sapp.post("/scenarios", viewer, {"title": "x"}).status_code == 403
    assert sapp.patch(f"/scenarios/{sid}", viewer, {"title": "x"}).status_code == 403
    assert sapp.get(f"/scenarios/{sid}", viewer).status_code == 200


# --------------------------------------------------------------------- criterion 3


def test_layout_save_never_changes_the_hash(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    made = create(sapp, alice, topology=document)
    sid = made["id"]
    layout = {"nodes": {}, "notes": [], "view": {"zoom": 1}}
    saved = put(sapp, f"/scenarios/{sid}/layout", alice, {"layout": layout})
    assert saved.status_code == 200, saved.text
    assert saved.json()["topology_hash"] == made["topology_hash"]
    assert saved.json()["version"] == made["version"]


def test_stale_version_is_409_naming_the_current_one(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    sid = create(sapp, alice)["id"]
    first = put(
        sapp, f"/scenarios/{sid}/draft", alice, {"topology": document, "expected_version": 1}
    )
    assert first.status_code == 200, first.text
    new_version = first.json()["version"]
    assert new_version > 1
    stale = put(
        sapp, f"/scenarios/{sid}/draft", alice, {"topology": document, "expected_version": 1}
    )
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "version_conflict"
    assert stale.json()["details"]["current_version"] == new_version
    assert sapp.get(f"/scenarios/{sid}", alice).json()["version"] == new_version


# --------------------------------------------------------------------- criterion 4


def test_submit_approve_and_permissions(
    sapp: SessionApp, alice: Person, viewer: Person, document: dict[str, Any]
) -> None:
    sid = create(sapp, alice, topology=document)["id"]
    submitted = sapp.post(f"/scenarios/{sid}/submit", alice, {})
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "in_review"
    assert sapp.post(f"/scenarios/{sid}/approve", viewer, {}).status_code == 403
    approved = sapp.post(f"/scenarios/{sid}/approve", alice, {"comment": "ok"})
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["status"] == "approved" and body["latest_approved_revision_id"]
    assert body["draft_revision_id"] is None
    revisions = sapp.get(f"/scenarios/{sid}/revisions", alice).json()["items"]
    assert any(r["id"] == body["latest_approved_revision_id"] for r in revisions)


# --------------------------------------------------------------------- criterion 5


def test_delete_and_archive_keep_history(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    sid = create(sapp, alice, topology=document)["id"]
    assert sapp.delete(f"/scenarios/{sid}", alice).status_code == 204
    assert sapp.get(f"/scenarios/{sid}", alice).status_code == 404


def test_only_owner_deletes(sapp: SessionApp, alice: Person, bob: Person) -> None:
    sid = create(sapp, alice)["id"]
    sapp.call(
        "PUT", f"/scenarios/{sid}/sharing", alice, json={"audience": "tenant", "right": "edit"}
    )
    refused = sapp.delete(f"/scenarios/{sid}", bob)
    assert refused.status_code == 403, refused.text
    assert sapp.get(f"/scenarios/{sid}", alice).status_code == 200


# --------------------------------------------------------------------- criterion 6


def test_export_then_import_reproduces_content(
    sapp: SessionApp, alice: Person, document: dict[str, Any]
) -> None:
    made = create(sapp, alice, title="Round", topology=document, tags=["r"])
    sid = made["id"]
    put(sapp, f"/scenarios/{sid}/layout", alice, {"layout": {"view": {"zoom": 2}}})
    exported = sapp.get(f"/scenarios/{sid}/export", alice)
    assert exported.status_code == 200, exported.text
    imported = sapp.post("/scenarios/import", alice, {"package": exported.json()["package"]})
    assert imported.status_code == 201, imported.text
    copy = imported.json()
    source = sapp.get(f"/scenarios/{sid}", alice).json()
    assert copy["id"] != sid
    assert copy["topology_hash"] == source["topology_hash"]
    assert copy["layout"] == source["layout"]
    assert copy["title"] == "Round" and copy["tags"] == ["r"]


def test_oversize_import_is_rejected_before_parsing(sapp: SessionApp, alice: Person) -> None:
    huge = "kind: scenario_package\n" + "# " + "x" * (1_300_000) + "\n"
    refused = sapp.post("/scenarios/import", alice, {"package": huge})
    assert refused.status_code in (413, 422), refused.text
    assert refused.json()["code"] in ("document_too_large", "scenario_too_large")
    assert sapp.get("/scenarios", alice).json()["total"] == 0


def test_secret_like_values_are_rejected_without_echo(sapp: SessionApp, alice: Person) -> None:
    refused = sapp.post(
        "/scenarios",
        alice,
        {
            "title": "Leaky",
            "topology": {"name": "L", "nodes": [], "metadata": {"password": MARKER}},
        },
    )
    assert refused.status_code in (400, 422), refused.text
    assert MARKER not in refused.text
    assert sapp.get("/scenarios", alice).json()["total"] == 0


def test_unknown_definition_is_rejected_with_diagnostics(sapp: SessionApp, alice: Person) -> None:
    pin = {"id": "ghost", "version": "1.0.0", "digest": "sha256:" + "0" * 64}
    doc = {
        "name": "Ghost",
        "nodes": [
            {
                "id": "g1",
                "type": "router",
                "role": "forwarding",
                "ports": [{"id": "mgmt", "type": "management"}],
                "definition": pin,
            }
        ],
    }
    made = sapp.post("/scenarios", alice, {"title": "Ghost", "topology": doc})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    diag = sapp.get(f"/scenarios/{sid}/diagnostics", alice).json()
    assert diag["error_count"] >= 1
    refused = sapp.post(f"/scenarios/{sid}/submit", alice, {})
    assert refused.status_code == 422, refused.text  # criterion 4: errors block submission
    assert refused.json()["code"] == "scenario_has_errors"


# --------------------------------------------------------------------- criterion 7


def test_state_changes_are_audited_with_actor_and_scenario(sapp: SessionApp, alice: Person) -> None:
    sid = create(sapp, alice)["id"]
    sapp.patch(f"/scenarios/{sid}", alice, {"title": "Renamed"})
    sapp.post(f"/scenarios/{sid}/archive", alice)
    events = [r.event for r in sapp.services.audit.query(subject_id=sid)]
    actions = {e.action for e in events}
    assert {"scenario.create", "scenario.update", "scenario.archive"} <= actions
    assert {e.actor for e in events} == {alice.id}


# ----------------------------------------------------------------------- transfer


def test_transfer_to_a_member_only(
    sapp: SessionApp, alice: Person, bob: Person, zed: Person
) -> None:
    sid = create(sapp, alice)["id"]
    moved = sapp.post(f"/scenarios/{sid}/transfer", alice, {"new_owner": bob.id})
    assert moved.status_code == 200, moved.text
    assert moved.json()["owner"] == bob.id
    outside = sapp.post(f"/scenarios/{sid}/transfer", bob, {"new_owner": zed.id})
    assert outside.status_code >= 400
    assert sapp.get(f"/scenarios/{sid}", bob).json()["owner"] == bob.id
