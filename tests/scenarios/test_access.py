"""T47 acceptance 2 (tenant scope, what a caller may see) and invariants 15 and 16 over the
service: another tenant's scenario and one the caller may not view are the same
``scenario_not_found`` on every read and write path, and sharing rights are enforced."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from cyberrange.domain import AuditOutcome, DomainValidationError, PolicyDeniedError
from cyberrange.scenarios import (
    Audience,
    Right,
    ScenarioNotFoundError,
    ScenarioStatus,
    Sharing,
)

from .conftest import (
    ADMIN,
    ALICE,
    BOB,
    CAROL,
    OTHER,
    TENANT,
    ZED,
    ZED_ADMIN,
    Members,
    World,
    document,
    node,
    share,
)

Operation = Callable[[World, Any, Any], Any]

OPERATIONS: dict[str, Operation] = {
    "get": lambda w, c, s: w.service.get(c, s),
    "revisions": lambda w, c, s: w.service.revisions(c, s),
    "validate": lambda w, c, s: w.service.validate(c, s),
    "diff": lambda w, c, s: w.service.diff(c, s),
    "export": lambda w, c, s: w.service.export_package(c, s),
    "approved_revision": lambda w, c, s: w.service.approved_revision(c, s),
    "update": lambda w, c, s: w.service.update_details(c, s, title="x"),
    "save_draft": lambda w, c, s: w.service.save_draft(c, s, document(), expected_version=1),
    "save_layout": lambda w, c, s: w.service.save_layout(c, s, {}),
    "submit": lambda w, c, s: w.service.submit(c, s),
    "withdraw": lambda w, c, s: w.service.withdraw(c, s),
    "approve": lambda w, c, s: w.service.approve(c, s),
    "reject": lambda w, c, s: w.service.reject(c, s),
    "duplicate": lambda w, c, s: w.service.duplicate(c, s),
    "transfer": lambda w, c, s: w.service.transfer_owner(c, s, "bob", members=Members("bob")),
    "share": lambda w, c, s: w.service.set_sharing(c, s, Sharing()),
    "archive": lambda w, c, s: w.service.archive(c, s),
    "restore": lambda w, c, s: w.service.restore(c, s),
    "delete": lambda w, c, s: w.service.delete(c, s),
}


def outcome(call: Callable[[], Any]) -> tuple[str, str, str, Any]:
    with pytest.raises(ScenarioNotFoundError) as exc:
        call()
    e = exc.value
    return (type(e).__name__, e.code, e.message, e.details)


@pytest.mark.parametrize("caller", [ZED, ZED_ADMIN], ids=["member", "administrator"])
@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_another_tenants_scenario_is_the_same_not_found_as_a_missing_one(
    world: World, name: str, caller: Any
) -> None:
    scenario = world.approved()
    operation = OPERATIONS[name]
    foreign = outcome(lambda: operation(world, caller, scenario.id))
    missing = outcome(lambda: operation(world, caller, "scn_999999"))
    assert foreign == missing
    assert foreign[1] == "scenario_not_found" and foreign[3] == {}


def test_a_foreign_scenario_changes_nothing_and_is_not_listed_or_searched(world: World) -> None:
    scenario = world.approved(title="Needle")
    before = world.service.get(ALICE, scenario.id)
    for name in ("update", "save_draft", "archive", "delete", "share", "transfer"):
        outcome(lambda name=name: OPERATIONS[name](world, ZED_ADMIN, scenario.id))
    assert world.service.get(ALICE, scenario.id) == before
    for caller in (ZED, ZED_ADMIN):
        assert world.service.list(caller) == ()
        assert world.service.list(caller, include_archived=True, tag="x", owner="alice") == ()


def test_a_cross_tenant_probe_is_audited_to_the_prober_only(world: World) -> None:
    scenario = world.approved()
    outcome(lambda: world.service.get(ZED, scenario.id))
    probes = [e for e in world.audit.events if e.action == "scenario.access_denied"]
    assert len(probes) == 1
    assert (probes[0].actor, probes[0].tenant) == ("zed", OTHER)
    assert probes[0].outcome is AuditOutcome.DENIED
    assert not [e for e in probes if e.tenant == TENANT]


def test_the_default_audience_is_the_tenant_with_view_only(world: World) -> None:
    scenario = world.create()
    assert scenario.sharing == Sharing(audience=Audience.TENANT, right=Right.VIEW)
    detail = world.service.get(BOB, scenario.id)
    assert detail.right is Right.VIEW and detail.draft is not None
    assert [e.scenario.id for e in world.service.list(BOB)] == [scenario.id]
    assert world.service.export_package(BOB, scenario.id)
    for name in ("update", "save_draft", "save_layout", "submit", "archive", "duplicate"):
        with pytest.raises(PolicyDeniedError) as exc:
            OPERATIONS[name](world, BOB, scenario.id)
        assert exc.value.code == "scenario_right_required"
        assert exc.value.details["required"] in {"edit", "use"}


def test_a_private_scenario_is_invisible_to_everyone_but_its_owner_and_administrators(
    world: World,
) -> None:
    scenario = world.create()
    world.service.set_sharing(ALICE, scenario.id, Sharing(audience=Audience.PRIVATE))
    for caller in (BOB, CAROL):
        assert world.service.list(caller) == ()
        for name in sorted(OPERATIONS):
            outcome(lambda name=name, caller=caller: OPERATIONS[name](world, caller, scenario.id))
    assert [e.scenario.id for e in world.service.list(ALICE)] == [scenario.id]
    detail = world.service.get(ADMIN, scenario.id)
    assert detail.right is Right.EDIT


def test_a_users_audience_reaches_only_the_named_users(world: World) -> None:
    scenario = world.create()
    shared = world.service.set_sharing(
        ALICE,
        scenario.id,
        Sharing(audience=Audience.USERS, right=Right.EDIT, users=("bob",)),
        members=Members("bob"),
    )
    assert shared.sharing.users == ("bob",)
    saved = world.service.save_draft(
        BOB, scenario.id, document(node("r2")), expected_version=shared.version
    )
    assert {n.id for n in world.revisions.get(saved.draft_revision_id).topology.nodes} == {"r2"}
    assert world.service.list(CAROL) == ()
    outcome(lambda: world.service.get(CAROL, scenario.id))


def test_the_use_right_copies_but_does_not_edit(world: World) -> None:
    scenario = share(world, world.approved(), Right.USE)
    assert world.service.duplicate(BOB, scenario.id).owner == "bob"
    assert world.service.approved_revision(BOB, scenario.id)
    with pytest.raises(PolicyDeniedError) as exc:
        world.service.update_details(BOB, scenario.id, title="mine now")
    assert exc.value.code == "scenario_right_required"


def test_an_editor_cannot_delete_transfer_or_widen_the_audience(world: World) -> None:
    scenario = share(world, world.create(), Right.EDIT)
    members = Members("bob", "carol")
    calls = (
        lambda: world.service.delete(BOB, scenario.id),
        lambda: world.service.transfer_owner(BOB, scenario.id, "carol", members=members),
        lambda: world.service.set_sharing(BOB, scenario.id, Sharing()),
    )
    for call in calls:
        with pytest.raises(PolicyDeniedError) as exc:
            call()
        assert exc.value.code == "scenario_right_required"
        assert exc.value.details["required"] == "manage"
    denied = [e for e in world.audit.events if e.action == "scenario.access_denied"]
    assert len(denied) == 3 and {e.actor for e in denied} == {"bob"}


def test_a_scenario_in_a_project_is_visible_only_to_its_members(world: World) -> None:
    from cyberrange.scenarios import Caller

    member = Caller("mia", TENANT, projects=("p1",))
    other = Caller("otto", TENANT, projects=("p2",))
    scenario = world.service.create_blank(member, title="Project lab", project="p1")
    assert scenario.project == "p1"
    assert [e.scenario.id for e in world.service.list(member)] == [scenario.id]
    for caller in (other, BOB):
        assert world.service.list(caller) == ()
        outcome(lambda caller=caller: world.service.get(caller, scenario.id))
    assert world.service.get(ADMIN, scenario.id).right is Right.EDIT
    assert [e.scenario.id for e in world.service.list(member, project="p1")] == [scenario.id]
    assert world.service.list(member, project="p2") == ()


def test_creating_in_a_project_needs_membership(world: World) -> None:
    with pytest.raises(PolicyDeniedError) as exc:
        world.service.create_blank(ALICE, title="x", project="p1")
    assert exc.value.code == "not_project_member"
    assert world.service.list(ALICE) == ()
    assert world.revision_store.list() == ()  # nothing was started


def test_list_filters_owner_status_tag_and_excludes_archived(world: World) -> None:
    a = world.create(ALICE, title="a", tags=("net",))
    b = world.approved(BOB, title="b", tags=("net", "ids"))
    c = world.create(BOB, title="c")
    world.service.archive(BOB, c.id)

    def ids(**kw: Any) -> set[str]:
        return {e.scenario.id for e in world.service.list(CAROL, **kw)}

    assert ids() == {a.id, b.id}
    assert ids(owner="bob") == {b.id}
    assert ids(tag="net") == {a.id, b.id} and ids(tag="ids") == {b.id} and ids(tag="no") == set()
    assert ids(status=ScenarioStatus.APPROVED) == {b.id}
    assert ids(status=ScenarioStatus.DRAFT) == {a.id}
    assert ids(status=ScenarioStatus.ARCHIVED) == {c.id}
    assert ids(include_archived=True) == {a.id, b.id, c.id}
    assert {e.right for e in world.service.list(CAROL)} == {Right.VIEW}
    assert {e.right for e in world.service.list(ALICE, owner="alice")} == {Right.EDIT}


# ----------------------------------------------------------------- ownership transfer


def test_transfer_hands_the_scenario_to_a_member_and_the_old_owner_loses_edit(
    world: World,
) -> None:
    scenario = world.create()
    moved = world.service.transfer_owner(ALICE, scenario.id, "bob", members=Members("bob"))
    assert moved.owner == "bob" and moved.created_by == "alice"
    assert world.service.get(ALICE, scenario.id).right is Right.VIEW  # tenant audience, view
    assert world.service.get(BOB, scenario.id).right is Right.EDIT
    event = [e for e in world.audit.events if e.action == "scenario.transfer"][-1]
    assert (event.actor, event.details["from_owner"], event.details["to_owner"]) == (
        "alice",
        "alice",
        "bob",
    )


def test_transfer_refuses_a_non_member_and_the_same_owner(world: World) -> None:
    scenario = world.create()
    with pytest.raises(DomainValidationError) as exc:
        world.service.transfer_owner(ALICE, scenario.id, "stranger", members=Members("bob"))
    assert exc.value.code == "owner_not_member"
    assert "stranger" not in exc.value.message
    with pytest.raises(Exception) as same:
        world.service.transfer_owner(ALICE, scenario.id, "alice", members=Members("alice"))
    assert getattr(same.value, "code", "") == "owner_unchanged"
    assert world.service.get(ALICE, scenario.id).scenario.owner == "alice"


def test_an_administrator_can_transfer_an_orphaned_scenario(world: World) -> None:
    scenario = world.create()
    world.service.set_sharing(ALICE, scenario.id, Sharing(audience=Audience.PRIVATE))
    moved = world.service.transfer_owner(ADMIN, scenario.id, "carol", members=Members("carol"))
    assert moved.owner == "carol"


def test_a_users_audience_names_only_tenant_members_with_one_identical_error(
    world: World,
) -> None:
    scenario = world.create()
    members = Members("bob")
    errors = []
    for users in (("ghost",), ("bob", "ghost"), ("zed-of-globex",)):
        with pytest.raises(DomainValidationError) as exc:
            world.service.set_sharing(
                ALICE,
                scenario.id,
                Sharing(audience=Audience.USERS, right=Right.VIEW, users=users),
                members=members,
            )
        errors.append((exc.value.code, exc.value.message, exc.value.details))
    assert len(set(map(str, errors))) == 1 and errors[0][0] == "sharing_user_not_member"
    with pytest.raises(DomainValidationError):  # no directory: fail closed
        world.service.set_sharing(
            ALICE, scenario.id, Sharing(audience=Audience.USERS, users=("bob",))
        )
    assert world.service.get(ALICE, scenario.id).scenario.sharing.audience is Audience.TENANT
