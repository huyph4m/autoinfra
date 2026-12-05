"""T55 acceptance 1 (publish pins the digest), 3 (use is an independent copy) and 8 (unpublish
keeps copies; every state change is audited), at the service level."""

from __future__ import annotations

import pytest

from cyberrange.domain import AuditOutcome, DomainValidationError, PolicyDeniedError
from cyberrange.knowledge import (
    EntryAudience,
    EntryNotFoundError,
    EntrySharing,
    EntryStateError,
    EntryVersionConflictError,
)
from cyberrange.scenarios import (
    Audience,
    Caller,
    Origin,
    Right,
    ScenarioNotFoundError,
    ScenarioStateError,
    Sharing,
)

from .conftest import ADMIN, ALICE, BOB, CAROL, METADATA, NOPERM, VEE, ZED, World, topology_document


def test_publishing_needs_the_publish_permission(world: World) -> None:
    sid = world.approved()
    for who in (VEE, CAROL, NOPERM):
        with pytest.raises(PolicyDeniedError) as err:
            world.service.publish(who, scenario_id=sid, metadata=METADATA)
        assert err.value.code == "policy_denied"
        assert err.value.details["rule_ids"]
    assert world.service.list(ALICE) == ()
    denied = [e for e in world.audit.events if e.action == "knowledge.publish"]
    assert denied and all(e.outcome is AuditOutcome.DENIED for e in denied)


def test_publishing_needs_an_approved_revision(world: World) -> None:
    caller = Caller.of(ALICE)
    draft = world.scenarios.create_from_document(
        caller, title="Draft", document=topology_document("Draft")
    )
    with pytest.raises(ScenarioStateError) as err:
        world.service.publish(ALICE, scenario_id=draft.id, metadata=METADATA)
    assert err.value.code == "scenario_not_approved"
    world.scenarios.submit(caller, draft.id)  # in review is not approved either
    with pytest.raises(ScenarioStateError):
        world.service.publish(ALICE, scenario_id=draft.id, metadata=METADATA)
    assert world.service.list(ALICE) == ()
    assert "knowledge.publish" in world.actions()  # the refusal is audited
    failed = [e for e in world.audit.events if e.action == "knowledge.publish"]
    assert failed[-1].outcome is AuditOutcome.FAILURE
    assert failed[-1].details["reason"] == "scenario_not_approved"


def test_only_the_owner_or_an_administrator_publishes_a_scenario(world: World) -> None:
    sid = world.approved(ALICE)
    world.scenarios.set_sharing(Caller.of(ALICE), sid, Sharing(audience=Audience.PRIVATE))
    with pytest.raises(ScenarioNotFoundError):  # BOB cannot even see it
        world.service.publish(BOB, scenario_id=sid, metadata=METADATA)
    world.scenarios.set_sharing(
        Caller.of(ALICE), sid, Sharing(audience=Audience.TENANT, right=Right.EDIT)
    )
    with pytest.raises(PolicyDeniedError) as err:  # visible, even editable, but not the owner's
        world.service.publish(BOB, scenario_id=sid, metadata=METADATA)
    assert err.value.code == "scenario_right_required"
    assert world.service.publish(ADMIN, scenario_id=sid, metadata=METADATA).entry.owner == "root"
    with pytest.raises(ScenarioNotFoundError):
        world.service.publish(ZED, scenario_id=sid, metadata=METADATA)


def test_the_entry_pins_the_revision_digest_and_ignores_later_source_changes(
    world: World,
) -> None:
    caller = Caller.of(ALICE)
    sid = world.approved(ALICE)
    revision = world.scenarios.approved_revision(caller, sid)
    detail = world.publish(ALICE, scenario_id=sid)
    version = detail.version
    assert version.revision_digest == revision.content_hash
    assert version.source_revision_id == revision.id and version.source_scenario_id == sid
    assert version.topology.compute_hash() == revision.content_hash

    # the source scenario moves on: a new draft, approved as revision 2, then archived
    world.scenarios.save_draft(
        caller,
        sid,
        topology_document("Changed", nodes=3),
        expected_version=world.scenarios.get(caller, sid).scenario.version,
    )
    world.scenarios.submit(caller, sid)
    world.scenarios.approve(Caller.of(ADMIN), sid)
    newest = world.scenarios.approved_revision(caller, sid)
    assert newest.content_hash != revision.content_hash

    again = world.service.get(ALICE, detail.entry.id)
    assert again.version.revision_digest == revision.content_hash
    assert len(again.version.topology.nodes) == 1
    snapshot = world.service.snapshot(detail.entry.id, principal=ALICE)
    assert snapshot.topology.compute_hash() == revision.content_hash


def test_a_new_version_can_repin_the_latest_revision_and_old_versions_stay(world: World) -> None:
    caller = Caller.of(ALICE)
    sid = world.approved(ALICE)
    detail = world.publish(ALICE, scenario_id=sid)
    first_digest = detail.version.revision_digest
    world.scenarios.save_draft(
        caller,
        sid,
        topology_document("v2", nodes=2),
        expected_version=world.scenarios.get(caller, sid).scenario.version,
    )
    world.scenarios.submit(caller, sid)
    world.scenarios.approve(Caller.of(ADMIN), sid)

    metadata_only = world.service.new_version(
        ALICE, detail.entry.id, metadata={**METADATA, "change_note": "typo"}
    )
    assert metadata_only.version.number == 2
    assert metadata_only.version.revision_digest == first_digest

    repinned = world.service.new_version(
        ALICE,
        detail.entry.id,
        metadata={**METADATA, "change_note": "two routers"},
        use_latest=True,
        expected_version=2,
    )
    assert repinned.version.number == 3
    assert repinned.version.revision_digest != first_digest
    assert len(repinned.version.topology.nodes) == 2
    history = world.service.versions(ALICE, detail.entry.id)
    assert [v.number for v in history] == [1, 2, 3]
    assert history[0].revision_digest == first_digest and len(history[0].topology.nodes) == 1
    with pytest.raises(EntryVersionConflictError):
        world.service.new_version(ALICE, detail.entry.id, metadata=METADATA, expected_version=2)


