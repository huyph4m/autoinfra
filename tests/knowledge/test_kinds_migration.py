"""T81 criterion 1: entries created before T81 in both in-memory and sqlite stores migrate to
``kind="scenario"`` with all their data intact, while tampered sqlite rows are still caught."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import DEFAULT_EPOCH, InvariantViolationError, KnowledgeKind, Topology
from cyberrange.knowledge import (
    InMemoryKnowledgeStore,
    SqliteKnowledgeStore,
)

from .conftest import METADATA, PDF, SCRIPT, topology_document

T55_SCHEMA = """
CREATE TABLE kc_entries (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    audience TEXT NOT NULL,
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX kc_entries_tenant ON kc_entries (tenant, created_at, id);
CREATE TABLE kc_versions (
    entry_id TEXT NOT NULL,
    number INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (entry_id, number)
);
CREATE TABLE kc_scripts (
    entry_id TEXT NOT NULL,
    number INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (entry_id, number)
);
CREATE TABLE kc_assets (
    id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE TABLE kc_uploads (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    declared_size INTEGER NOT NULL,
    received INTEGER NOT NULL,
    document TEXT NOT NULL
);
"""


def _legacy_payloads() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    topo = Topology.parse({**topology_document("Legacy lab", nodes=2), "tenant": "acme"})
    digest = topo.compute_hash()
    iso = DEFAULT_EPOCH.isoformat().replace("+00:00", "Z")
    entry_doc: dict[str, Any] = {
        "id": "lib_000042",
        "tenant": "acme",
        "owner": "alice",
        "created_at": iso,
        "updated_at": iso,
        "status": "published",
        "sharing": {"audience": "tenant", "right": "use", "users": []},
        "current_version": 1,
        "video": {"kind": "link", "url": "https://videos.example.org/legacy", "asset_id": None},
        "revision": 3,
    }
    assert "kind" not in entry_doc
    version_doc: dict[str, Any] = {
        "entry_id": "lib_000042",
        "number": 1,
        "metadata": METADATA,
        "author": "alice",
        "published_at": iso,
        "source_scenario_id": "scn_000007",
        "source_revision_id": "rev_000009",
        "revision_digest": digest,
        "topology": topo.to_data(),
        "layout": {"nodes": {}, "notes": [], "view": {}},
    }
    assert "kind" not in version_doc
    script_doc: dict[str, Any] = {
        "entry_id": "lib_000042",
        "number": 1,
        "markdown": SCRIPT,
        "author": "alice",
        "created_at": iso,
        "change_note": "first",
        "digest": "sha256:" + "b" * 64,
    }
    asset_doc: dict[str, Any] = {
        "id": "ast_000011",
        "entry_id": "lib_000042",
        "tenant": "acme",
        "kind": "attachment",
        "name": "guide.pdf",
        "media_type": "application/pdf",
        "size": len(PDF),
        "digest": "sha256:" + "c" * 64,
        "created_by": "alice",
        "created_at": iso,
    }
    return entry_doc, version_doc, script_doc, asset_doc


def test_in_memory_store_migrates_pre_t81_entries_to_scenario_with_all_data() -> None:
    entry_doc, version_doc, script_doc, asset_doc = _legacy_payloads()
    store = InMemoryKnowledgeStore.from_legacy(
        entries=[entry_doc],
        versions=[version_doc],
        scripts=[script_doc],
        assets=[asset_doc],
    )
    entry = store.get_entry("lib_000042")
    assert entry.kind is KnowledgeKind.SCENARIO
    assert entry.owner == "alice" and entry.tenant == "acme" and entry.revision == 3
    assert entry.video is not None and entry.video.url == "https://videos.example.org/legacy"
    assert entry.sharing.audience.value == "tenant" and entry.sharing.right.value == "use"

    ver = store.version("lib_000042", 1)
    assert ver.kind is KnowledgeKind.SCENARIO
    assert ver.metadata.title == METADATA["title"]
    assert ver.source_scenario_id == "scn_000007"
    assert ver.topology is not None and len(ver.topology.nodes) == 2
    assert store.scripts("lib_000042")[0].markdown == SCRIPT
    assert store.asset("lib_000042", "ast_000011").size == len(PDF)
    assert store.migrate() == 0  # idempotent


def test_sqlite_store_migrates_pre_t81_database_fixture_with_all_data(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_kc.db"
    entry_doc, version_doc, script_doc, asset_doc = _legacy_payloads()

    raw_db = sqlite3.connect(db_path)
    raw_db.executescript(T55_SCHEMA)
    raw_db.execute(
        "INSERT INTO kc_entries (id, tenant, audience, revision, created_at, document) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            entry_doc["id"],
            entry_doc["tenant"],
            "tenant",
            entry_doc["revision"],
            entry_doc["created_at"],
            json.dumps(entry_doc),
        ),
    )
    raw_db.execute(
        "INSERT INTO kc_versions (entry_id, number, document) VALUES (?, ?, ?)",
        (version_doc["entry_id"], 1, json.dumps(version_doc)),
    )
    raw_db.execute(
        "INSERT INTO kc_scripts (entry_id, number, document) VALUES (?, ?, ?)",
        (script_doc["entry_id"], 1, json.dumps(script_doc)),
    )
    raw_db.execute(
        "INSERT INTO kc_assets (id, entry_id, tenant, digest, size, created_at, document) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            asset_doc["id"],
            asset_doc["entry_id"],
            asset_doc["tenant"],
            asset_doc["digest"],
            asset_doc["size"],
            asset_doc["created_at"],
            json.dumps(asset_doc),
        ),
    )
    raw_db.commit()
    raw_db.close()

    store = SqliteKnowledgeStore(db_path)
    try:
        entry = store.get_entry("lib_000042")
        assert entry.kind is KnowledgeKind.SCENARIO
        assert entry.owner == "alice" and entry.revision == 3
        assert entry.video is not None and entry.video.url == "https://videos.example.org/legacy"
        assert [e.id for e in store.entries_for("acme")] == ["lib_000042"]
        ver = store.version("lib_000042", 1)
        assert ver.kind is KnowledgeKind.SCENARIO
        assert ver.metadata.title == METADATA["title"]
        assert ver.topology is not None and len(ver.topology.nodes) == 2
        assert store.scripts("lib_000042")[0].markdown == SCRIPT
        assert store.asset("lib_000042", "ast_000011").name == "guide.pdf"
        assert store.migrate() == 0  # idempotent on second run
    finally:
        store.close()

    # Verify the migrated sqlite column is cross-checked against tampering on reopen
    tamper = sqlite3.connect(db_path)
    tamper.execute("UPDATE kc_entries SET kind = 'blog' WHERE id = 'lib_000042'")
    tamper.commit()
    tamper.close()

    reopened = SqliteKnowledgeStore(db_path)
    try:
        with pytest.raises(InvariantViolationError) as err:
            reopened.get_entry("lib_000042")
        assert err.value.code == "knowledge_record_corrupt"
    finally:
        reopened.close()
