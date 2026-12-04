"""Connection rights are catalog permissions (T48): custom roles carry them, the role source
resolves them, and the grant guard (invariant 15) applies to them."""

from __future__ import annotations

from ..core.harness import Person
from ..rbac.conftest import RbacApp, make_rbac_app, rapp, root  # noqa: F401  (fixtures)

SIM = {"name": "sim", "connection_type": "simulated"}


def _person(rapp: RbacApp, root: Person, login: str, role: str) -> Person:  # noqa: F811
    person = rapp.invite(root, login)
    rapp.assign(root, person, role)
    return person


def _connection(rapp: RbacApp, root: Person) -> str:  # noqa: F811
    response = rapp.post("/connections", root, SIM)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def test_a_custom_role_holding_use_can_select_and_nothing_more(rapp: RbacApp, root: Person) -> None:  # noqa: F811
    rapp.make_role(root, "acme.launcher", ["connection.use", "catalog.view"])
    launcher = _person(rapp, root, "lou", "acme.launcher")
    cid = _connection(rapp, root)
    selected = rapp.post(f"/connections/{cid}/select", launcher)
    assert selected.status_code == 200 and selected.json()["connection_id"] == cid
    shown = rapp.get(f"/connections/{cid}", launcher).json()
    assert {k for k, v in shown.items() if v not in (None, False)} == {
        "id",
        "name",
        "connection_type",
    }
    assert rapp.get("/connections", launcher).json()["total"] == 1
    assert rapp.post("/connections", launcher, SIM).status_code == 403
    assert rapp.post(f"/connections/{cid}/test", launcher).status_code == 403
    assert rapp.delete(f"/connections/{cid}", launcher).status_code == 403


def test_a_custom_role_holding_manage_can_manage(rapp: RbacApp, root: Person) -> None:  # noqa: F811
    rapp.make_role(root, "acme.netops", ["connection.manage"])
    netops = _person(rapp, root, "nia", "acme.netops")
    created = rapp.post("/connections", netops, SIM)
    assert created.status_code == 201, created.text
    cid = created.json()["id"]
    assert created.json()["can_manage"] is True
    assert rapp.post(f"/connections/{cid}/test", netops).json()["reason"] == "ok"
    assert rapp.patch(f"/connections/{cid}", netops, {"description": "x"}).status_code == 200
    assert rapp.post(f"/connections/{cid}/disable", netops).status_code == 200
    assert rapp.delete(f"/connections/{cid}", netops).status_code == 204


def test_a_user_without_either_permission_is_refused(rapp: RbacApp, root: Person) -> None:  # noqa: F811
    rapp.make_role(root, "acme.reader", ["catalog.view"])
    reader = _person(rapp, root, "ray", "acme.reader")
    cid = _connection(rapp, root)
    refused = rapp.post(f"/connections/{cid}/select", reader)
    assert refused.status_code == 403
    assert refused.json()["details"] == {
        "permission": "connection.use",
        "rule_ids": ["permission.connection.use"],
    }
    assert rapp.get("/connections", reader).json()["total"] == 0


def test_a_role_change_takes_effect_on_the_next_request(rapp: RbacApp, root: Person) -> None:  # noqa: F811
    rapp.make_role(root, "acme.temp", ["connection.manage"])
    temp = _person(rapp, root, "tim", "acme.temp")
    assert rapp.post("/connections", temp, SIM).status_code == 201
    assignments = rapp.get("/rbac/assignments", root).json()["items"]
    mine = next(a for a in assignments if a["role"] == "acme.temp")
    assert rapp.delete(f"/rbac/assignments/{mine['id']}", root).status_code in (200, 204)
    assert rapp.post("/connections", temp, {**SIM, "name": "again"}).status_code in (403,)


def test_nobody_grants_a_connection_permission_they_do_not_hold(
    rapp: RbacApp,  # noqa: F811
    root: Person,  # noqa: F811
) -> None:
    rapp.make_role(
        root, "acme.delegate", ["role.view", "role.manage", "role.assign", "connection.use"]
    )
    delegate = _person(rapp, root, "dee", "acme.delegate")
    # holds use: may pass it on, may not mint a role carrying manage
    ok = rapp.post("/rbac/roles", delegate, {"id": "acme.copy", "permissions": ["connection.use"]})
    assert ok.status_code == 201, ok.text
    refused = rapp.post(
        "/rbac/roles", delegate, {"id": "acme.big", "permissions": ["connection.manage"]}
    )
    assert refused.status_code == 403
    assert refused.json()["details"]["permissions"] == ["connection.manage"]
    # a platform administrator holds both through the catalog and may mint either
    made = rapp.post("/rbac/roles", root, {"id": "acme.ops", "permissions": ["connection.manage"]})
    assert made.status_code == 201, made.text


def test_the_permission_catalog_lists_the_connection_permissions(
    rapp: RbacApp,  # noqa: F811
    root: Person,  # noqa: F811
) -> None:
    listed = {
        p["id"]: p
        for a in rapp.get("/rbac/permissions", root).json()["areas"]
        for p in a["permissions"]
    }
    for permission in ("connection.use", "connection.manage"):
        assert listed[permission]["area"] == "connection"
        assert listed[permission]["restricted"] is False


def test_effective_permissions_explain_the_built_in_grants(rapp: RbacApp, root: Person) -> None:  # noqa: F811
    tadmin = rapp.invite(root, "tad2")
    rapp.seed(tadmin, "tenant_admin")
    trainer = rapp.invite(root, "tra")
    rapp.seed(trainer, "trainer")
    mine = rapp.get("/auth/me/effective-permissions", tadmin).json()
    assert "connection.manage" in str(mine) and "connection.use" in str(mine)
    theirs = rapp.get("/auth/me/effective-permissions", trainer).json()
    assert "connection.use" in str(theirs) and "connection.manage" not in str(theirs)
