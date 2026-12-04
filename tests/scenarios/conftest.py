"""Fixtures for the scenario service: one world, parametrised over in-memory and sqlite stores
for both the scenario store and the T04 revision store."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    DefinitionStatus,
    FixedClock,
    NodeDefinition,
    RecordingAuditSink,
    SequentialIdFactory,
    StaticDefinitionLookup,
    Topology,
)
from cyberrange.scenarios import (
    Caller,
    InMemoryScenarioStore,
    InstanceRef,
    ScenarioService,
    ScenarioStore,
    SqliteScenarioStore,
)
from cyberrange.topology import (
    VALIDATION_BUDGET,
    InMemoryRevisionStore,
    RevisionService,
    RevisionStore,
    SqliteRevisionStore,
    StaticApprovalLookup,
)

TENANT = "acme"
OTHER = "globex"
MARKER = "hunter2-MARKER-9f3a"

ALICE = Caller("alice", TENANT)
BOB = Caller("bob", TENANT)
CAROL = Caller("carol", TENANT)
ADMIN = Caller("root", TENANT, administrator=True)
ZED = Caller("zed", OTHER)
ZED_ADMIN = Caller("zadmin", OTHER, administrator=True)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "hostname": {"type": "string", "format": "hostname", "maxLength": 20},
        "mtu": {"type": "integer", "minimum": 576, "maximum": 9216, "default": 1500},
        "admin_password": {"type": "string"},
    },
    "additionalProperties": False,
}

PORTS = [{"id": "mgmt", "type": "management"}, {"id": "eth0", "type": "data"}]


def definition(status: DefinitionStatus = DefinitionStatus.APPROVED, **over: Any) -> NodeDefinition:
    data: dict[str, Any] = {
        "id": "acme-router",
        "version": "1.0.0",
        "display_name": "Acme router",
        "category": "network",
        "kind": "router",
        "ports": PORTS,
        "parameter_schema": SCHEMA,
        "engine": {
            "name": "simulated",
            "entry_point": "iac/main.yaml",
            "inputs": ["hostname", "mtu"],
            "outputs": ["management_address"],
        },
        "status": status,
    }
    data.update(over)
    return NodeDefinition.parse(data)


DEFINITION = definition()


def node(node_id: str = "r1", *, pinned: bool = True, **over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": node_id,
        "type": "router",
        "role": "forwarding",
        "ports": PORTS,
        "config": {"hostname": node_id},
    }
    if pinned:
        data["definition"] = DEFINITION.pin().to_data()
    data.update(over)
    return data


def document(
    *nodes: dict[str, Any], name: str = "Lab", tenant: str | None = None, **over: Any
) -> dict[str, Any]:
    doc: dict[str, Any] = {"name": name, "nodes": list(nodes) or [node()]}
    if tenant is not None:
        doc["tenant"] = tenant
    doc.update(over)
    return doc


def unknown_pin_document() -> dict[str, Any]:
    """A node pinning a definition nobody registered: an error diagnostic."""
    pin = {"id": "ghost", "version": "1.0.0", "digest": "sha256:" + "0" * 64}
    return document(node("g1", definition=pin))


class FakeInstances:
    """Stub InstanceLookup (T53 is not merged): instances set by the test."""

    def __init__(self) -> None:
        self.by_scenario: dict[str, list[InstanceRef]] = {}

    def unarchived(self, scenario_id: str, *, tenant: str) -> tuple[InstanceRef, ...]:
        return tuple(r for r in self.by_scenario.get(scenario_id, ()) if r.state != "archived")


class Members:
    def __init__(self, *members: str) -> None:
        self.members = {(m, TENANT) for m in members}

    def is_member(self, user_id: str, tenant: str) -> bool:
        return (user_id, tenant) in self.members


@dataclass
class World:
    service: ScenarioService
    store: ScenarioStore
    revisions: RevisionService
    revision_store: RevisionStore
    audit: RecordingAuditSink
    clock: FixedClock
    instances: FakeInstances
    ids: SequentialIdFactory
    extra: dict[str, Any] = field(default_factory=dict)

    def actions(self, scenario_id: str | None = None) -> list[str]:
        return [
            e.action
            for e in self.audit.events
            if e.action.startswith("scenario.")
            and (scenario_id is None or e.subject_id == scenario_id)
        ]

    def create(self, caller: Caller = ALICE, title: str = "Lab", **over: Any):
        doc = over.pop("document", None) or document()
        return self.service.create_from_document(caller, title=title, document=doc, **over)

    def approved(self, caller: Caller = ALICE, **over: Any):
        """A scenario taken to approved (submitted by ``caller``, approved by the admin)."""
        scenario = self.create(caller, **over)
        self.service.submit(caller, scenario.id)
        return self.service.approve(ADMIN, scenario.id)


def build(
    tmp_path: Path, kind: str, *, definitions: Any | None = None, **service_kwargs: Any
) -> World:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    revision_store: RevisionStore = (
        InMemoryRevisionStore() if kind == "memory" else SqliteRevisionStore(tmp_path / "rev.db")
    )
    store: ScenarioStore = (
        InMemoryScenarioStore() if kind == "memory" else SqliteScenarioStore(tmp_path / "scn.db")
    )
    lookup = definitions or StaticDefinitionLookup([DEFINITION])
    budget = service_kwargs.get("validation_budget", VALIDATION_BUDGET)
    revisions = RevisionService(
        store=revision_store,
        approvals=StaticApprovalLookup(),
        clock=clock,
        ids=ids,
        audit=audit,
        definitions=lookup,
        validation_budget=budget,
    )
    instances = FakeInstances()
    service = ScenarioService(
        store=store,
        revisions=revisions,
        clock=clock,
        ids=ids,
        audit=audit,
        instances=instances,
        definitions=lookup,
        **service_kwargs,
    )
    return World(service, store, revisions, revision_store, audit, clock, instances, ids)


@pytest.fixture(params=["memory", "sqlite"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[World]:
    built = build(tmp_path, request.param)
    yield built
    for closer in (built.store, built.revision_store):
        close = getattr(closer, "close", None)
        if close:
            close()


def topology_of(doc: dict[str, Any], tenant: str = TENANT) -> Topology:
    return Topology.parse({**doc, "tenant": tenant})


class LiveLookup:
    """A definition lookup the test can change between calls (a definition deprecated or
    withdrawn after a scenario was drafted)."""

    def __init__(self, inner: StaticDefinitionLookup) -> None:
        self.inner = inner

    def resolve(self, pin: Any) -> Any:
        return self.inner.resolve(pin)


LAYOUT: dict[str, Any] = {
    "nodes": {"r1": {"x": 10.0, "y": 20.0}},
    "notes": [{"id": "n1", "text": "entry router", "x": 1.0, "y": 2.0}],
    "view": {"zoom": 1.5},
}


def share(world: World, scenario: Any, right: Any, caller: Caller = ALICE) -> Any:
    """Share a scenario with the whole tenant at ``right`` (a version bump for the scenario)."""
    from cyberrange.scenarios import Audience, Sharing

    return world.service.set_sharing(
        caller, scenario.id, Sharing(audience=Audience.TENANT, right=right)
    )
