"""T55 review: copying a library entry through ``POST /scenarios`` needs ``knowledge.view`` as well
as the audience's use right (custom roles through the role catalog)."""

from __future__ import annotations

from ..core.harness import Person
from ..rbac.conftest import RbacApp, make_rbac_app, rapp, root  # noqa: F401  (fixtures)

_ = make_rbac_app


def _entry(rapp: RbacApp, root: Person) -> str:  # noqa: F811
    document = rapp.post("/catalog/templates/inline-dut/instantiate", root, {}).json()["topology"]
    made = rapp.post("/scenarios", root, {"title": "Lab", "topology": document})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    assert rapp.post(f"/scenarios/{sid}/submit", root, {}).status_code == 200
    approver = rapp.invite(root, "ada")
    rapp.seed(approver, "template_owner")
    approved = rapp.post(f"/scenarios/{sid}/approve", approver, {})
    assert approved.status_code == 200, approved.text
    published = rapp.post(
        "/knowledge/entries",
        root,
        {
            "scenario_id": sid,
            "title": "Shared lab",
            "category": "detection",
            "sharing": {"audience": "tenant", "right": "use"},
        },
    )
    assert published.status_code == 201, published.text
    return str(published.json()["id"])


def _person(rapp: RbacApp, root: Person, login: str, role: str) -> Person:  # noqa: F811
    person = rapp.invite(root, login)
    rapp.assign(root, person, role)
    return person


def test_edit_without_view_is_a_missing_entry(
    rapp: RbacApp,  # noqa: F811
    root: Person,  # noqa: F811
) -> None:
    eid = _entry(rapp, root)
    rapp.make_role(root, "acme.editor", ["topology.edit", "topology.view"])
    rapp.make_role(root, "acme.editor_reader", ["topology.edit", "topology.view", "knowledge.view"])
    blind = _person(rapp, root, "eve", "acme.editor")
    sighted = _person(rapp, root, "sam", "acme.editor_reader")

    refused = rapp.post("/scenarios", blind, {"library_entry_id": eid})
    missing = rapp.post("/scenarios", blind, {"library_entry_id": "lib_999999"})
    assert refused.status_code == missing.status_code == 404
    a, b = refused.json(), missing.json()
    for key in ("status", "code", "title", "detail", "details"):
        assert a[key] == b[key], key
    assert a["details"] == {}
    assert rapp.get("/scenarios", blind, params={"owner": blind.id}).json()["total"] == 0

    # with knowledge.view the same call copies the entry, origin recorded
    made = rapp.post("/scenarios", sighted, {"library_entry_id": eid})
    assert made.status_code == 201, made.text
    assert made.json()["origin"]["id"] == eid
