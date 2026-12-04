"""T47 acceptance 1, 3, 4, 5 over the service (in-memory and sqlite stores)."""

from __future__ import annotations

import pytest

from cyberrange.domain import DefinitionStatus, StaticDefinitionLookup
from cyberrange.scenarios import (
    Right,
    ScenarioInUseError,
    ScenarioInvalidError,
    ScenarioNotFoundError,
    ScenarioStateError,
    ScenarioStatus,
    ScenarioVersionConflictError,
)
from cyberrange.scenarios.lookups import InstanceRef
from cyberrange.topology import RevisionStatus

from .conftest import (
    ADMIN,
    ALICE,
    BOB,
    CAROL,
    DEFINITION,
    LAYOUT,
    TENANT,
    LiveLookup,
    World,
    build,
    definition,
    document,
    node,
    share,
    unknown_pin_document,
)

# ------------------------------------------------------------ criterion 1: create, rename, ...


def test_create_blank_starts_a_draft_with_one_revision(world: World) -> None:
    scenario = world.service.create_blank(
        ALICE, title="  Empty lab ", summary="s", tags=("b", "a", "a")
    )
    assert scenario.title == "Empty lab" and scenario.tags == ("a", "b")
    assert scenario.status is ScenarioStatus.DRAFT and scenario.version == 1
    assert (scenario.owner, scenario.tenant) == ("alice", TENANT)
    assert scenario.latest_approved_revision_id is None and scenario.layout_version == 0
    revisions = world.service.revisions(ALICE, scenario.id)
    assert [r.id for r in revisions] == [scenario.draft_revision_id]
    assert revisions[0].is_draft and revisions[0].topology_id == scenario.topology_id
    assert world.service.get(ALICE, scenario.id).draft == revisions[0]


def test_create_from_document_keeps_its_embedded_layout_outside_the_revision(
    world: World,
) -> None:
    doc = document(layout=LAYOUT)
    scenario = world.create(document=doc)
    assert scenario.layout.nodes["r1"].x == 10.0 and scenario.layout_version == 1
    stored = world.revisions.get(scenario.draft_revision_id)
    assert stored.topology.layout.nodes == {}  # layout lives on the scenario
    plain = world.create(document=document())
    assert stored.content_hash == world.revisions.get(plain.draft_revision_id).content_hash


def test_rename_and_retag_change_no_revision_and_no_hash(world: World) -> None:
    scenario = world.create()
    before = world.revisions.get(scenario.draft_revision_id)
    renamed = world.service.update_details(
        ALICE, scenario.id, title="New name", tags=("zeta", "alpha"), summary="why"
    )
    assert (renamed.title, renamed.tags, renamed.summary) == ("New name", ("alpha", "zeta"), "why")
    assert renamed.version == scenario.version + 1
    assert world.revisions.get(scenario.draft_revision_id) == before
    assert len(world.service.revisions(ALICE, scenario.id)) == 1


def test_rename_with_a_stale_version_is_a_conflict(world: World) -> None:
    scenario = world.create()
    world.service.update_details(ALICE, scenario.id, title="One")
    with pytest.raises(ScenarioVersionConflictError) as exc:
        world.service.update_details(ALICE, scenario.id, title="Two", expected_version=1)
    assert exc.value.details["current_version"] == 2


def test_duplicate_has_a_new_identity_and_the_same_topology_hash(world: World) -> None:
    source = world.create(document=document(layout=LAYOUT), tags=("x",), summary="about")
    share(world, source, Right.USE)
    copy = world.service.duplicate(BOB, source.id)
    assert copy.id != source.id and copy.topology_id != source.topology_id
    assert copy.draft_revision_id != source.draft_revision_id
    assert world.revisions.get(copy.draft_revision_id).content_hash == (
        world.revisions.get(source.draft_revision_id).content_hash
    )
    assert copy.owner == "bob" and copy.status is ScenarioStatus.DRAFT
    assert copy.title == "Copy of Lab" and copy.tags == ("x",) and copy.summary == "about"
    assert copy.layout == source.layout
    assert copy.origin is not None and copy.origin.kind == "scenario"
    assert copy.origin.id == source.id
    assert copy.sharing.audience.value == "private"  # a copy starts private to its owner


def test_duplicate_of_an_approved_scenario_copies_the_approved_content(world: World) -> None:
    source = world.approved()
    copy = world.service.duplicate(ALICE, source.id, title="Mine")  # the owner may always use
    approved = world.revisions.get(source.latest_approved_revision_id)
    assert world.revisions.get(copy.draft_revision_id).content_hash == approved.content_hash
    assert copy.status is ScenarioStatus.DRAFT and copy.title == "Mine"


