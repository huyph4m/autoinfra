"""AC2: repeating any lifecycle call with the same key returns the same receipt and
creates nothing new (every operation of every mock adapter)."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.adapters import (
    AdapterRequest,
    ErrorCode,
    InMemoryReceiptStore,
    ReceiptStatus,
    SqliteReceiptStore,
)
from cyberrange.adapters.mock import MockComputeAdapter
from cyberrange.adapters.testing import Env, make_env, req
from cyberrange.domain import AdapterFamily, ConflictError

LIFECYCLE = (
    req("lifecycle.discover", "l.discover"),
    req("lifecycle.validate_placement", "l.place", requirements={}),
    req("lifecycle.observe", "l.observe"),
    req("lifecycle.export_artifacts", "l.export"),
    req("lifecycle.stop", "l.stop", reason="test"),
)

FLOWS: dict[AdapterFamily, tuple[AdapterRequest, ...]] = {
    AdapterFamily.COMPUTE: (
        req("compute.vm.create", "k1", "db", image="pg-16"),
        req("compute.vm.clone", "k2", "web", template="ubuntu", linked=True),
        req("compute.container.create", "k3", "app", image="nginx", host="web"),
        req("compute.workload.configure", "k4", "web", cpu=4, settings={"tz": "UTC"}),
        req(
            "compute.workload.customize_os",
            "k4c",
            "web",
            mode="pre_script",
            definition_id="vm",
            definition_version="1.0.0",
            definition_digest="sha256:" + "0" * 64,
        ),
        req("compute.workload.snapshot", "k5", "web", snapshot="base"),
        req("compute.workload.power_on", "k6", "web"),
        req("compute.workload.power_cycle", "k7", "web"),
        req("compute.workload.suspend", "k8", "web"),
        req("compute.workload.resume", "k8r", "web"),
        req("compute.workload.power_off", "k9", "web"),
        req("compute.workload.revert", "k10", "web", snapshot="base"),
        req("compute.snapshot.delete", "k11", "web", snapshot="base"),
        req("compute.workload.delete", "k12", "app"),
        *LIFECYCLE,
        req("lifecycle.cleanup", "l.cleanup"),
    ),
    AdapterFamily.NETWORK: (
        req("network.segment.create", "k1", "lan", vlan=101, cidr="10.0.1.0/24"),
        req("network.segment.create", "k2", "mon"),
        req("network.port.bind", "k3", "web:eth0", workload="web", port="eth0", segment="lan"),
        req("network.route.add", "k4", "rt", segment="lan", destination="10.0.2.0/24"),
        req("network.acl.apply", "k5", "acl", segment="lan", rules=[{"action": "allow"}]),
        req(
            "network.nat.add",
            "k6",
            "nat",
            segment="lan",
            source="10.0.1.0/24",
            translated="192.0.2.0/24",
        ),
        req(
            "network.mirror.create",
            "k7",
            "tap",
            source_segment="lan",
            destination_workload="web",
            destination_port="eth1",
            mode="promiscuous",
        ),
        req("network.mirror.delete", "k8", "tap"),
        req("network.nat.remove", "k9", "nat"),
        req("network.acl.remove", "k10", "acl"),
        req("network.route.remove", "k11", "rt"),
        req("network.port.unbind", "k12", "web:eth0"),
        req("network.segment.delete", "k13", "mon"),
        *LIFECYCLE,
        req("lifecycle.cleanup", "l.cleanup"),
    ),
    AdapterFamily.PHYSICAL_LAB: (
        req("physical.device.reserve", "k1", "dut-1"),
        req(
            "physical.cabling.validate",
            "k2",
            expected=[{"device": "dut-1", "interface": "eth1", "peer": "sw-1:1"}],
        ),
        req("physical.interface.map", "k3", "m1", device="dut-1", interface="eth1", segment="seg"),
        req("physical.pdu.power_on", "k4", "dut-1"),
        req("physical.pdu.power_cycle", "k5", "dut-1"),
        req("physical.pdu.power_off", "k6", "dut-1"),
        req("physical.interface.unmap", "k7", "m1"),
        req("physical.device.release", "k8", "dut-1"),
        *LIFECYCLE,
        req("lifecycle.cleanup", "l.cleanup"),
    ),
    AdapterFamily.TELEMETRY: (
        req("telemetry.collector.attach", "k1", "col"),
        req(
            "telemetry.source.configure",
            "k2",
            "pcap-lan",
            collector="col",
            kind="pcap",
            segment="seg",
        ),
        req("telemetry.collection.start", "k3", "col"),
        req("telemetry.collection.pause", "k4", "col"),
        req("telemetry.collection.stop", "k5", "col"),
        req("telemetry.artifacts.export", "k6", "col"),
        req("telemetry.source.remove", "k7", "pcap-lan"),
        req("telemetry.collector.detach", "k8", "col"),
        *LIFECYCLE,
        req("lifecycle.cleanup", "l.cleanup"),
    ),
}


def _adapter(env: Env, family: AdapterFamily):  # type: ignore[no-untyped-def]
    return {a.family: a for a in env.site.adapters}[family]


def _prepare(env: Env) -> None:
    env.site.compute.call(env.ctx_a, "compute.vm.clone", "p.web", target="web", template="t")
    env.site.network.call(env.ctx_a, "network.segment.create", "p.seg", target="seg")


@pytest.mark.parametrize("family", list(FLOWS), ids=lambda f: f.value)
def test_every_operation_is_idempotent(family: AdapterFamily) -> None:
    env = make_env()
    adapter = _adapter(env, family)
    if family is not AdapterFamily.COMPUTE:
        _prepare(env)
    seen = set()
    for request in FLOWS[family]:
        first = adapter.execute(env.ctx_a, request)
        assert first.ok, (request.operation, first.error)
        seen.add(request.operation)
        inventory = env.provider.snapshot()
        calls = len(env.provider.calls)
        events = len(env.audit.events)
        env.clock.advance(5)
        again = adapter.execute(env.ctx_a, request)
        assert again == first, request.operation
        assert env.provider.snapshot() == inventory, request.operation
        assert len(env.provider.calls) == calls, "a replay reached the provider"
        assert len(env.audit.events) == events, "a replay is not a new state change"
    assert seen == set(adapter.manifest.operations), "flow must cover every operation"


def test_same_key_different_payload_is_a_conflict(env: Env) -> None:
    first = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="a"))
    before = env.provider.snapshot()
    other = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="b"))
    assert other.status is ReceiptStatus.REJECTED
    assert other.error_code == ErrorCode.IDEMPOTENCY_CONFLICT
    assert env.provider.snapshot() == before
    assert (
        env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="a"))
        == first
    )


def test_keys_are_scoped_per_reservation(env: Env) -> None:
    a = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="t"))
    b = env.site.compute.execute(env.ctx_b, req("compute.vm.clone", "k", "web", template="t"))
    assert a.ok and b.ok
    assert a.resources_created[0].id != b.resources_created[0].id


def test_timeout_is_ignored_by_payload_hash() -> None:
    r1 = req("compute.workload.power_on", "k", "web")
    r2 = r1.evolve(timeout_seconds=30)
    assert r1.payload_hash() == r2.payload_hash()


@pytest.mark.parametrize("kind", ["memory", "sqlite"])
def test_receipt_store_survives_adapter_restart(kind: str, tmp_path: Path) -> None:
    path = str(tmp_path / "receipts.db")

    def store():  # type: ignore[no-untyped-def]
        return InMemoryReceiptStore() if kind == "memory" else SqliteReceiptStore(path)

    shared = store()
    env = make_env(receipts=lambda: shared)
    first = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="t"))
    # A new adapter instance (a restarted worker) on the same provider and store.
    restarted = MockComputeAdapter(
        provider=env.provider,
        manifest=env.site.compute.manifest,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        receipts=shared if kind == "memory" else store(),
    )
    before = env.provider.snapshot()
    again = restarted.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="t"))
    assert again == first
    assert env.provider.snapshot() == before
    assert [
        r.id for r in restarted.receipt_store.receipts(reservation_id=env.ctx_a.reservation_id)
    ] == [first.id]


def test_store_rejects_a_different_receipt_under_the_same_key(env: Env) -> None:
    store = SqliteReceiptStore()
    first = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "web", template="t"))
    store.put(first)
    store.put(first)  # identical: no-op
    with pytest.raises(ConflictError):
        store.put(first.evolve(id="rct_999999"))
    store.close()
