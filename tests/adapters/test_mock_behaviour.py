"""Mock provider behaviour other tasks rely on: snapshots, network rules, physical lab,
telemetry artifacts, observation, audit, determinism."""

from __future__ import annotations

from cyberrange.adapters import ErrorCode, HealthStatus, ReceiptStatus
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.testing import SITE, Env, approve, compute_scenario, make_context
from cyberrange.domain import (
    AuditOutcome,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
)


def test_snapshot_then_revert_restores_state(env: Env) -> None:
    c = env.site.compute
    c.clone_vm(env.ctx_a, "k1", "web", template="t", cpu=2).raise_for_status()
    c.power_on(env.ctx_a, "k2", "web").raise_for_status()
    c.snapshot(env.ctx_a, "k3", "web", snapshot="base").raise_for_status()
    recorded = env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",))
    c.configure(env.ctx_a, "k4", "web", cpu=8, settings={"x": 1}).raise_for_status()
    c.power_off(env.ctx_a, "k5", "web").raise_for_status()
    reverted = c.revert(env.ctx_a, "k6", "web", snapshot="base")
    assert reverted.ok
    now = env.provider.by_name(env.ctx_a.reservation_id, "web", ("vm",))
    assert now is not None and recorded is not None
    assert now.attributes["cpu"] == 2 and "settings" not in now.attributes
    assert now.running is True
    missing = c.revert(env.ctx_a, "k7", "web", snapshot="nope")
    assert missing.error_code == ErrorCode.RESOURCE_NOT_FOUND


def test_network_rules(env: Env) -> None:
    n = env.site.network
    assert n.create_segment(env.ctx_a, "s1", "lan", vlan=200).ok
    clash = n.create_segment(env.ctx_b, "s1", "lan", vlan=200)
    assert clash.error_code == ErrorCode.RESOURCE_CONFLICT
    default = n.call(
        env.ctx_a, "network.route.add", "r", target="r", segment="lan", destination="0.0.0.0/0"
    )
    assert default.error_code == "default_route_forbidden"
    assert n.manifest.declares_error(default.error_code)
    allow = n.call(
        env.ctx_a,
        "network.acl.apply",
        "a",
        target="a",
        segment="lan",
        rules=[],
        default_action="allow",
    )
    assert allow.error_code == "acl_default_allow_forbidden"
    # Binding a workload of another reservation is impossible: names resolve per reservation.
    env.site.compute.clone_vm(env.ctx_b, "v", "web", template="t").raise_for_status()
    cross = n.bind_port(env.ctx_a, "b", "web:eth0", workload="web", port="eth0", segment="lan")
    assert cross.error_code == ErrorCode.RESOURCE_NOT_FOUND
    bad_vlan = n.create_segment(env.ctx_a, "s2", "x", vlan=5000)
    assert bad_vlan.error_code == ErrorCode.INVALID_PARAMETERS


def test_physical_lab(env: Env) -> None:
    p = env.site.physical
    assert p.call(env.ctx_a, "physical.device.reserve", "r", target="dut-1").ok
    taken = p.call(env.ctx_b, "physical.device.reserve", "r", target="dut-1")
    assert taken.error_code == ErrorCode.RESOURCE_IN_USE
    unknown = p.call(env.ctx_a, "physical.device.reserve", "u", target="dut-404")
    assert unknown.error_code == ErrorCode.RESOURCE_NOT_FOUND
    wrong = p.call(
        env.ctx_a,
        "physical.cabling.validate",
        "c",
        expected=[{"device": "dut-1", "interface": "eth1", "peer": "sw-9:9"}],
    )
    assert wrong.status is ReceiptStatus.REJECTED and wrong.error_code == "cabling_mismatch"
    not_mine = p.call(
        env.ctx_a,
        "physical.cabling.validate",
        "c2",
        expected=[{"device": "dut-2", "interface": "eth1", "peer": "sw-2:1"}],
    )
    assert not_mine.error_code == ErrorCode.OUTSIDE_CONTEXT
    released = p.call(env.ctx_a, "physical.device.release", "rel", target="dut-1")
    assert [r.kind for r in released.resources_released] == ["device_lease"]
    assert len(env.provider.inventory(kinds=("device",))) == 3


