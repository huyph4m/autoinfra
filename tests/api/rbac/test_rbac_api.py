"""T48 over the API: catalog, roles, assignments, scope, guards, effective permissions, audit."""

from __future__ import annotations

import json
from typing import Any

import pytest

from cyberrange.domain import AuditOutcome
from cyberrange.policy import PERMISSION_CATALOG
from cyberrange.rbac import AssignmentScope

from .conftest import OTHER_TENANT, TENANT, Person, RbacApp

VIEW = ["role.view"]


@pytest.fixture
def tadmin(rapp: RbacApp, root: Person) -> Person:
    """A tenant administrator of acme (seeded: a platform administrator cannot mint one)."""
    person = rapp.invite(root, "tadmin")
    rapp.seed(person, "tenant_admin")
    return person


@pytest.fixture
def gadmin(rapp: RbacApp, root: Person) -> Person:
    """A tenant administrator of globex only."""
    person = rapp.invite(root, "gadmin", OTHER_TENANT)
    rapp.seed(person, "tenant_admin", tenant=OTHER_TENANT)
    return person


@pytest.fixture
def delegate(rapp: RbacApp, root: Person) -> Person:
    """A user whose only role is a custom one that manages and assigns roles."""
    rapp.make_role(
        root, "acme.delegate", ["role.view", "role.manage", "role.assign", "catalog.view"]
    )
    person = rapp.invite(root, "dee")
    rapp.assign(root, person, "acme.delegate")
    return person


# ----------------------------------------------------------------- criterion 1: catalog


def test_the_catalog_is_read_only_grouped_by_area_and_complete(rapp: RbacApp, root: Person) -> None:
    body = rapp.get("/rbac/permissions", root).json()
    assert body["count"] == len(PERMISSION_CATALOG)
    areas = [a["area"] for a in body["areas"]]
    assert areas == sorted(areas) and "administration" in areas and "definition" in areas
    listed = {p["id"]: p for a in body["areas"] for p in a["permissions"]}
    assert set(listed) == set(PERMISSION_CATALOG)
    assert listed["run.approve"]["restricted"] is True
    assert listed["role.assign"]["restricted"] is False
    assert all(p["description"] for p in listed.values())
    for method in ("post", "put", "patch", "delete"):
        assert rapp.call(method.upper(), "/rbac/permissions", root).status_code == 405


def test_reading_roles_needs_the_role_view_permission(rapp: RbacApp, root: Person) -> None:
    viewer = rapp.invite(root, "vera")
    rapp.seed(viewer, "viewer")
    for path in ("/rbac/permissions", "/rbac/roles", "/rbac/assignments"):
        refused = rapp.get(path, viewer)
        assert refused.status_code == 403 and refused.json()["code"] == "policy_denied"
        assert refused.json()["details"] == {
            "permission": "role.view",
            "rule_ids": ["permission.role.view"],
        }
    assert rapp.get("/auth/me/effective-permissions", viewer).status_code == 200  # own view
    denied = [e for e in rapp.audit_events() if e.outcome is AuditOutcome.DENIED]
    assert len(denied) == 3 and all(e.actor == viewer.id for e in denied)


# ------------------------------------------------------------------- criterion 2: roles


def test_builtin_roles_are_listed_and_read_only(rapp: RbacApp, root: Person) -> None:
    items = rapp.get("/rbac/roles", root, params={"limit": 100}).json()["items"]
    kinds = {i["id"]: i["kind"] for i in items}
    assert kinds["platform_admin"] == kinds["viewer"] == "builtin_platform"
    assert kinds["tenant_admin"] == kinds["trainee"] == "builtin_range"
    shown = rapp.get("/rbac/roles/trainee", root).json()
    assert shown["editable"] is False and "range.connect" in shown["conditional_permissions"]
    assert "range.view" in shown["permissions"] and shown["version"] is None
    for call in (
        rapp.put("/rbac/roles/viewer", root, {"description": "x"}),
        rapp.delete("/rbac/roles/tenant_admin", root),
        rapp.post("/rbac/roles", root, {"id": "security_approver", "permissions": VIEW}),
    ):
        assert call.status_code == 409 and call.json()["code"] == "builtin_role_immutable"
    assert rapp.get("/rbac/roles", root, params={"kind": "custom"}).json()["total"] == 0


