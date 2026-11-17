"""Acceptance 4: immutable revision store (in-memory and sqlite), YAML export/import."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    ImmutableError,
    InvariantViolationError,
    NotFoundError,
    RecordingAuditSink,
    RevisionRef,
    Topology,
)
from cyberrange.topology import (
    RevisionService,
    RevisionStatus,
    RevisionStore,
    SqliteRevisionStore,
    StaticApprovalLookup,
    revision_from_yaml,
    revision_to_yaml,
)

from .conftest import APPROVALS, base_data, drop_link

ServiceFactory = Callable[..., RevisionService]


def _topology(**changes: object) -> Topology:
    data = base_data()
    data.update(changes)
    return Topology.parse(data)


def _broken() -> Topology:
    return Topology.parse(drop_link(base_data(), "l-gen-ips"))


def test_submit_creates_draft(service_factory: ServiceFactory, audit: RecordingAuditSink) -> None:
    service = service_factory()
    draft = service.submit(_topology(), actor="alice", comment="first cut")
    assert draft.status is RevisionStatus.DRAFT
    assert draft.number is None
    assert draft.id.startswith("rev_") and draft.topology_id.startswith("top_")
    assert draft.content_hash == _topology().compute_hash()
    assert draft.validation is not None and draft.validation.ok
    assert service.get(draft.id) == draft
    assert audit.actions() == ("topology.submit",)
    event = audit.events[0]
    assert event.subject_id == draft.id and event.tenant == "tenant-a"
    assert event.correlation_id.startswith("cor_")


def test_approve_freezes_with_hash_and_increasing_number(
    service_factory: ServiceFactory, audit: RecordingAuditSink
) -> None:
    service = service_factory()
    first = service.submit(_topology(), actor="alice", correlation_id="cor_abc")
    approved = service.approve(first.id, actor="bob", correlation_id="cor_abc")
    assert approved.status is RevisionStatus.APPROVED
    assert approved.number == 1
    assert approved.content_hash == first.content_hash
    assert approved.decided_by == "bob"
    assert approved.ref() == RevisionRef(
        id=approved.id, number=1, content_hash=approved.content_hash
    )

    second = service.submit(
        _topology(description="v2"),
        actor="alice",
        topology_id=approved.topology_id,
        parent_revision_id=approved.id,
    )
    third = service.submit(
        _topology(description="v3"), actor="alice", topology_id=first.topology_id
    )
    assert service.approve(third.id, actor="bob").number == 2
    assert service.approve(second.id, actor="bob").number == 3
    assert service.latest_approved(first.topology_id).id == second.id
    # another topology lineage numbers independently
    other = service.submit(_topology(), actor="alice")
    assert service.approve(other.id, actor="bob").number == 1
    approvals = audit.find(action="topology.approve", correlation_id="cor_abc")
    assert len(approvals) == 1 and approvals[0].details["number"] == 1


def test_revision_with_errors_cannot_be_approved(
    service_factory: ServiceFactory, audit: RecordingAuditSink
) -> None:
    service = service_factory()
    draft = service.submit(_broken(), actor="alice")
    assert draft.validation is not None and draft.validation.has_errors
    with pytest.raises(DomainValidationError) as exc:
        service.approve(draft.id, actor="bob")
    assert exc.value.code == "revision_has_errors"
    codes = {d["code"] for d in exc.value.details["diagnostics"]}
    assert "inline_dut_attachments" in codes
    stored = service.get(draft.id)
    assert stored.status is RevisionStatus.DRAFT and stored.number is None
    failed = audit.find(action="topology.approve")
    assert failed[-1].outcome.value == "failure"


def test_approval_revalidates_against_current_catalog(service_factory: ServiceFactory) -> None:
    lookup = StaticApprovalLookup(components=["nginx-target"], images=[("vendor-ips", "9.1")])
    service = service_factory(lookup)
    draft = service.submit(_topology(), actor="alice")
    with pytest.raises(DomainValidationError) as exc:
        service.approve(draft.id, actor="bob")
    assert {d["code"] for d in exc.value.details["diagnostics"]} == {"image_unknown"}


def test_approved_revision_is_immutable(service_factory: ServiceFactory) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    with pytest.raises(ConflictError) as exc:
        service.update_draft(approved.id, _topology(description="sneaky"), actor="a")
    assert exc.value.code == "revision_immutable"
    with pytest.raises(ConflictError) as exc:
        service.delete_draft(approved.id, actor="a")
    assert exc.value.code == "revision_immutable"
    with pytest.raises(ConflictError) as exc:
        service.approve(approved.id, actor="b")
    assert exc.value.code == "revision_not_draft"
    with pytest.raises(ConflictError):
        service.reject(approved.id, actor="b")
    with pytest.raises((ImmutableError, ValueError)):
        approved.number = 7  # type: ignore[misc]
    assert service.get(approved.id) == approved


def test_store_itself_refuses_to_rewrite_or_delete_approved(
    service_factory: ServiceFactory, store_factory: Callable[[], RevisionStore]
) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    store = store_factory()
    with pytest.raises(ConflictError) as exc:
        store.update(approved.evolve(decision_comment="edited"))
    assert exc.value.code == "revision_immutable"
    with pytest.raises(ConflictError) as exc:
        store.delete(approved.id)
    assert exc.value.code == "revision_immutable"
    with pytest.raises(ConflictError) as exc:
        store.add(approved)
    assert exc.value.code == "revision_exists"
    assert store.get(approved.id) == approved


def test_store_rejects_out_of_sequence_numbers(
    service_factory: ServiceFactory, store_factory: Callable[[], RevisionStore]
) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    draft = service.submit(_topology(description="x"), actor="a", topology_id=approved.topology_id)
    store = store_factory()
    skipped = draft.evolve(
        status=RevisionStatus.APPROVED,
        number=5,
        decided_by="b",
        decided_at=draft.submitted_at,
        validation=approved.validation.evolve(topology_hash=draft.content_hash),  # type: ignore[union-attr]
    )
    with pytest.raises(ConflictError) as exc:
        store.update(skipped)
    assert exc.value.code == "revision_number_conflict"


def test_drafts_can_be_updated_and_deleted(
    service_factory: ServiceFactory, audit: RecordingAuditSink
) -> None:
    service = service_factory()
    draft = service.submit(_broken(), actor="alice")
    fixed = service.update_draft(draft.id, _topology(), actor="alice")
    assert fixed.content_hash != draft.content_hash
    assert fixed.validation is not None and fixed.validation.ok
    assert service.approve(fixed.id, actor="bob").number == 1
    scratch = service.submit(_topology(), actor="alice")
    service.delete_draft(scratch.id, actor="alice")
    with pytest.raises(NotFoundError) as exc:
        service.get(scratch.id)
    assert exc.value.code == "revision_not_found"
    assert "topology.update" in audit.actions() and "topology.delete" in audit.actions()


def test_reject_records_decision(service_factory: ServiceFactory) -> None:
    service = service_factory()
    rejected = service.reject(service.submit(_topology(), actor="a").id, actor="b", comment="no")
    assert rejected.status is RevisionStatus.REJECTED and rejected.number is None
    with pytest.raises(ConflictError):
        service.delete_draft(rejected.id, actor="a")


def test_submit_lineage_checks(service_factory: ServiceFactory) -> None:
    service = service_factory()
    with pytest.raises(NotFoundError) as exc:
        service.submit(_topology(), actor="a", topology_id="top_999")
    assert exc.value.code == "topology_not_found"
    first = service.submit(_topology(), actor="a")
    with pytest.raises(ConflictError) as exc:
        service.submit(_topology(tenant="tenant-b"), actor="a", topology_id=first.topology_id)
    assert exc.value.code == "tenant_mismatch"
    other = service.submit(_topology(), actor="a")
    with pytest.raises(ConflictError) as exc:
        service.submit(
            _topology(), actor="a", topology_id=first.topology_id, parent_revision_id=other.id
        )
    assert exc.value.code == "parent_revision_mismatch"
    assert len(service.list(topology_id=first.topology_id)) == 1
    assert len(service.list(tenant="tenant-a")) == 2
    with pytest.raises(NotFoundError):
        service.latest_approved(first.topology_id)


def test_layout_changes_do_not_change_content_hash(service_factory: ServiceFactory) -> None:
    service = service_factory()
    plain = service.submit(_topology(), actor="a")
    data = base_data()
    data["layout"] = {
        "nodes": {"gen": {"x": 5, "y": 9}},
        "notes": [{"id": "n", "text": "hi", "x": 1, "y": 2}],
    }
    with_layout = service.submit(Topology.parse(data), actor="a")
    assert with_layout.content_hash == plain.content_hash


# ---------------------------------------------------------------- durability


def test_sqlite_hash_stable_across_reopen(tmp_path: Path, clock, ids) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "rev.db"
    store = SqliteRevisionStore(path)
    service = RevisionService(
        store=store, approvals=APPROVALS, clock=clock, ids=ids, audit=RecordingAuditSink()
    )
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    store.close()

    reopened = SqliteRevisionStore(path)
    loaded = reopened.get(approved.id)
    assert loaded == approved
    assert loaded.content_hash == approved.content_hash == loaded.topology.compute_hash()
    assert loaded.compute_hash() == approved.compute_hash()
    assert reopened.last_number(approved.topology_id) == 1
    reopened.close()


def test_sqlite_triggers_block_direct_sql_on_approved_rows(tmp_path: Path, clock, ids) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "rev.db"
    store = SqliteRevisionStore(path)
    service = RevisionService(
        store=store, approvals=APPROVALS, clock=clock, ids=ids, audit=RecordingAuditSink()
    )
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    store.close()
    raw = sqlite3.connect(path)
    with pytest.raises(sqlite3.DatabaseError, match="revision_immutable"):
        raw.execute("UPDATE topology_revisions SET document = '{}' WHERE id = ?", (approved.id,))
    with pytest.raises(sqlite3.DatabaseError, match="revision_immutable"):
        raw.execute("DELETE FROM topology_revisions WHERE id = ?", (approved.id,))
    raw.close()
    assert SqliteRevisionStore(path).get(approved.id) == approved


def test_sqlite_detects_tampered_document(tmp_path: Path, clock, ids) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "rev.db"
    store = SqliteRevisionStore(path)
    service = RevisionService(
        store=store, approvals=APPROVALS, clock=clock, ids=ids, audit=RecordingAuditSink()
    )
    draft = service.submit(_topology(), actor="a")
    raw = sqlite3.connect(path)
    raw.execute(
        "UPDATE topology_revisions SET document = replace(document, 'Inline IPS', 'Evil') "
        "WHERE id = ?",
        (draft.id,),
    )
    raw.commit()
    raw.close()
    with pytest.raises(InvariantViolationError) as exc:
        store.get(draft.id)
    assert exc.value.code == "revision_corrupt"
    store.close()


# --------------------------------------------------------------------- YAML


def test_yaml_export_roundtrips_and_is_deterministic(service_factory: ServiceFactory) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    text = service.export_yaml(approved.id)
    assert text == service.export_yaml(approved.id)
    assert text.startswith("kind: topology_revision\n")
    assert "secret" not in text.lower()
    assert revision_from_yaml(text) == approved
    assert revision_to_yaml(revision_from_yaml(text)) == text


def test_import_creates_new_draft_never_imports_approval(service_factory: ServiceFactory) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    imported = service.import_yaml(service.export_yaml(approved.id), actor="c")
    assert imported.status is RevisionStatus.DRAFT
    assert imported.id != approved.id
    assert imported.content_hash == approved.content_hash
    bare = service.import_yaml(_topology(description="bare").to_yaml(), actor="c")
    assert bare.topology.description == "bare"


def test_import_rejects_edited_revision_document(service_factory: ServiceFactory) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_topology(), actor="a").id, actor="b")
    text = service.export_yaml(approved.id).replace("name: Inline IPS", "name: Edited")
    with pytest.raises(DomainValidationError) as exc:
        service.import_yaml(text, actor="c")
    assert "content_hash_mismatch" in {e["type"] for e in exc.value.details["errors"]}


def test_draft_ref_is_refused(service_factory: ServiceFactory) -> None:
    draft = service_factory().submit(_topology(), actor="a")
    with pytest.raises(DomainValidationError) as exc:
        draft.ref()
    assert exc.value.code == "revision_not_approved"
