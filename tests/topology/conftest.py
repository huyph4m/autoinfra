from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import FixedClock, RecordingAuditSink, SequentialIdFactory, Topology
from cyberrange.topology import (
    InMemoryRevisionStore,
    RevisionService,
    RevisionStore,
    SqliteRevisionStore,
    StaticApprovalLookup,
    ValidationReport,
    validate_topology,
)

# generator -> (inline) IPS -> segment -> web; the segment is mirrored to an IDS, the IPS
# exports telemetry to a collector over the evidence plane and is managed out of band.
BASE: dict[str, Any] = {
    "name": "Inline IPS",
    "tenant": "tenant-a",
    "nodes": [
        {
            "id": "gen",
            "type": "traffic_source",
            "role": "generator",
            "ports": [{"id": "p0", "speed_mbps": 10000}],
        },
        {
            "id": "ips",
            "type": "security_appliance",
            "role": "inline_dut",
            "control_class": "ips",
            "image": {"name": "vendor-ips", "version": "9.1", "kind": "firmware"},
            "ports": [
                {"id": "in"},
                {"id": "out"},
                {"id": "mgmt", "type": "management"},
                {"id": "tel", "type": "telemetry"},
            ],
        },
        {
            "id": "seg",
            "type": "network",
            "role": "forwarding",
            "ports": [{"id": "a"}, {"id": "b"}, {"id": "span", "type": "mirror"}],
        },
        {
            "id": "web",
            "type": "target_workload",
            "role": "application",
            "component": "nginx-target",
            "range_owned": True,
            "ports": [{"id": "eth0", "address": "10.0.2.10/24"}],
        },
        {
            "id": "ids",
            "type": "sensor",
            "role": "passive_sensor",
            "control_class": "ids",
            "image": {"name": "suricata", "version": "7.0"},
            "ports": [{"id": "mon0", "type": "mirror"}],
        },
        {
            "id": "collector",
            "type": "collector",
            "role": "collector",
            "ports": [{"id": "t0", "type": "telemetry"}],
        },
        {
            "id": "oob",
            "type": "switch",
            "role": "forwarding",
            "plane": "management",
            "ports": [{"id": "m1", "type": "management"}],
        },
    ],
    "links": [
        {"id": "l-gen-ips", "type": "inline_forwarding", "endpoints": ["gen:p0", "ips:in"]},
        {"id": "l-ips-seg", "type": "inline_forwarding", "endpoints": ["ips:out", "seg:a"]},
        {
            "id": "l-seg-web",
            "type": "l2_segment",
            "endpoints": ["seg:b", "web:eth0"],
            "subnet": "10.0.2.0/24",
        },
        {"id": "l-tap", "type": "tap_mirror", "endpoints": ["seg:span", "ids:mon0"]},
        {
            "id": "l-tel",
            "type": "routed",
            "plane": "evidence",
            "endpoints": ["ips:tel", "collector:t0"],
        },
        {"id": "l-mgmt", "type": "oob_management", "endpoints": ["ips:mgmt", "oob:m1"]},
    ],
    "expected_flows": [
        {
            "id": "biz",
            "source_role": "generator",
            "target_role": "application",
            "required_inspection": "ips",
            "protocol": "tcp",
            "ports": [443],
        }
    ],
}

APPROVALS = StaticApprovalLookup(
    components=["nginx-target"],
    images=[("vendor-ips", "9.1"), ("suricata", "7.0")],
)


def base_data() -> dict[str, Any]:
    return copy.deepcopy(BASE)


def node(data: dict[str, Any], node_id: str) -> dict[str, Any]:
    return next(n for n in data["nodes"] if n["id"] == node_id)


def drop_link(data: dict[str, Any], link_id: str) -> dict[str, Any]:
    data["links"] = [link for link in data["links"] if link["id"] != link_id]
    return data


def report_for(data: dict[str, Any], approvals: Any = APPROVALS) -> ValidationReport:
    return validate_topology(Topology.parse(data), approvals)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def ids() -> SequentialIdFactory:
    return SequentialIdFactory()


@pytest.fixture
def audit() -> RecordingAuditSink:
    return RecordingAuditSink()


@pytest.fixture(params=["memory", "sqlite"])
def store_factory(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[Callable[[], RevisionStore]]:
    opened: list[SqliteRevisionStore] = []

    def make() -> RevisionStore:
        if request.param == "memory":
            if not hasattr(make, "memory"):
                make.memory = InMemoryRevisionStore()  # type: ignore[attr-defined]
            return make.memory  # type: ignore[attr-defined]
        store = SqliteRevisionStore(tmp_path / "revisions.db")
        opened.append(store)
        return store

    make.kind = request.param  # type: ignore[attr-defined]
    yield make
    for store in opened:
        store.close()


@pytest.fixture
def service_factory(
    store_factory: Callable[[], RevisionStore],
    clock: FixedClock,
    ids: SequentialIdFactory,
    audit: RecordingAuditSink,
) -> Callable[..., RevisionService]:
    def make(approvals: Any = APPROVALS) -> RevisionService:
        return RevisionService(
            store=store_factory(), approvals=approvals, clock=clock, ids=ids, audit=audit
        )

    return make