def test_archive_hides_from_default_lists_and_restore_brings_it_back(world: World) -> None:
    keep = world.create(title="keep")
    gone = world.approved(title="gone")
    revisions_before = world.service.revisions(ALICE, gone.id)
    archived = world.service.archive(ALICE, gone.id)
    assert archived.status is ScenarioStatus.ARCHIVED
    assert archived.restore_status is ScenarioStatus.APPROVED
    assert [e.scenario.id for e in world.service.list(ALICE)] == [keep.id]
    assert {e.scenario.id for e in world.service.list(ALICE, include_archived=True)} == {
        keep.id,
        gone.id,
    }
    assert [e.scenario.id for e in world.service.list(ALICE, status=ScenarioStatus.ARCHIVED)] == [
        gone.id
    ]
    # nothing is lost: revisions and the audit trail stay, and it is still readable
    assert world.service.revisions(ALICE, gone.id) == revisions_before
    assert world.service.get(ALICE, gone.id).scenario.archived
    assert "scenario.archive" in world.actions(gone.id)
    restored = world.service.restore(ALICE, gone.id)
    assert restored.status is ScenarioStatus.APPROVED and restored.restore_status is None
    assert {e.scenario.id for e in world.service.list(ALICE)} == {keep.id, gone.id}


def test_an_archived_scenario_refuses_changes_until_restored(world: World) -> None:
    scenario = world.create()
    world.service.archive(ALICE, scenario.id)
    for call in (
        lambda: world.service.update_details(ALICE, scenario.id, title="x"),
        lambda: world.service.save_draft(ALICE, scenario.id, document(), expected_version=2),
        lambda: world.service.submit(ALICE, scenario.id),
        lambda: world.service.archive(ALICE, scenario.id),
    ):
        with pytest.raises(ScenarioStateError) as exc:
            call()
        assert exc.value.code in {"scenario_archived"}
    with pytest.raises(ScenarioStateError) as exc:
        world.service.restore(ALICE, world.create().id)
    assert exc.value.code == "scenario_not_archived"


def test_a_scenario_in_review_restores_to_review(world: World) -> None:
    scenario = world.create()
    world.service.submit(ALICE, scenario.id)
    world.service.archive(ALICE, scenario.id)
    assert world.service.restore(ALICE, scenario.id).status is ScenarioStatus.IN_REVIEW


# -------------------------------------------- criterion 3: layout, versions and conflicts


def test_saving_the_layout_never_changes_the_topology_hash(world: World) -> None:
    scenario = world.create()
    revision = world.revisions.get(scenario.draft_revision_id)
    laid_out = world.service.save_layout(ALICE, scenario.id, LAYOUT)
    assert laid_out.layout.nodes["r1"].y == 20.0 and laid_out.layout_version == 1
    assert laid_out.version == scenario.version  # content version untouched
    assert world.revisions.get(scenario.draft_revision_id) == revision
    moved = world.service.save_layout(
        ALICE, scenario.id, {**LAYOUT, "nodes": {"r1": {"x": 99.0, "y": 1.0}}}
    )
    assert moved.layout_version == 2
    assert world.revisions.get(scenario.draft_revision_id).content_hash == revision.content_hash


def test_layout_can_be_saved_on_an_approved_scenario_without_touching_the_revision(
    world: World,
) -> None:
    scenario = world.approved()
    approved = world.revisions.get(scenario.latest_approved_revision_id)
    world.service.save_layout(ALICE, scenario.id, LAYOUT)
    assert world.revisions.get(scenario.latest_approved_revision_id) == approved
    after = world.service.get(ALICE, scenario.id)
    assert after.scenario.status is ScenarioStatus.APPROVED
    assert after.scenario.layout.notes[0].text == "entry router"


def test_a_layout_naming_an_unknown_node_is_rejected(world: World) -> None:
    scenario = world.create()
    from cyberrange.domain import DomainValidationError

    with pytest.raises(DomainValidationError) as exc:
        world.service.save_layout(ALICE, scenario.id, {"nodes": {"nope": {"x": 1, "y": 1}}})
    assert exc.value.code == "layout_invalid"
    assert world.service.get(ALICE, scenario.id).scenario.layout.nodes == {}


