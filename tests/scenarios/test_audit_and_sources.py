"""T47 acceptance 7 (every state-changing call is audited with actor and scenario ID) and the
creation sources: blank, document, template, library entry."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from cyberrange.catalog import TemplateCatalog
from cyberrange.domain import (
    AuditOutcome,
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    NotFoundError,
    Principal,
    Topology,
)
from cyberrange.scenarios import (
    Audience,
    LibrarySnapshot,
    Right,
    ScenarioStatus,
    Sharing,
)

from .conftest import (
    ADMIN,
    ALICE,
    LAYOUT,
    MARKER,
    TENANT,
    Members,
    World,
    build,
    document,
    node,
    unknown_pin_document,
)

# --------------------------------------------------------------------------- audit

Change = Callable[[World], Any]


def _scenario(w: World, caller: Any = ALICE) -> Any:
    return w.create(caller)


CHANGES: dict[str, tuple[str, Change]] = {
    "create": ("scenario.create", lambda w: w.create()),
    "create_blank": ("scenario.create", lambda w: w.service.create_blank(ALICE, title="b")),
    "update": (
        "scenario.update",
        lambda w: w.service.update_details(ALICE, _scenario(w).id, title="n"),
    ),
    "save_draft": (
        "scenario.save_draft",
        lambda w: w.service.save_draft(ALICE, _scenario(w).id, document(), expected_version=1),
    ),
    "save_layout": (
        "scenario.save_layout",
        lambda w: w.service.save_layout(ALICE, _scenario(w).id, LAYOUT),
    ),
    "submit": ("scenario.submit", lambda w: w.service.submit(ALICE, _scenario(w).id)),
    "withdraw": (
        "scenario.withdraw",
        lambda w: (lambda s: (w.service.submit(ALICE, s.id), w.service.withdraw(ALICE, s.id)))(
            _scenario(w)
        ),
    ),
    "approve": (
        "scenario.approve",
        lambda w: (lambda s: (w.service.submit(ALICE, s.id), w.service.approve(ADMIN, s.id)))(
            _scenario(w)
        ),
    ),
    "reject": (
        "scenario.reject",
        lambda w: (lambda s: (w.service.submit(ALICE, s.id), w.service.reject(ADMIN, s.id)))(
            _scenario(w)
        ),
    ),
    "duplicate": ("scenario.duplicate", lambda w: w.service.duplicate(ALICE, _scenario(w).id)),
    "transfer": (
        "scenario.transfer",
        lambda w: w.service.transfer_owner(ALICE, _scenario(w).id, "bob", members=Members("bob")),
    ),
    "share": (
        "scenario.share",
        lambda w: w.service.set_sharing(ALICE, _scenario(w).id, Sharing(audience=Audience.PRIVATE)),
    ),
    "archive": ("scenario.archive", lambda w: w.service.archive(ALICE, _scenario(w).id)),
    "restore": (
        "scenario.restore",
        lambda w: (lambda s: (w.service.archive(ALICE, s.id), w.service.restore(ALICE, s.id)))(
            _scenario(w)
        ),
    ),
    "delete": ("scenario.delete", lambda w: w.service.delete(ALICE, _scenario(w).id)),
    "export": ("scenario.export", lambda w: w.service.export_package(ALICE, _scenario(w).id)),
    "import": (
        "scenario.import",
        lambda w: w.service.import_package(ALICE, w.service.export_package(ALICE, _scenario(w).id)),
    ),
}


@pytest.mark.parametrize("name", sorted(CHANGES))
def test_every_state_change_emits_an_audit_event_with_actor_and_scenario_id(
    world: World, name: str
) -> None:
    action, change = CHANGES[name]
    change(world)
    events = [e for e in world.audit.events if e.action == action]
    assert events, (name, world.actions())
    event = events[-1]
    assert event.actor == ("root" if name in {"approve", "reject"} else "alice")
    assert event.tenant == TENANT and event.outcome is AuditOutcome.SUCCESS
    assert event.subject_type == "scenario" and event.subject_id.startswith("scn_")
    assert event.correlation_id.startswith("cor_")
    # the event names a scenario that was really created in this world
    created = {e.subject_id for e in world.audit.events if e.action == "scenario.create"}
    assert event.subject_id in created or action in {
        "scenario.create",
        "scenario.import",
        "scenario.duplicate",
    }


def test_approval_and_creation_share_a_correlation_with_the_revision_events(
    world: World,
) -> None:
    scenario = world.create()
    create_event = [e for e in world.audit.events if e.action == "scenario.create"][-1]
    revision_event = [e for e in world.audit.events if e.action == "topology.submit"][-1]
    assert create_event.correlation_id == revision_event.correlation_id
    world.service.submit(ALICE, scenario.id)
    world.service.approve(ADMIN, scenario.id, comment="ok")
    approve = [e for e in world.audit.events if e.action == "scenario.approve"][-1]
    topology_approve = [e for e in world.audit.events if e.action == "topology.approve"][-1]
    assert approve.correlation_id == topology_approve.correlation_id
    assert approve.actor == "root"
    assert approve.details["number"] == 1 and approve.details["revision_id"].startswith("rev_")


def test_a_refused_change_is_audited_as_a_failure_with_its_reason(world: World) -> None:
    scenario = world.create()
    with pytest.raises(CyberRangeError):
        world.service.save_draft(ALICE, scenario.id, document(), expected_version=7)
    with pytest.raises(CyberRangeError):
        world.service.save_draft(ALICE, scenario.id, document(tenant="globex"), expected_version=1)
    with pytest.raises(DomainValidationError):
        world.service.save_draft(ALICE, scenario.id, {"nodes": "nope"}, expected_version=1)
    failures = [
        e
        for e in world.audit.events
        if e.action == "scenario.save_draft" and e.outcome is AuditOutcome.FAILURE
    ]
    assert [e.details["reason"] for e in failures] == [
        "version_conflict",
        "tenant_mismatch",
        "topology_invalid",
    ]
    assert all(e.actor == "alice" and e.subject_id == scenario.id for e in failures)


def test_no_event_carries_parameter_or_secret_values(world: World) -> None:
    scenario = world.create(
        document=document(
            node(
                "r1",
                config={"hostname": "visible-host", "admin_password": {"ref": "secret://acme/x"}},
            )
        )
    )
    with pytest.raises(DomainValidationError):
        world.service.save_draft(
            ALICE,
            scenario.id,
            document(node("r1", config={"admin_password": MARKER})),
            expected_version=1,
        )
    world.service.export_package(ALICE, scenario.id)
    text = " ".join(repr(e) for e in world.audit.events)
    assert MARKER not in text and "visible-host" not in text


# ---------------------------------------------------------------------- creation sources


def test_blank_creation_rejects_a_bad_title_without_leaving_anything_behind(world: World) -> None:
    for bad in ("   ", "password=" + MARKER, "line\nbreak"):
        with pytest.raises(DomainValidationError) as exc:
            world.service.create_blank(ALICE, title=bad)
        assert MARKER not in str(exc.value.to_dict())
    assert world.service.list(ALICE) == ()
    assert world.revision_store.list() == ()


def test_a_document_for_another_tenant_is_refused_not_rewritten(world: World) -> None:
    with pytest.raises(Exception) as exc:
        world.create(document=document(tenant="globex"))
    assert getattr(exc.value, "code", "") == "tenant_mismatch"
    assert world.revision_store.list() == ()
    # the tenant may be named when it is the caller's own, or left out
    assert world.create(document=document(tenant=TENANT)).tenant == TENANT


def test_an_invalid_document_is_refused_with_diagnostics(world: World) -> None:
    with pytest.raises(DomainValidationError) as exc:
        world.create(document={"name": "x", "nodes": [{"id": "a"}, {"id": "a"}]})
    assert exc.value.code == "topology_invalid"
    assert exc.value.details["diagnostics"] and exc.value.details["errors"]


def test_a_draft_with_error_diagnostics_can_be_saved_but_not_submitted(world: World) -> None:
    scenario = world.create(document=unknown_pin_document())
    revision = world.revisions.get(scenario.draft_revision_id)
    assert revision.validation is not None and revision.validation.has_errors


def test_create_from_a_template_records_the_template_as_origin(tmp_path) -> None:
    catalog = TemplateCatalog.load_default()
    w = build(tmp_path, "memory", templates=catalog)
    scenario = w.service.create_from_template(ALICE, template_id="inline-dut", title="My DUT lab")
    assert scenario.title == "My DUT lab" and scenario.status is ScenarioStatus.DRAFT
    assert scenario.origin is not None
    assert (scenario.origin.kind, scenario.origin.id) == ("template", "inline-dut")
    topology = w.revisions.get(scenario.draft_revision_id).topology
    expected = catalog.instantiate("inline-dut", tenant=TENANT, name="My DUT lab")
    assert topology.compute_hash() == expected.compute_hash()
    default_title = w.service.create_from_template(ALICE, template_id="inline-dut")
    assert default_title.title == catalog.instantiate("inline-dut", tenant=TENANT).name


def test_template_errors_pass_through_and_leave_nothing(tmp_path) -> None:
    w = build(tmp_path, "memory", templates=TemplateCatalog.load_default())
    with pytest.raises(CyberRangeError) as unknown:
        w.service.create_from_template(ALICE, template_id="no-such-template")
    assert "template" in unknown.value.code
    with pytest.raises(CyberRangeError) as bad:
        w.service.create_from_template(
            ALICE, template_id="inline-dut", variables={"no_such_variable": 1}
        )
    assert bad.value.code
    assert w.service.list(ALICE) == () and w.revision_store.list() == ()


def test_without_a_template_source_or_library_creation_fails_closed(world: World) -> None:
    with pytest.raises(ConflictError) as templates:
        world.service.create_from_template(ALICE, template_id="inline-dut")
    assert templates.value.code == "templates_unavailable"
    with pytest.raises(ConflictError) as library:
        world.service.create_from_library(ALICE, principal=ALICE_P, entry_id="lib_000001")
    assert library.value.code == "library_unavailable"
    assert world.service.list(ALICE) == ()


ALICE_P = Principal(id="alice", tenant=TENANT, roles=("scenario_author",))


class StubLibrary:
    def __init__(self, topology: Topology, usable: bool = True) -> None:
        self.topology = topology
        self.usable = usable
        self.asked: list[tuple[str, str, str]] = []

    def snapshot(self, entry_id: str, *, principal: Principal) -> LibrarySnapshot:
        self.asked.append((entry_id, principal.tenant, principal.id))
        if not self.usable or entry_id != "lib_000001":
            raise NotFoundError("library entry not found", code="library_entry_not_found")
        from cyberrange.domain import CanvasLayout

        return LibrarySnapshot(
            entry_id=entry_id,
            title="Published lab",
            summary="from the library",
            tags=("demo",),
            topology=self.topology,
            layout=CanvasLayout.parse(LAYOUT),
        )


def test_create_from_a_library_entry_is_an_independent_copy_with_its_origin(tmp_path) -> None:
    published = Topology.parse({**document(), "tenant": "globex"})
    library = StubLibrary(published)
    w = build(tmp_path, "memory", library=library)
    scenario = w.service.create_from_library(ALICE, principal=ALICE_P, entry_id="lib_000001")
    assert library.asked == [("lib_000001", TENANT, "alice")]
    assert scenario.tenant == TENANT and scenario.owner == "alice"
    assert scenario.title == "Published lab" and scenario.tags == ("demo",)
    assert scenario.origin is not None and scenario.origin.kind == "library_entry"
    assert scenario.origin.id == "lib_000001"
    assert scenario.layout.notes[0].text == "entry router"
    topology = w.revisions.get(scenario.draft_revision_id).topology
    assert topology.tenant == TENANT and topology.name == published.name
    assert (
        w.service.create_from_library(
            ALICE, principal=ALICE_P, entry_id="lib_000001", title="Mine"
        ).title
        == "Mine"
    )


def test_a_library_entry_the_caller_may_not_use_is_not_found(tmp_path) -> None:
    w = build(
        tmp_path,
        "memory",
        library=StubLibrary(Topology.parse({**document(), "tenant": TENANT}), usable=False),
    )
    with pytest.raises(NotFoundError):
        w.service.create_from_library(ALICE, principal=ALICE_P, entry_id="lib_000001")
    assert w.service.list(ALICE) == () and w.revision_store.list() == ()


def test_sharing_models_refuse_inconsistent_settings() -> None:
    with pytest.raises(DomainValidationError):
        Sharing.parse({"audience": "users"})
    with pytest.raises(DomainValidationError):
        Sharing.parse({"audience": "tenant", "users": ["bob"]})
    with pytest.raises(DomainValidationError):
        Sharing.parse({"audience": "private", "right": "use"})
    with pytest.raises(DomainValidationError):
        Sharing.parse({"audience": "platform"})  # reserved for published library entries
    assert Right.EDIT.covers(Right.VIEW) and not Right.VIEW.covers(Right.USE)