def test_custom_roles_are_created_versioned_changed_and_deleted_when_unassigned(
    rapp: RbacApp, root: Person
) -> None:
    created = rapp.post(
        "/rbac/roles",
        root,
        {"id": "acme.viewer", "description": "v", "permissions": ["topology.view", "catalog.view"]},
    )
    assert created.status_code == 201
    assert created.headers["location"].endswith("/rbac/roles/acme.viewer")
    role = created.json()
    assert (role["version"], role["permissions"], role["tenant"]) == (
        1,
        ["catalog.view", "topology.view"],
        TENANT,
    )
    changed = rapp.put(
        "/rbac/roles/acme.viewer", root, {"permissions": ["catalog.view"], "expected_version": 1}
    ).json()
    assert changed["version"] == 2 and changed["content_hash"] != role["content_hash"]
    stale = rapp.put("/rbac/roles/acme.viewer", root, {"description": "x", "expected_version": 1})
    assert stale.status_code == 409 and stale.json()["code"] == "version_conflict"
    versions = rapp.get("/rbac/roles/acme.viewer/versions", root).json()
    assert [v["version"] for v in versions["items"]] == [2, 1]
    assert (
        rapp.post("/rbac/roles", root, {"id": "acme.viewer", "permissions": VIEW}).json()["code"]
        == "role_exists"
    )

    person = rapp.invite(root, "ann")
    assignment = rapp.assign(root, person, "acme.viewer")
    blocked = rapp.delete("/rbac/roles/acme.viewer", root)
    assert blocked.status_code == 409 and blocked.json()["code"] == "role_in_use"
    assert rapp.delete(f"/rbac/assignments/{assignment['id']}", root).status_code == 204
    assert rapp.delete("/rbac/roles/acme.viewer", root).status_code == 204
    assert rapp.get("/rbac/roles/acme.viewer", root).status_code == 404


@pytest.mark.parametrize(
    ("permissions", "code"),
    [
        (["nope.nothing"], "unknown_permission"),
        (["run.approve"], "restricted_permission"),
        (["definition.approve", "catalog.view"], "restricted_permission"),
    ],
)
def test_a_role_with_unknown_or_approver_grade_permissions_is_422(
    rapp: RbacApp, root: Person, permissions: list[str], code: str
) -> None:
    refused = rapp.post("/rbac/roles", root, {"id": "acme.bad", "permissions": permissions})
    assert refused.status_code == 422 and refused.json()["code"] == code
    assert rapp.post("/rbac/roles", root, {"id": "acme.bad", "permissions": []}).status_code == 422
    assert rapp.post("/rbac/roles", root, {"id": "Bad Id!", "permissions": VIEW}).status_code == 422


# ------------------------------------------------------------------- criterion 3: scope


def test_a_role_assigned_in_one_tenant_grants_nothing_in_another(
    rapp: RbacApp, root: Person
) -> None:
    rapp.make_role(root, "acme.viewer", VIEW)
    both = rapp.invite(root, "bob", TENANT, OTHER_TENANT)
    rapp.assign(root, both, "acme.viewer")
    assert rapp.get("/rbac/roles", both, tenant=TENANT).status_code == 200
    elsewhere = rapp.get("/rbac/roles", both, tenant=OTHER_TENANT)
    assert elsewhere.status_code == 403 and elsewhere.json()["code"] == "no_role_assigned"
    me = rapp.get("/auth/me", both).json()
    assert me["roles_by_tenant"] == {TENANT: ["acme.viewer"], OTHER_TENANT: []}