def test_layout_saves_have_their_own_concurrency_check(world: World) -> None:
    scenario = world.create()
    world.service.save_layout(ALICE, scenario.id, LAYOUT)
    with pytest.raises(ScenarioVersionConflictError) as exc:
        world.service.save_layout(ALICE, scenario.id, LAYOUT, expected_layout_version=0)
    assert exc.value.details["current_layout_version"] == 1


def test_a_stale_draft_save_is_rejected_naming_the_current_version(world: World) -> None:
    scenario = world.create()
    saved = world.service.save_draft(
        ALICE, scenario.id, document(node("r1"), node("r2")), expected_version=1
    )
    assert saved.version == 2
    with pytest.raises(ScenarioVersionConflictError) as exc:
        world.service.save_draft(ALICE, scenario.id, document(node("r9")), expected_version=1)
    assert exc.value.code == "version_conflict"
    assert exc.value.details["current_version"] == 2
    assert "2" in exc.value.message
    # the rejected save changed nothing
    kept = world.revisions.get(saved.draft_revision_id)
    assert {n.id for n in kept.topology.nodes} == {"r1", "r2"}
    assert world.service.get(ALICE, scenario.id).scenario.version == 2


def test_two_writers_with_the_same_version_cannot_both_win(world: World) -> None:
    scenario = world.create()
    share(world, scenario, Right.EDIT)
    world.service.save_draft(BOB, scenario.id, document(), expected_version=2)
    with pytest.raises(ScenarioVersionConflictError):
        world.service.save_draft(ALICE, scenario.id, document(), expected_version=2)


def test_saving_a_draft_drops_layout_entries_of_removed_nodes(world: World) -> None:
    scenario = world.create(document=document(node("r1"), node("r2")))
    world.service.save_layout(
        ALICE, scenario.id, {"nodes": {"r1": {"x": 1.0, "y": 1.0}, "r2": {"x": 2.0, "y": 2.0}}}
    )
    saved = world.service.save_draft(ALICE, scenario.id, document(node("r1")), expected_version=1)
    assert set(saved.layout.nodes) == {"r1"}


def test_saving_a_draft_carries_an_embedded_layout_to_the_scenario(world: World) -> None:
    scenario = world.create()
    saved = world.service.save_draft(
        ALICE, scenario.id, document(layout=LAYOUT), expected_version=1
    )
    assert saved.layout.nodes["r1"].x == 10.0 and saved.layout_version == 1
    stored = world.revisions.get(saved.draft_revision_id)
    assert stored.topology.layout.nodes == {}


# ------------------------------------------- criterion 4: approval, immutability, errors


def test_submit_and_approve_freeze_a_numbered_revision(world: World) -> None:
    scenario = world.create()
    submitted = world.service.submit(ALICE, scenario.id, comment="please")
    assert submitted.status is ScenarioStatus.IN_REVIEW
    with pytest.raises(ScenarioStateError) as exc:  # frozen while in review
        world.service.save_draft(ALICE, scenario.id, document(), expected_version=2)
    assert exc.value.code == "scenario_in_review"
    approved = world.service.approve(ADMIN, scenario.id, comment="ok")
    assert approved.status is ScenarioStatus.APPROVED and approved.draft_revision_id is None
    revision = world.revisions.get(approved.latest_approved_revision_id)
    assert revision.status is RevisionStatus.APPROVED and revision.number == 1
    assert revision.decided_by == "root"


def test_editing_an_approved_scenario_starts_a_new_draft_and_never_touches_the_approved_one(
    world: World,
) -> None:
    scenario = world.approved()
    first = world.revisions.get(scenario.latest_approved_revision_id)
    edited = world.service.save_draft(
        ALICE, scenario.id, document(node("r1"), node("r2")), expected_version=scenario.version
    )
    assert edited.status is ScenarioStatus.DRAFT
    assert edited.latest_approved_revision_id == first.id  # still the approved one
    assert world.revisions.get(first.id) == first
    new_draft = world.revisions.get(edited.draft_revision_id)
    assert new_draft.is_draft and new_draft.parent_revision_id == first.id
    assert new_draft.topology_id == first.topology_id
    world.service.submit(ALICE, scenario.id)
    second = world.service.approve(ADMIN, scenario.id)
    assert world.revisions.get(second.latest_approved_revision_id).number == 2
    assert world.revisions.get(first.id) == first  # the first is still exactly as approved


