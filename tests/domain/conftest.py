from __future__ import annotations

import copy
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    IdFactory,
    IdPrefix,
    RunManifest,
    SequentialIdFactory,
)

HASH_A = "sha256:" + "a" * 64
HASH_B = "sha256:" + "b" * 64
HASH_C = "sha256:" + "c" * 64

TOPOLOGY_DATA: dict[str, Any] = {
    "name": "Inline IPS",
    "tenant": "tenant-a",
    "description": "generator -> IPS -> web, with a tap to an IDS and a collector",
    "nodes": [
        {
            "id": "gen",
            "type": "traffic_source",
            "role": "generator",
            "ports": [{"id": "p0", "speed_mbps": 10000}],
            "placement": {"physical": True, "device": "trex-01", "adapter_family": "physical_lab"},
        },
        {
            "id": "ips",
            "type": "security_appliance",
            "role": "inline_dut",
            "control_class": "ips",
            "image": {"name": "vendor-ips", "version": "9.1", "kind": "firmware"},
            "ports": [
                {"id": "Ethernet1/1"},
                {"id": "Ethernet1/2"},
                {"id": "mgmt", "type": "management"},
            ],
        },
        {
            "id": "web",
            "type": "target_workload",
            "role": "application",
            "range_owned": True,
            "os": "linux",
            "component": "nginx-target",
            "ports": [{"id": "eth0", "address": "10.0.2.10/24"}, {"id": "span"}],
            "config": {
                "listen_port": 443,
                "tls": True,
                "admin_password": {"ref": "secret://tenant-a/web/admin"},
                "server_names": ["web.range.local", "www.range.local"],
            },
            "health_checks": [{"name": "https", "kind": "tcp", "port": 443}],
        },
        {
            "id": "ids",
            "type": "sensor",
            "role": "passive_sensor",
            "control_class": "ids",
            "ports": [{"id": "mon0", "type": "mirror"}],
        },
        {"id": "collector", "type": "collector", "role": "collector", "ports": []},
        {"id": "oob", "type": "switch", "role": "forwarding", "ports": [{"id": "m1"}]},
    ],
    "links": [
        {
            "id": "l-gen-ips",
            "type": "inline_forwarding",
            "endpoints": ["gen:p0", "ips:Ethernet1/1"],
        },
        {
            "id": "l-ips-web",
            "type": "inline_forwarding",
            "endpoints": [{"node": "ips", "port": "Ethernet1/2"}, "web:eth0"],
            "subnet": "10.0.2.0/24",
            "bandwidth_mbps": 10000,
            "inspection_required": True,
        },
        {"id": "l-tap", "type": "tap_mirror", "endpoints": ["web:span", "ids:mon0"]},
        {"id": "l-mgmt", "type": "oob_management", "endpoints": ["ips:mgmt", "oob:m1"]},
    ],
    "variables": {"cohort_size": 4, "duration_minutes": 90, "dut_mode": "routed"},
    "expected_flows": [
        {
            "id": "biz-https",
            "source_role": "generator",
            "target_role": "application",
            "required_inspection": "ips",
            "protocol": "tcp",
            "ports": [443],
        }
    ],
    "egress": {
        "allow": [
            {
                "id": "ntp",
                "destination": "192.0.2.123/32",
                "protocol": "udp",
                "ports": [123],
                "source_node": "web",
                "justification": "range time source",
            }
        ]
    },
    "layout": {
        "nodes": {
            "gen": {"x": 10, "y": 20},
            "ips": {"x": 110, "y": 20, "extra": {"collapsed": False, "size": [120, 60]}},
        },
        "notes": [{"id": "n1", "text": "DUT is routed mode", "x": 50, "y": 80}],
    },
}


@pytest.fixture
def topology_data() -> dict[str, Any]:
    return copy.deepcopy(TOPOLOGY_DATA)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def ids() -> SequentialIdFactory:
    return SequentialIdFactory()


def manifest_data(clock: FixedClock, ids: IdFactory, **overrides: Any) -> dict[str, Any]:
    start = clock.now() + timedelta(hours=1)
    data: dict[str, Any] = {
        "run_id": ids.new_id(IdPrefix.RUN),
        "tenant": "tenant-a",
        "reservation_id": ids.new_id(IdPrefix.RESERVATION),
        "correlation_id": ids.new_id(IdPrefix.CORRELATION),
        "safety_class": "controlled_validation",
        "control_class": "ips",
        "topology": {"id": ids.new_id(IdPrefix.REVISION), "number": 3, "content_hash": HASH_A},
        "test_case": {
            "id": ids.new_id(IdPrefix.TEST_CASE_REVISION),
            "number": 1,
            "content_hash": HASH_B,
        },
        "test_case_variant": "http-baseline",
        "stimulus_plan_hash": HASH_C,
        "targets": ["web"],
        "adapters": [
            {
                "name": "trex",
                "version": "3.04",
                "family": "traffic_attack",
                "manifest_hash": HASH_A,
            },
            {
                "name": "ostinato",
                "version": "1.3",
                "family": "traffic_attack",
                "manifest_hash": HASH_B,
            },
        ],
        "profiles": [{"adapter": "trex", "name": "http-mix", "version": "2"}],
        "seed": 42,
        "parameters": {"rate_scale": 0.5, "streams": [1, 2, 3]},
        "limits": {"max_duration_seconds": 1800, "max_rate_pps": 100000},
        "policy": {"version": "2026.11.1", "content_hash": HASH_C},
        "schedule": {
            "window": {"start": start, "end": start + timedelta(hours=2)},
            "phases": [
                {"phase": "health_check", "duration_seconds": 60},
                {"phase": "baseline", "duration_seconds": 600},
                {"phase": "stimulus", "duration_seconds": 900},
                {"phase": "recovery", "duration_seconds": 300},
                {"phase": "cooldown", "duration_seconds": 300},
            ],
        },
        "created_at": clock.now(),
    }
    data.update(overrides)
    return data


@pytest.fixture
def make_manifest(clock: FixedClock, ids: SequentialIdFactory) -> Callable[..., RunManifest]:
    def make(**overrides: Any) -> RunManifest:
        return RunManifest.parse(manifest_data(clock, ids, **overrides))

    return make


@pytest.fixture
def approve(ids: SequentialIdFactory) -> Callable[..., dict[str, Any]]:
    """Build approval-record data bound to a manifest's content hash."""

    def make(manifest: RunManifest, *, role: str = "test_owner") -> dict[str, Any]:
        return {
            "approval_id": ids.new_id(IdPrefix.APPROVAL),
            "approver": "olga",
            "approver_role": role,
            "decided_at": DEFAULT_EPOCH,
            "subject_hash": manifest.compute_hash(),
        }

    return make