def test_cross_tenant_administration_needs_platform_scope(
    rapp: RbacApp, root: Person, tadmin: Person
) -> None:
    victim = rapp.invite(root, "vic", TENANT, OTHER_TENANT)
    body = {"user_id": victim.id, "role": "trainee", "scope": "tenant", "tenant": OTHER_TENANT}
    refused = rapp.post("/rbac/assignments", tadmin, body)
    assert refused.status_code == 403 and refused.json()["code"] == "platform_scope_required"
    platform = {"user_id": victim.id, "role": "trainee", "scope": "platform"}
    assert rapp.post("/rbac/assignments", tadmin, platform).json()["code"] == (
        "platform_scope_required"
    )
    for path in ("/rbac/assignments", "/rbac/roles"):
        asked = rapp.get(path, tadmin, params={"scope": "platform"})
        assert asked.status_code == 403 and asked.json()["code"] == "platform_scope_required"
    stray = rapp.get("/rbac/roles", tadmin, params={"tenant": OTHER_TENANT})
    assert stray.status_code == 422 and stray.json()["code"] == "tenant_requires_platform_scope"
    allowed = rapp.post("/rbac/assignments", root, {**body, "role": "viewer"})
    assert allowed.status_code == 201 and allowed.json()["tenant"] == OTHER_TENANT
    shared = rapp.post(
        "/rbac/roles",
        root,
        {"id": "ops.viewer", "permissions": VIEW},
        params={"scope": "platform"},
    )
    assert shared.status_code == 201 and shared.json()["tenant"] is None
    # and a platform-wide role may not take the name of an existing tenant role
    rapp.make_role(root, "acme.local", VIEW)
    clash = rapp.post(
        "/rbac/roles", root, {"id": "acme.local", "permissions": VIEW}, params={"scope": "platform"}
    )
    assert clash.status_code == 409 and clash.json()["code"] == "role_exists"


def test_platform_scope_reads_see_every_tenant(rapp: RbacApp, root: Person, gadmin: Person) -> None:
    rapp.make_role(root, "acme.viewer", VIEW)
    rapp.make_role(root, "globex.viewer", VIEW, scope="platform", tenant=OTHER_TENANT)
    own = {
        i["id"] for i in rapp.get("/rbac/roles", root, params={"kind": "custom"}).json()["items"]
    }
    assert own == {"acme.viewer"}
    everything = rapp.get("/rbac/roles", root, params={"kind": "custom", "scope": "platform"})
    assert {i["id"] for i in everything.json()["items"]} == {"acme.viewer", "globex.viewer"}
    assert {
        i["id"] for i in rapp.get("/rbac/roles", gadmin, params={"kind": "custom"}).json()["items"]
    } == {"globex.viewer"}


# --------------------------------------------------------- criterion 4: no escalation


def test_nobody_grants_a_permission_they_do_not_hold(
    rapp: RbacApp, root: Person, delegate: Person
) -> None:
    refused = rapp.post("/rbac/roles", delegate, {"id": "acme.big", "permissions": ["audit.view"]})
    assert refused.status_code == 403 and refused.json()["code"] == "grant_exceeds_caller"
    assert refused.json()["details"] == {"permissions": ["audit.view"]}
    target = rapp.invite(root, "tim")
    through_assignment = rapp.post(
        "/rbac/assignments", delegate, {"user_id": target.id, "role": "scenario_author"}
    )
    assert through_assignment.status_code == 403
    assert through_assignment.json()["code"] == "grant_exceeds_caller"
    # what the delegate holds it can give away, and nothing it cannot
    rapp.make_role(delegate, "acme.small", ["catalog.view"])
    rapp.assign(delegate, target, "acme.small")
    grown = rapp.put(
        "/rbac/roles/acme.small", delegate, {"permissions": ["catalog.view", "audit.view"]}
    )
    assert grown.status_code == 403 and grown.json()["code"] == "grant_exceeds_caller"
    self_grant = rapp.post(
        "/rbac/assignments", delegate, {"user_id": delegate.id, "role": "tenant_admin"}
    )
    assert self_grant.status_code == 403
    denied = [e for e in rapp.audit_events() if e.outcome is AuditOutcome.DENIED]
    assert len(denied) == 4 and {e.actor for e in denied} == {delegate.id}


def test_platform_administration_is_only_the_user_flag_and_the_last_one_stays(
    rapp: RbacApp, root: Person
) -> None:
    refused = rapp.post("/rbac/assignments", root, {"user_id": root.id, "role": "platform_admin"})
    assert refused.status_code == 409 and refused.json()["code"] == "platform_admin_by_flag"
    demote = rapp.patch(
        f"/users/{root.id}", root, {"platform_admin": False}, params={"scope": "platform"}
    )
    assert demote.status_code == 409 and demote.json()["code"] == "last_platform_admin"
    disable = rapp.post(f"/users/{root.id}/disable", root, params={"scope": "platform"})
    assert disable.status_code == 409 and disable.json()["code"] == "last_platform_admin"
    # with a second administrator the first may go, and then the second is the last
    second = rapp.invite(root, "second", TENANT)
    promoted = rapp.patch(
        f"/users/{second.id}", root, {"platform_admin": True}, params={"scope": "platform"}
    )
    assert promoted.status_code == 200
    assert (
        rapp.patch(
            f"/users/{root.id}", second, {"platform_admin": False}, params={"scope": "platform"}
        ).status_code
        == 200
    )
    last = rapp.patch(
        f"/users/{second.id}", second, {"platform_admin": False}, params={"scope": "platform"}
    )
    assert last.status_code == 409 and last.json()["code"] == "last_platform_admin"


