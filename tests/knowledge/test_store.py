"""Both knowledge stores enforce the same rules themselves (in-memory and sqlite)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    ConflictError,
    InvariantViolationError,
    Topology,
)
from cyberrange.knowledge import (
    Asset,
    Entry,
    EntryAudience,
    EntryMetadata,
    EntryNotFoundError,
    EntrySharing,
    EntryVersion,
    EntryVersionConflictError,
    InMemoryKnowledgeStore,
    KnowledgeStore,
    ScriptVersion,
    SqliteKnowledgeStore,
    Upload,
)
from cyberrange.scenarios import Right

from .conftest import METADATA, topology_document

DIGEST = "sha256:" + "a" * 64


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[KnowledgeStore]:
    built: Any = (
        InMemoryKnowledgeStore()
        if request.param == "memory"
        else SqliteKnowledgeStore(tmp_path / "kc.db")
    )
    yield built
    if hasattr(built, "close"):
        built.close()


def make_entry(entry_id: str = "lib_000001", tenant: str = "acme", **over: Any) -> Entry:
    data: dict[str, Any] = {
        "id": entry_id,
        "tenant": tenant,
        "owner": "alice",
        "created_at": DEFAULT_EPOCH,
        "updated_at": DEFAULT_EPOCH,
    }
    data.update(over)
    return Entry.parse(data)


def make_version(entry_id: str = "lib_000001", number: int = 1) -> EntryVersion:
    topology = Topology.parse({**topology_document(), "tenant": "acme"})
    return EntryVersion(
        entry_id=entry_id,
        number=number,
        metadata=EntryMetadata.parse(METADATA),
        author="alice",
        published_at=DEFAULT_EPOCH,
        source_scenario_id="scn_000001",
        source_revision_id="rev_000001",
        revision_digest=topology.compute_hash(),
        topology=topology,
    )


def make_script(entry_id: str = "lib_000001", number: int = 1, text: str = "# x") -> ScriptVersion:
    return ScriptVersion(
        entry_id=entry_id,
        number=number,
        markdown=text,
        author="alice",
        created_at=DEFAULT_EPOCH,
        digest=DIGEST,
    )


def make_asset(asset_id: str = "ast_000001", entry_id: str = "lib_000001", size: int = 10) -> Asset:
    return Asset(
        id=asset_id,
        entry_id=entry_id,
        tenant="acme",
        kind="attachment",
        name="a.pdf",
        media_type="application/pdf",
        size=size,
        digest=DIGEST,
        created_by="alice",
        created_at=DEFAULT_EPOCH,
    )


def publish(store: KnowledgeStore, entry_id: str = "lib_000001", **over: Any) -> Entry:
    entry = make_entry(entry_id, **over)
    store.publish(entry, make_version(entry_id), make_script(entry_id))
    return entry


def test_publish_stores_entry_version_and_script_together(store: KnowledgeStore) -> None:
    entry = publish(store)
    assert store.get_entry(entry.id) == entry
    assert [v.number for v in store.versions(entry.id)] == [1]
    assert store.version(entry.id, 1).topology.nodes
    assert [s.number for s in store.scripts(entry.id)] == [1]
    with pytest.raises(ConflictError) as exists:
        publish(store)
    assert exists.value.code == "entry_exists"


def test_unknown_entries_are_not_found(store: KnowledgeStore) -> None:
    with pytest.raises(EntryNotFoundError):
        store.get_entry("lib_000404")
    with pytest.raises(EntryNotFoundError):
        store.version("lib_000404", 1)
    assert store.versions("lib_000404") == () and store.scripts("lib_000404") == ()


def test_update_is_a_compare_and_set_on_the_revision(store: KnowledgeStore) -> None:
    entry = publish(store)
    changed = entry.evolve(revision=2, sharing=EntrySharing(audience=EntryAudience.TENANT))
    store.update_entry(changed, expected_revision=1)
    with pytest.raises(EntryVersionConflictError) as stale:
        store.update_entry(entry.evolve(revision=2), expected_revision=1)
    assert stale.value.details["current_revision"] == 2
    with pytest.raises(InvariantViolationError):
        store.update_entry(changed.evolve(revision=9), expected_revision=2)


def test_identity_never_changes(store: KnowledgeStore) -> None:
    entry = publish(store)
    with pytest.raises(ConflictError) as err:
        store.update_entry(entry.evolve(tenant="globex", revision=2), expected_revision=1)
    assert err.value.code == "entry_identity_changed"


def test_versions_and_scripts_are_append_only_and_consecutive(store: KnowledgeStore) -> None:
    entry = publish(store)
    second = entry.evolve(current_version=2, revision=2)
    store.add_version(second, make_version(number=2), expected_revision=1)
    assert [v.number for v in store.versions(entry.id)] == [1, 2]
    with pytest.raises(EntryVersionConflictError):  # a stale writer re-adding version 2
        store.add_version(second.evolve(revision=3), make_version(number=2), expected_revision=2)
    with pytest.raises(EntryVersionConflictError):
        store.add_version(
            second.evolve(current_version=4, revision=3),
            make_version(number=4),
            expected_revision=2,
        )
    store.add_script(make_script(number=2, text="# two"))
    with pytest.raises(EntryVersionConflictError):
        store.add_script(make_script(number=2, text="# again"))
    assert [s.markdown for s in store.scripts(entry.id)] == ["# x", "# two"]


def test_entries_for_a_tenant_include_platform_entries_only_from_others(
    store: KnowledgeStore,
) -> None:
    publish(store, "lib_000001", tenant="acme")
    publish(store, "lib_000002", tenant="globex")
    publish(
        store,
        "lib_000003",
        tenant="globex",
        sharing=EntrySharing(audience=EntryAudience.PLATFORM, right=Right.USE),
    )
    assert [e.id for e in store.entries_for("acme")] == ["lib_000001", "lib_000003"]
    assert [e.id for e in store.entries_for("globex")] == ["lib_000002", "lib_000003"]
    assert store.entries_for("nobody")[0].id == "lib_000003"


def test_assets_are_attributed_and_summed_per_tenant(store: KnowledgeStore) -> None:
    publish(store)
    store.add_asset(make_asset("ast_000001", size=10))
    store.add_asset(make_asset("ast_000002", size=5))
    assert store.tenant_bytes("acme") == 15 and store.tenant_bytes("globex") == 0
    assert [a.id for a in store.assets("lib_000001")] == ["ast_000001", "ast_000002"]
    assert store.asset("lib_000001", "ast_000002").size == 5
    assert store.digest_in_use(DIGEST)
    with pytest.raises(ConflictError):
        store.add_asset(make_asset("ast_000001"))
    store.delete_asset("ast_000001")
    store.delete_asset("ast_000002")
    assert not store.digest_in_use(DIGEST) and store.tenant_bytes("acme") == 0
    with pytest.raises(Exception, match="asset not found"):
        store.asset("lib_000001", "ast_000001")
    with pytest.raises(EntryNotFoundError):
        store.add_asset(make_asset("ast_000009", entry_id="lib_000404"))


def test_an_asset_is_only_reachable_through_its_own_entry(store: KnowledgeStore) -> None:
    publish(store, "lib_000001")
    publish(store, "lib_000002")
    store.add_asset(make_asset("ast_000001", "lib_000001"))
    with pytest.raises(Exception, match="asset not found"):
        store.asset("lib_000002", "ast_000001")


def test_pending_uploads_count_toward_the_tenant_and_resume_at_their_offset(
    store: KnowledgeStore,
) -> None:
    publish(store)
    upload = Upload(
        id="ast_000007",
        entry_id="lib_000001",
        tenant="acme",
        owner="alice",
        kind="attachment",
        name="a.pdf",
        declared_type="application/pdf",
        declared_size=100,
        created_at=DEFAULT_EPOCH,
    )
    store.add_upload(upload)
    assert store.tenant_bytes("acme") == 100
    store.update_upload(upload.evolve(received=40), expected_received=0)
    with pytest.raises(EntryVersionConflictError) as stale:
        store.update_upload(upload.evolve(received=40), expected_received=0)
    assert stale.value.details["received"] == 40
    assert store.upload("ast_000007").received == 40
    store.delete_upload("ast_000007")
    assert store.tenant_bytes("acme") == 0


def test_sqlite_state_survives_a_reopen_and_a_tampered_row_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "kc.db"
    first = SqliteKnowledgeStore(path)
    publish(first)
    first.close()
    again = SqliteKnowledgeStore(path)
    assert again.get_entry("lib_000001").owner == "alice"
    assert again.version("lib_000001", 1).metadata.title == METADATA["title"]
    again.close()

    import sqlite3

    db = sqlite3.connect(path)
    db.execute("UPDATE kc_entries SET tenant = 'globex'")  # the indexed column no longer matches
    db.commit()
    db.close()
    tampered = SqliteKnowledgeStore(path)
    with pytest.raises(InvariantViolationError) as err:
        tampered.get_entry("lib_000001")
    assert err.value.code == "knowledge_record_corrupt"
    tampered.close()