def test_telemetry_artifacts_are_deterministic_references() -> None:
    def run() -> list:  # type: ignore[type-arg]
        clock, ids = FixedClock(), SequentialIdFactory()
        provider = MockProvider(site=SITE, ids=ids)
        site = build_mock_adapters(
            provider,
            clock=clock,
            ids=ids,
            audit=RecordingAuditSink(),
            approve=lambda m: approve(m, clock, ids),
        )
        ctx = make_context(clock)
        t = site.telemetry
        t.call(ctx, "telemetry.collector.attach", "a", target="col").raise_for_status()
        t.call(
            ctx, "telemetry.source.configure", "s", target="pcap", collector="col", kind="pcap"
        ).raise_for_status()
        t.call(ctx, "telemetry.collection.start", "st", target="col").raise_for_status()
        exported = t.export_artifacts(ctx, "x")
        detached = t.call(ctx, "telemetry.collector.detach", "d", target="col")
        assert detached.artifacts == exported.artifacts  # exported before removal
        assert provider.inventory(ctx.reservation_id) == ()
        return [a.to_data() for a in exported.artifacts]

    first = run()
    assert first == run()
    assert first[0]["kind"] == "pcap" and first[0]["locator"].startswith("mock://")


def test_observe_reports_health_progress_limits(env: Env) -> None:
    c = env.site.compute
    for request in compute_scenario(env.ctx_a):
        c.execute(env.ctx_a, request).raise_for_status()
    env.provider.set_health("provider_api", HealthStatus.DEGRADED)
    obs = c.observe(env.ctx_a, "o").observation
    assert obs is not None
    assert obs.health.status is HealthStatus.DEGRADED
    assert {p.target for p in obs.progress} >= {"web", "db", "app"}
    vm_limit = next(v for v in obs.limits.values if v.name == "vm")
    assert vm_limit.used == 2 and vm_limit.limit == 256
    too_big = c.validate_placement(env.ctx_a, "p", {"vm": 1000})
    assert too_big.error_code == ErrorCode.PLACEMENT_REJECTED
    assert c.validate_placement(env.ctx_a, "p2", {"vm": 3}).ok
    unknown = c.validate_placement(env.ctx_a, "p3", {"gpu": 1})
    assert unknown.error_code == ErrorCode.PLACEMENT_REJECTED


def test_state_changes_are_audited_with_correlation(env: Env) -> None:
    c = env.site.compute
    ok = c.clone_vm(env.ctx_a, "k", "web", template="t")
    c.observe(env.ctx_a, "o")  # reads are not audited
    bad = c.call(env.ctx_a, "compute.vm.teleport", "z", target="web")
    events = env.audit.find(action="adapter.call")
    assert [e.subject_id for e in events] == [ok.id, bad.id]
    assert all(e.correlation_id == env.ctx_a.correlation_id for e in events)
    assert all(e.tenant == env.ctx_a.tenant for e in events)
    assert events[0].details["operation"] == "compute.vm.clone"
    assert events[1].outcome is AuditOutcome.DENIED


def test_capacity_is_enforced(env: Env) -> None:
    m = env.site.compute.manifest
    tool = m.tool.evolve(capacity={"vm": 1})
    small = approve(m.evolve(tool=tool).sealed(), env.clock, env.ids)
    from cyberrange.adapters.mock import MockComputeAdapter

    c = MockComputeAdapter(
        provider=env.provider, manifest=small, clock=env.clock, ids=env.ids, audit=env.audit
    )
    assert c.clone_vm(env.ctx_a, "1", "a", template="t").ok
    assert c.clone_vm(env.ctx_a, "2", "b", template="t").error_code == ErrorCode.CAPACITY_EXCEEDED


def test_raise_for_status(env: Env) -> None:
    bad = env.site.compute.power_on(env.ctx_a, "k", "ghost")
    try:
        bad.raise_for_status()
    except Exception as exc:
        assert getattr(exc, "code", None) == ErrorCode.RESOURCE_NOT_FOUND
    else:
        raise AssertionError("expected an error")