def test_user_administration_is_a_catalog_permission_not_a_role_name(
    rapp: RbacApp, root: Person
) -> None:
    rapp.make_role(root, "acme.helpdesk", ["user.manage"])
    desk = rapp.invite(root, "desk")
    rapp.assign(root, desk, "acme.helpdesk")
    plain = rapp.invite(root, "plain")
    rapp.seed(plain, "viewer")
    body = {"login": "newbie", "display_name": "New"}
    assert rapp.post("/users", desk, body).status_code == 201  # a custom role holding it
    refused = rapp.post("/users", plain, {"login": "other", "display_name": "O"})
    assert refused.status_code == 403 and refused.json()["code"] == "user_admin_required"
    assert rapp.get("/users", plain).status_code == 403
    # platform scope still needs the platform administrator role as well
    wide = rapp.get("/users", desk, params={"scope": "platform"})
    assert wide.status_code == 403 and wide.json()["code"] == "user_admin_required"
    assert rapp.get("/users", root, params={"scope": "platform"}).status_code == 200


def test_tenant_admin_keeps_user_administration_through_the_catalog(
    rapp: RbacApp, tadmin: Person
) -> None:
    assert rapp.post("/users", tadmin, {"login": "fresh", "display_name": "F"}).status_code == 201


# ------------------------------------------------------------------ criterion 5: explain


def test_the_effective_query_names_assignment_and_role_deterministically(
    rapp: RbacApp, root: Person, tadmin: Person
) -> None:
    rapp.make_role(root, "acme.viewer", ["catalog.view", "topology.view"])
    person = rapp.invite(root, "eff")
    first = rapp.assign(root, person, "acme.viewer")
    second = rapp.assign(root, person, "viewer")
    path = f"/rbac/users/{person.id}/effective-permissions"
    one, two = rapp.get(path, root), rapp.get(path, tadmin)
    assert (
        one.status_code == 200 and one.content == two.content
    )  # identical input, identical output
    report = one.json()
    perms = {p["permission"]: p for p in report["permissions"]}
    assert {
        (g["role"], g["assignment_id"], g["scope"]) for g in perms["catalog.view"]["grants"]
    } == {
        ("acme.viewer", first["id"], "tenant"),
        ("viewer", second["id"], "tenant"),
    }
    assert [g["assignment_id"] for g in perms["testcase.view"]["grants"]] == [second["id"]]
    assert list(perms) == sorted(perms)
    assert rapp.get(path, root).content == one.content
    mine = rapp.get("/auth/me/effective-permissions", person).json()
    assert mine == report
    # a platform administrator's flag is its own named source
    boss = rapp.get(f"/rbac/users/{root.id}/effective-permissions", root).json()
    assert {g["scope"] for p in boss["permissions"] for g in p["grants"]} == {"platform_admin_flag"}


# ---------------------------------------------------------------- criterion 6: approvers


def test_a_custom_role_cannot_hold_an_approver_power_even_through_the_api(
    rapp: RbacApp, root: Person
) -> None:
    everything = sorted(
        p
        for p, spec in PERMISSION_CATALOG.items()
        if not spec.restricted and p not in {"range.connect"}
    )
    role = rapp.make_role(root, "acme.everything", [p for p in everything if p != "range.reset"])
    assert not set(role["permissions"]) & {p for p, s in PERMISSION_CATALOG.items() if s.restricted}
    for restricted in (
        "run.approve",
        "topology.approve",
        "reservation.approve",
        "poc.charter_approve",
    ):
        refused = rapp.put("/rbac/roles/acme.everything", root, {"permissions": [restricted]})
        assert refused.status_code == 422 and refused.json()["code"] == "restricted_permission"
    # naming a role like a built-in approver is the immutable-role conflict
    taken = rapp.post("/rbac/roles", root, {"id": "network_approver", "permissions": VIEW})
    assert taken.status_code == 409 and taken.json()["code"] == "builtin_role_immutable"