def test_an_approved_revision_cannot_be_modified_through_the_revision_store(
    world: World,
) -> None:
    from cyberrange.domain import ConflictError

    scenario = world.approved()
    with pytest.raises(ConflictError) as exc:
        world.revisions.update_draft(
            scenario.latest_approved_revision_id,
            world.revisions.get(scenario.latest_approved_revision_id).topology,
            actor="alice",
        )
    assert exc.value.code == "revision_immutable"


def test_a_scenario_with_error_diagnostics_cannot_be_submitted(world: World) -> None:
    scenario = world.create(document=unknown_pin_document())
    with pytest.raises(ScenarioInvalidError) as exc:
        world.service.submit(ALICE, scenario.id)
    assert exc.value.code == "scenario_has_errors"
    codes = {d["code"] for d in exc.value.details["diagnostics"]}
    assert "definition_unknown" in codes
    assert all(d["severity"] == "error" for d in exc.value.details["diagnostics"])
    assert world.service.get(ALICE, scenario.id).scenario.status is ScenarioStatus.DRAFT
    failures = [e for e in world.audit.events if e.action == "scenario.submit"]
    assert failures and failures[-1].outcome.value == "failure"
    assert failures[-1].details["reason"] == "scenario_has_errors"


def test_approval_revalidates_and_refuses_what_became_invalid(tmp_path) -> None:
    live = LiveLookup(StaticDefinitionLookup([DEFINITION]))
    w = build(tmp_path, "memory", definitions=live)
    scenario = w.create()
    w.service.submit(ALICE, scenario.id)
    live.inner = StaticDefinitionLookup([definition(DefinitionStatus.DEPRECATED)])
    with pytest.raises(ScenarioInvalidError) as exc:
        w.service.approve(ADMIN, scenario.id)
    assert {d["code"] for d in exc.value.details["diagnostics"]} == {"definition_deprecated"}
    still = w.service.get(ALICE, scenario.id).scenario
    assert still.status is ScenarioStatus.IN_REVIEW and still.latest_approved_revision_id is None


def test_only_a_scenario_in_review_can_be_approved_or_rejected(world: World) -> None:
    scenario = world.create()
    for call in (world.service.approve, world.service.reject):
        with pytest.raises(ScenarioStateError) as exc:
            call(ADMIN, scenario.id)
        assert exc.value.code == "scenario_state"
    with pytest.raises(ScenarioStateError):
        world.service.withdraw(ALICE, scenario.id)
    approved = world.approved()
    with pytest.raises(ScenarioStateError):
        world.service.submit(ALICE, approved.id)


def test_reject_records_the_refusal_and_returns_the_scenario_to_draft(world: World) -> None:
    scenario = world.create()
    world.service.submit(ALICE, scenario.id)
    rejected_id = world.service.get(ALICE, scenario.id).scenario.draft_revision_id
    back = world.service.reject(ADMIN, scenario.id, comment="no")
    assert back.status is ScenarioStatus.DRAFT and back.draft_revision_id != rejected_id
    rejected = world.revisions.get(rejected_id)
    assert rejected.status is RevisionStatus.REJECTED and rejected.decision_comment == "no"
    reopened = world.revisions.get(back.draft_revision_id)
    assert reopened.is_draft and reopened.content_hash == rejected.content_hash
    assert reopened.parent_revision_id == rejected_id
    # editing continues on the new draft
    world.service.save_draft(
        ALICE, scenario.id, document(node("r2")), expected_version=back.version
    )


def test_withdraw_takes_a_submitted_draft_back(world: World) -> None:
    scenario = world.create()
    world.service.submit(ALICE, scenario.id)
    back = world.service.withdraw(ALICE, scenario.id)
    assert back.status is ScenarioStatus.DRAFT
    world.service.save_draft(ALICE, scenario.id, document(), expected_version=back.version)


def test_diagnostics_validate_the_working_content_again(world: World) -> None:
    scenario = world.create(document=unknown_pin_document())
    report, revision = world.service.validate(ALICE, scenario.id)
    assert report.has_errors and revision.id == scenario.draft_revision_id
    assert world.service.validate(ALICE, world.create().id)[0].ok


