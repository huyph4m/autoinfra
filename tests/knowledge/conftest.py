"""Fixtures for the knowledge center service: one world, parametrised over in-memory and sqlite
stores (the scenario, revision and knowledge stores), blobs on the filesystem under tmp_path."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from cyberrange.catalog import RolePermissions
from cyberrange.domain import (
    DEFAULT_EPOCH,
    DefinitionStatus,
    FixedClock,
    NodeDefinition,
    Principal,
    RecordingAuditSink,
    SequentialIdFactory,
    StaticDefinitionLookup,
)
from cyberrange.knowledge import (
    EntryAudience,
    EntryDetail,
    EntrySharing,
    FilesystemBlobStore,
    InMemoryKnowledgeStore,
    KnowledgeService,
    KnowledgeStore,
    Limits,
    SqliteKnowledgeStore,
)
from cyberrange.scenarios import (
    Caller,
    InMemoryScenarioStore,
    Right,
    ScenarioService,
    SqliteScenarioStore,
)
from cyberrange.topology import (
    InMemoryRevisionStore,
    RevisionService,
    SqliteRevisionStore,
    StaticApprovalLookup,
)

TENANT = "acme"
OTHER = "globex"

PORTS = [{"id": "mgmt", "type": "management"}, {"id": "eth0", "type": "data"}]
DEFINITION = NodeDefinition.parse(
    {
        "id": "acme-router",
        "version": "1.0.0",
        "display_name": "Acme router",
        "category": "network",
        "kind": "router",
        "ports": PORTS,
        "parameter_schema": {
            "type": "object",
            "properties": {"hostname": {"type": "string", "maxLength": 20}},
            "additionalProperties": False,
        },
        "engine": {
            "name": "simulated",
            "entry_point": "iac/main.yaml",
            "inputs": ["hostname"],
            "outputs": ["management_address"],
        },
        "status": DefinitionStatus.APPROVED,
    }
)


def topology_document(name: str = "Lab", nodes: int = 1) -> dict[str, Any]:
    return {
        "name": name,
        "nodes": [
            {
                "id": f"r{i}",
                "type": "router",
                "role": "forwarding",
                "ports": PORTS,
                "config": {"hostname": f"r{i}"},
                "definition": DEFINITION.pin().to_data(),
            }
            for i in range(1, nodes + 1)
        ],
    }


def person(user: str, *roles: str, tenant: str = TENANT) -> Principal:
    return Principal(id=user, tenant=tenant, roles=roles)


ALICE = person("alice", "template_owner")
BOB = person("bob", "template_owner")
CAROL = person("carol", "trainer")
VEE = person("vee", "viewer")
ADMIN = person("root", "tenant_admin")
CURATOR = person("kay", "knowledge_curator")
NOPERM = person("nina", "auditor")
ZED = person("zed", "template_owner", tenant=OTHER)
ZADMIN = person("zadmin", "tenant_admin", tenant=OTHER)

METADATA: dict[str, Any] = {
    "title": "Inline IPS demo",
    "summary": "An inline sensor between two segments.",
    "category": "detection",
    "tags": ["ips", "inline"],
    "products": ["acme-ips"],
    "difficulty": "beginner",
    "estimated_duration_minutes": 45,
    "estimated_resources": {"vcpu": 4, "memory_mb": 8192, "storage_gb": 40},
    "change_note": "first",
}

SCRIPT = "# Demo\n\nStep one: open the console.\n\n- check the link\n- run the test\n"


class Permissions(RolePermissions):
    """The real catalog permissions (roles -> permissions)."""


@dataclass
class World:
    service: KnowledgeService
    store: KnowledgeStore
    scenarios: ScenarioService
    audit: RecordingAuditSink
    clock: FixedClock
    ids: SequentialIdFactory
    root: Path
    extra: dict[str, Any] = field(default_factory=dict)

    def approved(self, who: Principal = ALICE, *, name: str = "Lab", nodes: int = 1) -> str:
        """An approved scenario owned by ``who`` (approved by the tenant administrator)."""
        caller = Caller.of(who)
        scenario = self.scenarios.create_from_document(
            caller, title=name, document=topology_document(name, nodes)
        )
        self.scenarios.submit(caller, scenario.id)
        self.scenarios.approve(Caller.of(ADMIN), scenario.id)
        return scenario.id

    def publish(
        self,
        who: Principal = ALICE,
        *,
        scenario_id: str | None = None,
        sharing: EntrySharing | None = None,
        script: str | None = SCRIPT,
        **meta: Any,
    ) -> EntryDetail:
        sid = scenario_id or self.approved(who)
        return self.service.publish(
            who,
            scenario_id=sid,
            metadata={**METADATA, **meta},
            sharing=sharing or EntrySharing(audience=EntryAudience.TENANT, right=Right.USE),
            script_markdown=script,
        )

    def actions(self, prefix: str = "knowledge.") -> list[str]:
        return [e.action for e in self.audit.events if e.action.startswith(prefix)]


def build(tmp_path: Path, kind: str, *, limits: Limits | None = None) -> World:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    lookup = StaticDefinitionLookup([DEFINITION])
    revisions = RevisionService(
        store=InMemoryRevisionStore()
        if kind == "memory"
        else SqliteRevisionStore(tmp_path / "rev.db"),
        approvals=StaticApprovalLookup(),
        clock=clock,
        ids=ids,
        audit=audit,
        definitions=lookup,
    )
    late: dict[str, Any] = {}

    class Library:
        def snapshot(self, entry_id: str, *, tenant: str, user: str) -> Any:
            return late["service"].snapshot(entry_id, tenant=tenant, user=user)

    scenarios = ScenarioService(
        store=InMemoryScenarioStore()
        if kind == "memory"
        else SqliteScenarioStore(tmp_path / "scn.db"),
        revisions=revisions,
        clock=clock,
        ids=ids,
        audit=audit,
        definitions=lookup,
        library=Library(),
    )
    store: KnowledgeStore = (
        InMemoryKnowledgeStore() if kind == "memory" else SqliteKnowledgeStore(tmp_path / "kc.db")
    )
    service = KnowledgeService(
        store=store,
        blobs=FilesystemBlobStore(tmp_path / "kc"),
        scenarios=scenarios,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=Permissions(),
        limits=limits,
    )
    late["service"] = service
    return World(service, store, scenarios, audit, clock, ids, tmp_path)


@pytest.fixture(params=["memory", "sqlite"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[World]:
    built = build(tmp_path, request.param)
    yield built
    close = getattr(built.store, "close", None)
    if close:
        close()


# a few small valid files for upload tests
MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
HTML = b"<!doctype html><html><script>alert(1)</script></html>"


def upload(
    world: World,
    who: Principal,
    entry_id: str,
    data: bytes,
    *,
    kind: str = "attachment",
    name: str = "file.bin",
    declared: str = "application/pdf",
    chunk: int = 1024,
) -> Any:
    """Declare, send in chunks and complete an upload; returns the asset."""
    service = world.service
    up = service.begin_upload(
        who,
        entry_id,
        kind=kind,
        name=name,
        declared_type=declared,
        size=len(data),  # type: ignore[arg-type]
    )
    for offset in range(0, len(data), chunk):
        service.append_chunk(who, up.id, offset, data[offset : offset + chunk])
    return service.complete_upload(who, up.id)