# ------------------------------------------------------------------ criterion 7: audit


def test_every_change_is_audited_and_a_revoked_assignment_stops_on_the_next_request(
    rapp: RbacApp, root: Person
) -> None:
    role = rapp.make_role(root, "acme.viewer", ["role.view"])
    person = rapp.invite(root, "gus")
    assignment = rapp.assign(root, person, "acme.viewer")
    assert rapp.get("/rbac/roles", person).status_code == 200
    updated = rapp.put(
        "/rbac/roles/acme.viewer", root, {"permissions": ["role.view", "catalog.view"]}
    )
    assert updated.status_code == 200
    assert rapp.delete(f"/rbac/assignments/{assignment['id']}", root).status_code == 204
    after = rapp.get("/rbac/roles", person)  # the very next request
    assert after.status_code == 403 and after.json()["code"] == "no_role_assigned"
    assert rapp.delete("/rbac/roles/acme.viewer", root).status_code == 204

    events = {e.action: e for e in rapp.audit_events()}
    assert list(events) == [
        "rbac.role_create",
        "rbac.assignment_create",
        "rbac.role_update",
        "rbac.assignment_revoke",
        "rbac.role_delete",
    ]
    assert {e.actor for e in events.values()} == {root.id}
    assert events["rbac.role_create"].details["hash_after"] == role["content_hash"]
    assert events["rbac.role_update"].details["hash_before"] == role["content_hash"]
    assert events["rbac.role_update"].details["hash_after"] == updated.json()["content_hash"]
    assert events["rbac.assignment_create"].subject_id == assignment["id"]
    assert events["rbac.assignment_create"].details["user_id"] == person.id
    assert events["rbac.assignment_revoke"].details["role_hash"] == role["content_hash"]
    assert events["rbac.role_delete"].details["hash_before"] == updated.json()["content_hash"]


def test_assignment_posts_honour_idempotency_keys_and_repeats(rapp: RbacApp, root: Person) -> None:
    person = rapp.invite(root, "ida")
    body = {"user_id": person.id, "role": "viewer"}
    first = rapp.post("/rbac/assignments", root, body, headers={"Idempotency-Key": "k1"})
    again = rapp.post("/rbac/assignments", root, body, headers={"Idempotency-Key": "k1"})
    assert first.status_code == again.status_code == 201
    assert again.headers["idempotent-replayed"] == "true" and again.json() == first.json()
    plain = rapp.post("/rbac/assignments", root, body)  # no key: same binding, same assignment
    assert plain.json()["id"] == first.json()["id"]
    listed = rapp.get("/rbac/assignments", root, params={"user_id": person.id}).json()
    assert listed["total"] == 1
    assert len([e for e in rapp.audit_events() if e.action == "rbac.assignment_create"]) == 1


def test_assignments_can_be_filtered_and_revoked_ones_listed(rapp: RbacApp, root: Person) -> None:
    person = rapp.invite(root, "fil")
    one = rapp.assign(root, person, "viewer")
    rapp.assign(root, person, "viewer", scope="project", project="proj-x")
    rapp.delete(f"/rbac/assignments/{one['id']}", root)
    active = rapp.get("/rbac/assignments", root).json()
    assert [(a["role"], a["scope"], a["project"]) for a in active["items"]] == [
        ("viewer", "project", "proj-x")
    ]
    everything = rapp.get("/rbac/assignments", root, params={"status": "all"}).json()
    assert everything["total"] == 2
    revoked = rapp.get("/rbac/assignments", root, params={"status": "revoked"}).json()
    assert [a["id"] for a in revoked["items"]] == [one["id"]]
    assert revoked["items"][0]["revoked_by"] == root.id
    by_kind = rapp.get("/rbac/assignments", root, params={"kind": "project", "status": "all"})
    assert by_kind.json()["total"] == 1
    assert rapp.get(f"/rbac/assignments/{one['id']}", root).json()["active"] is False
    assert rapp.delete(f"/rbac/assignments/{one['id']}", root).status_code == 404