def test_diff_between_approved_and_working_content(world: World) -> None:
    scenario = world.approved()
    world.service.save_draft(
        ALICE, scenario.id, document(node("r1"), node("r2")), expected_version=scenario.version
    )
    old, new, diff = world.service.diff(ALICE, scenario.id)
    assert old.is_approved and new.is_draft and not diff.is_empty
    assert any("r2" in c.render() for c in diff.changes)
    same_old, same_new, empty = world.service.diff(ALICE, scenario.id, old=old.id, new=old.id)
    assert empty.is_empty and same_old.id == same_new.id == old.id
    with pytest.raises(Exception) as exc:  # a revision of another scenario is not found
        world.service.diff(ALICE, scenario.id, old=world.create().draft_revision_id)
    assert getattr(exc.value, "code", "") == "revision_not_found"


def test_diff_without_a_baseline_says_so(world: World) -> None:
    scenario = world.create()
    with pytest.raises(Exception) as exc:
        world.service.diff(ALICE, scenario.id)
    assert getattr(exc.value, "code", "") == "diff_baseline_missing"


# -------------------------------------------------------- criterion 5: delete and instances


def test_delete_is_refused_while_an_instance_is_not_archived(world: World) -> None:
    scenario = world.approved()
    world.instances.by_scenario[scenario.id] = [
        InstanceRef("ins_000001", "active"),
        InstanceRef("ins_000002", "archived"),
    ]
    with pytest.raises(ScenarioInUseError) as exc:
        world.service.delete(ALICE, scenario.id)
    assert exc.value.code == "scenario_in_use"
    assert exc.value.details["count"] == 1
    assert exc.value.details["instances"] == [{"id": "ins_000001", "state": "active"}]
    assert world.service.get(ALICE, scenario.id).scenario.id == scenario.id
    refused = [e for e in world.audit.events if e.action == "scenario.delete"]
    assert (
        refused[-1].outcome.value == "failure"
        and refused[-1].details["reason"] == "scenario_in_use"
    )
    world.instances.by_scenario[scenario.id] = [InstanceRef("ins_000001", "archived")]
    world.service.delete(ALICE, scenario.id)
    with pytest.raises(ScenarioNotFoundError):
        world.service.get(ALICE, scenario.id)


def test_delete_removes_the_draft_but_keeps_approved_revisions_and_the_audit_trail(
    world: World,
) -> None:
    scenario = world.approved()
    edited = world.service.save_draft(
        ALICE, scenario.id, document(node("r1"), node("r2")), expected_version=scenario.version
    )
    approved_id = scenario.latest_approved_revision_id
    world.service.delete(ALICE, scenario.id)
    from cyberrange.domain import NotFoundError

    with pytest.raises(NotFoundError):
        world.revisions.get(edited.draft_revision_id)
    assert world.revisions.get(approved_id).is_approved  # immutable: stays
    assert world.actions(scenario.id)[-1] == "scenario.delete"
    assert "scenario.create" in world.actions(scenario.id)


def test_delete_with_no_instance_lookup_configured_uses_the_stub(tmp_path) -> None:
    """Until T53 the default lookup reports no instances, so delete is allowed."""
    from cyberrange.scenarios import NoInstances, ScenarioService

    w = build(tmp_path, "memory")
    service = ScenarioService(
        store=w.store,
        revisions=w.revisions,
        clock=w.clock,
        ids=w.ids,
        audit=w.audit,
        definitions=StaticDefinitionLookup([DEFINITION]),
    )
    assert NoInstances().unarchived("scn_000001", tenant=TENANT) == ()
    scenario = service.create_blank(CAROL, title="x")
    service.delete(CAROL, scenario.id)


def test_approved_revision_for_launch_needs_use_and_an_approved_revision(world: World) -> None:
    draft_only = world.create()
    with pytest.raises(ScenarioStateError) as exc:
        world.service.approved_revision(ALICE, draft_only.id)
    assert exc.value.code == "scenario_not_approved"
    scenario = share(world, world.approved(), Right.USE)
    revision = world.service.approved_revision(BOB, scenario.id)
    assert revision.id == scenario.latest_approved_revision_id
    # editing starts a draft but a launch still gets the approved content
    world.service.save_draft(
        ALICE, scenario.id, document(node("r2")), expected_version=scenario.version
    )
    assert world.service.approved_revision(BOB, scenario.id).id == revision.id
    with pytest.raises(ScenarioStateError) as exc:
        world.service.approved_revision(
            BOB, scenario.id, world.service.get(ALICE, scenario.id).scenario.draft_revision_id
        )
    assert exc.value.code == "revision_not_approved"
    world.service.archive(ALICE, scenario.id)
    with pytest.raises(ScenarioStateError) as exc:
        world.service.approved_revision(BOB, scenario.id)
    assert exc.value.code == "scenario_archived"