def test_use_creates_an_independent_scenario_with_the_origin_recorded(world: World) -> None:
    detail = world.publish(ALICE)
    snapshot = world.service.snapshot(detail.entry.id, principal=BOB)
    copy = world.scenarios.create_from_library(
        Caller.of(BOB), principal=BOB, entry_id=detail.entry.id
    )
    assert copy.owner == "bob" and copy.title == METADATA["title"]
    assert copy.origin == Origin(
        kind="library_entry", id=detail.entry.id, topology_hash=snapshot.topology.compute_hash()
    )
    assert copy.id != detail.entry.id and copy.topology_id != ""
    # independent: editing the copy never touches the entry
    caller = Caller.of(BOB)
    world.scenarios.save_draft(
        caller,
        copy.id,
        topology_document("mine", nodes=4),
        expected_version=copy.version,
    )
    assert world.service.get(BOB, detail.entry.id).version.topology.compute_hash() == (
        detail.version.revision_digest
    )
    assert "knowledge.use" in world.actions()


def test_view_only_audience_cannot_use(world: World) -> None:
    detail = world.publish(
        ALICE, sharing=EntrySharing(audience=EntryAudience.TENANT, right=Right.VIEW)
    )
    with pytest.raises(EntryNotFoundError):
        world.service.snapshot(detail.entry.id, principal=BOB)
    with pytest.raises(EntryNotFoundError):
        world.scenarios.create_from_library(Caller.of(BOB), principal=BOB, entry_id=detail.entry.id)
    with pytest.raises(PolicyDeniedError) as err:
        world.service.use_right(BOB, detail.entry.id)
    assert err.value.code == "library_right_required"
    assert world.service.use_right(ALICE, detail.entry.id).right is Right.EDIT


def test_unpublishing_hides_the_entry_but_keeps_copies_and_their_origin(world: World) -> None:
    detail = world.publish(ALICE)
    eid = detail.entry.id
    copy = world.scenarios.create_from_library(Caller.of(BOB), principal=BOB, entry_id=eid)
    hidden = world.service.unpublish(ALICE, eid)
    assert not hidden.entry.published
    # hidden from new use, everywhere, even for the owner's own use
    for who in (BOB, ALICE):
        with pytest.raises(EntryNotFoundError):
            world.service.snapshot(eid, principal=who)
    with pytest.raises(EntryNotFoundError):
        world.scenarios.create_from_library(Caller.of(BOB), principal=BOB, entry_id=eid)
    with pytest.raises(EntryNotFoundError):
        world.service.get(BOB, eid)
    assert world.service.list(BOB) == ()
    # the copy and its origin are untouched
    kept = world.scenarios.get(Caller.of(BOB), copy.id).scenario
    assert kept.origin is not None and kept.origin.id == eid and kept.origin.kind == "library_entry"
    # owner and curator still see it and can bring it back
    assert world.service.get(ALICE, eid).entry.status.value == "unpublished"
    with pytest.raises(EntryStateError):
        world.service.unpublish(ALICE, eid)
    assert world.service.republish(ALICE, eid).entry.published
    assert world.service.snapshot(eid, principal=BOB).entry_id == eid


def test_every_state_change_is_audited_with_the_actor_and_the_entry(world: World) -> None:
    detail = world.publish(ALICE)
    eid = detail.entry.id
    world.service.set_sharing(ALICE, eid, EntrySharing(audience=EntryAudience.PRIVATE))
    world.service.new_version(ALICE, eid, metadata=METADATA)
    world.service.set_script(ALICE, eid, "# changed")
    world.service.set_video_link(ALICE, eid, "https://video.example.org/demo")
    world.service.unpublish(ALICE, eid)
    world.service.republish(ALICE, eid)
    seen = [e for e in world.audit.events if e.subject_id == eid and e.outcome.value == "success"]
    assert [e.action for e in seen] == [
        "knowledge.publish",
        "knowledge.sharing",
        "knowledge.version",
        "knowledge.script",
        "knowledge.video",
        "knowledge.unpublish",
        "knowledge.republish",
    ]
    assert all(e.actor == "alice" and e.tenant == "acme" for e in seen)
    assert all(e.subject_type == "library_entry" for e in seen)
    flat = repr([e.details for e in seen])
    assert "changed" not in flat and "video.example.org" not in flat  # no content in events


def test_metadata_is_validated(world: World) -> None:
    sid = world.approved()
    for bad in (
        {"title": "   "},
        {"title": "bad\x00title"},
        {"category": "Has Spaces"},
        {"tags": ["ok", "Not OK"]},
        {"difficulty": "godlike"},
        {"summary": "key AKIAABCDEFGHIJKLMNOP leaked"},
        {"estimated_duration_minutes": 0},
    ):
        with pytest.raises(DomainValidationError):
            world.service.publish(ALICE, scenario_id=sid, metadata={**METADATA, **bad})
    assert world.service.list(ALICE) == ()