# ----------------------------------------------------------------- invariant 16: tenancy


def _problem(response: Any) -> dict[str, Any]:
    body = response.json()
    body.pop("instance", None)
    return body  # type: ignore[no-any-return]


def test_another_tenants_objects_are_the_same_404_as_missing_ones(
    rapp: RbacApp, root: Person, tadmin: Person, gadmin: Person
) -> None:
    rapp.make_role(root, "acme.secret_role", VIEW)
    member = rapp.invite(root, "mem")
    assignment = rapp.assign(root, member, "viewer")
    # let globex's administrator change roles too, through a platform-wide role
    rapp.make_role(root, "ops.role_editor", ["role.manage"], scope="platform")
    rapp.assign(root, gadmin, "ops.role_editor", tenant=OTHER_TENANT)
    pairs = [
        ("/rbac/roles/acme.secret_role", "/rbac/roles/acme.no_such_role"),
        ("/rbac/roles/acme.secret_role/versions", "/rbac/roles/acme.no_such_role/versions"),
        (f"/rbac/assignments/{assignment['id']}", "/rbac/assignments/rol_nonexistent"),
        (
            f"/rbac/users/{member.id}/effective-permissions",
            "/rbac/users/usr_nonexistent/effective-permissions",
        ),
    ]
    for real, missing in pairs:
        seen, none = rapp.get(real, gadmin), rapp.get(missing, gadmin)
        assert seen.status_code == none.status_code == 404, real
        assert _problem(seen) == _problem(none), real
    for method, real, missing, body in (
        (
            "PUT",
            "/rbac/roles/acme.secret_role",
            "/rbac/roles/acme.no_such_role",
            {"description": "x"},
        ),
        ("DELETE", "/rbac/roles/acme.secret_role", "/rbac/roles/acme.no_such_role", None),
        (
            "DELETE",
            f"/rbac/assignments/{assignment['id']}",
            "/rbac/assignments/rol_nonexistent",
            None,
        ),
    ):
        seen = rapp.call(method, real, gadmin, json=body)
        none = rapp.call(method, missing, gadmin, json=body)
        assert seen.status_code == none.status_code == 404, real
        assert _problem(seen) == _problem(none), real
    assign = {"role": "viewer"}
    seen = rapp.post("/rbac/assignments", gadmin, {**assign, "user_id": member.id})
    none = rapp.post("/rbac/assignments", gadmin, {**assign, "user_id": "usr_nonexistent"})
    assert seen.status_code == none.status_code == 404 and _problem(seen) == _problem(none)
    # nothing leaked into lists, and nothing was changed by the probes
    seen_by_g = rapp.get("/rbac/assignments", gadmin).json()["items"]
    assert seen_by_g and {a["tenant"] for a in seen_by_g} == {OTHER_TENANT}
    custom = rapp.get("/rbac/roles", gadmin, params={"kind": "custom"}).json()
    assert {r["id"] for r in custom["items"]} == {"ops.role_editor"}  # platform-wide, not acme's
    assert rapp.get(f"/rbac/assignments/{assignment['id']}", tadmin).json()["active"] is True
    # a platform administrator is invisible below platform scope
    hidden = rapp.get(f"/rbac/users/{root.id}/effective-permissions", tadmin)
    unknown = rapp.get("/rbac/users/usr_nonexistent/effective-permissions", tadmin)
    assert hidden.status_code == unknown.status_code == 404 and _problem(hidden) == _problem(
        unknown
    )
    # a tenant administrator sees its own tenant's assignments but not platform-scope ones
    platform_role = rapp.make_role(root, "ops.viewer", VIEW, scope="platform")
    rapp.assign(root, member, platform_role["id"], scope="platform")
    mine = rapp.get("/rbac/assignments", tadmin).json()
    assert {a["scope"] for a in mine["items"]} == {"tenant"}
    assert (
        rapp.get(
            "/rbac/assignments", root, params={"scope": "platform", "kind": "platform"}
        ).json()["total"]
        == 1
    )


def test_probing_another_tenants_user_does_not_reveal_its_existence_in_errors(
    rapp: RbacApp, root: Person, tadmin: Person
) -> None:
    outsider = rapp.invite(root, "out", OTHER_TENANT)
    real = rapp.post("/rbac/assignments", tadmin, {"user_id": outsider.id, "role": "viewer"})
    fake = rapp.post("/rbac/assignments", tadmin, {"user_id": "usr_zzz", "role": "viewer"})
    assert real.status_code == fake.status_code == 404
    assert _problem(real) == _problem(fake)
    assert (
        rapp.source.roles_for(
            rapp.services.identity.get_user(actor=root.id, scope=None, user_id=outsider.id),
            OTHER_TENANT,
        )
        == ()
    )


# ----------------------------------------------------------- lists and the app wiring


def test_the_role_and_assignment_lists_follow_the_shared_list_convention(
    rapp: RbacApp, root: Person
) -> None:
    from ..core.test_list_conventions import check_contract

    class Adapter:
        def get(self, path: str, who: Person, params: dict[str, Any] | None = None) -> Any:
            return rapp.get(path, who, params=params)

    rapp.make_role(root, "acme.viewer", VIEW)
    person = rapp.invite(root, "lis")
    rapp.assign(root, person, "acme.viewer")
    for path in ("/rbac/roles", "/rbac/assignments", "/rbac/roles/acme.viewer/versions"):
        body = check_contract(Adapter(), root, path)  # type: ignore[arg-type]
        assert body["total"] >= 1, path
    by_role = rapp.get("/rbac/assignments", root, params={"role": "acme.viewer"}).json()
    assert by_role["total"] == 1


def test_roles_and_assignments_survive_a_restart(make_rbac_app: Any, tmp_path: Any) -> None:
    from .conftest import settings

    config = settings(storage="sqlite", data_dir=tmp_path / "data")
    from cyberrange.domain import RandomIdFactory

    ids = RandomIdFactory()  # IDs must not repeat across the two runs
    first = make_rbac_app(settings=config, ids=ids)
    root = first.people["root"]
    first.make_role(root, "acme.viewer", ["role.view"])
    person = first.invite(root, "sam")
    assignment = first.assign(root, person, "acme.viewer")
    first.client.close()
    first.services.close()

    second = make_rbac_app(settings=config, ids=ids)
    again = second.sign_in("sam", "Another-Strong-Pass-7")
    assert second.get("/rbac/roles", again).status_code == 200  # the stored role still resolves
    stored = second.get(f"/rbac/assignments/{assignment['id']}", second.people["root"]).json()
    assert stored["role"] == "acme.viewer" and stored["active"] is True


def test_the_stored_role_source_is_the_default_and_a_static_one_disables_the_routes(
    make_rbac_app: Any,
) -> None:
    from fastapi.testclient import TestClient

    from cyberrange.api import create_app
    from cyberrange.api.roles import StaticRoleSource

    from ..core.harness import BOOTSTRAP_ENV, ROOT_LOGIN, ROOT_PASSWORD
    from .conftest import settings

    default = make_rbac_app()
    assert type(default.services.role_source).__name__ == "RbacRoleSource"
    app = create_app(settings(), role_source=StaticRoleSource(), environ=BOOTSTRAP_ENV)
    with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as client:
        signed = client.post(
            "/api/v1/auth/sign-in",
            json={"login": ROOT_LOGIN, "password": ROOT_PASSWORD, "delivery": "bearer"},
        ).json()
        headers = {"Authorization": f"Bearer {signed['token']}"}
        unavailable = client.get("/api/v1/rbac/roles", headers=headers)
        assert unavailable.status_code == 503
        assert unavailable.json()["code"] == "rbac_not_configured"


def test_no_response_carries_more_than_the_documented_fields(rapp: RbacApp, root: Person) -> None:
    role = rapp.make_role(root, "acme.viewer", VIEW)
    assert set(role) == {
        "id", "kind", "tenant", "version", "description", "permissions",
        "conditional_permissions", "content_hash", "editable", "created_by", "created_at",
    }  # fmt: skip
    person = rapp.invite(root, "fld")
    assignment = rapp.assign(root, person, "acme.viewer")
    assert set(assignment) == {
        "id", "user_id", "role", "scope", "tenant", "project", "active", "role_hash",
        "created_by", "created_at", "revoked_at", "revoked_by",
    }  # fmt: skip
    assert "token" not in json.dumps(assignment) and AssignmentScope.TENANT.value == "tenant"
