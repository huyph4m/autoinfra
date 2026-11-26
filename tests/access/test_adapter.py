"""The access-family adapter passes the T06 conformance suite and enforces policy."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.access import MatrixContext, SimulatedAccessAdapter, access_manifest
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.adapters import AdapterRequest, ReceiptStatus, WorkloadContext
from cyberrange.adapters.conformance import CONFORMANCE_CHECKS, ConformanceSubject, run_check
from cyberrange.adapters.mock import FaultMode, MockProvider
from cyberrange.adapters.model import HealthStatus
from cyberrange.adapters.testing import RES_A, RES_B, SITE, approve, make_context, req
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
)

from .world import good_matrix


def _matrix_for(ctx: WorkloadContext) -> MatrixContext:
    return MatrixContext.from_scope(sample_scope(ctx.reservation_id))


def build(**extra: Any):  # type: ignore[no-untyped-def]
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    provider = MockProvider(site=SITE, ids=ids)
    keys = FakeKeyProvider()
    adapter = SimulatedAccessAdapter(
        provider=provider,
        manifest=approve(access_manifest(), clock, ids),
        clock=clock,
        ids=ids,
        audit=audit,
        keys=keys,
        matrix_context=_matrix_for,
        management_prefixes=("10.99.0.0/24",),
        tenant_prefixes={"tenant-a": ("10.20.0.0/16",), "tenant-b": ("10.30.0.0/16",)},
        **extra,
    )
    return clock, provider, keys, adapter


def _n(ctx: WorkloadContext) -> int:
    return int(ctx.reservation_id.split("_")[1])


def scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    n = _n(ctx)
    expires = (DEFAULT_EPOCH + timedelta(hours=2)).isoformat()
    matrix = good_matrix(poc_id=f"poc_{n:06d}").to_data()
    return (
        req(
            "access.grant.issue",
            "a.alice",
            "alice",
            principal="alice",
            routes=["10.20.1.10/32", "10.20.2.0/24"],
            expires_at=expires,
            protocol="wireguard",
            dns=["10.20.1.53"],
            bandwidth_mbps=20,
        ),
        req(
            "access.grant.issue",
            "a.bob",
            "bob",
            principal="bob",
            routes=["10.20.1.10/32"],
            expires_at=expires,
            protocol="openvpn",
        ),
        req("access.route.assign", "a.r1", "alice:jump", grant="alice", prefix="10.20.1.10/32"),
        req(
            "access.tunnel.create",
            "a.tun",
            "poc",
            route_matrix=matrix,
            expires_at=matrix["expires_at"],
        ),
        req("access.route.assign", "a.r2", "poc:dst", grant="poc", prefix="10.20.5.0/28"),
        req(
            "access.dns.publish", "a.dns", "jump-dns", record="jump.lab.test", address="10.20.1.10"
        ),
    )


def subject() -> ConformanceSubject:
    clock, provider, _keys, adapter = build()
    return ConformanceSubject(
        adapter=adapter,
        clock=clock,
        context=make_context(clock, RES_A, "cor_000001"),
        other_context=make_context(clock, RES_B, "cor_000002"),
        scenario=scenario,
        inventory=provider.inventory,
        seed_unowned=lambda: provider.add(kind="tunnel", name="site-spare-tunnel", running=True),
        inject_timeout=lambda op: provider.faults.inject(FaultMode.TIMEOUT, operation=op),
        make_unhealthy=lambda: provider.set_health("gateway_api", HealthStatus.UNHEALTHY),
    )


@pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
def test_access_adapter_conforms(check: str) -> None:
    run_check(check, subject)


def _run_all(adapter: SimulatedAccessAdapter, ctx: WorkloadContext) -> None:
    for request in scenario(ctx):
        adapter.execute(ctx, request).raise_for_status()


def test_adapter_rejects_forbidden_routes_without_issuing_keys() -> None:
    clock, provider, keys, adapter = build()
    ctx = make_context(clock)
    expires = (DEFAULT_EPOCH + timedelta(hours=1)).isoformat()
    for n, route in enumerate(["0.0.0.0/0", "10.99.0.5/32", "10.30.1.1/32", "10.20.0.0/16"]):
        receipt = adapter.execute(
            ctx,
            req(
                "access.grant.issue",
                f"k{n}",
                "alice",
                principal="alice",
                routes=[route],
                expires_at=expires,
            ),
        )
        assert receipt.status is ReceiptStatus.REJECTED
        assert receipt.error_code == "route_policy_violation"
    assert keys.calls == [] and provider.inventory(RES_A) == ()


def test_adapter_one_grant_per_identity_and_no_shared_refs() -> None:
    clock, provider, keys, adapter = build()
    ctx = make_context(clock)
    _run_all(adapter, ctx)
    again = adapter.execute(
        ctx,
        req(
            "access.grant.issue",
            "other-key",
            "alice",
            principal="alice",
            routes=["10.20.1.10/32"],
            expires_at=(DEFAULT_EPOCH + timedelta(hours=1)).isoformat(),
        ),
    )
    assert again.error_code == "resource_conflict" and keys.calls.count("keys.issue") == 3
    refs = [r.attributes["key_ref"] for r in provider.inventory(RES_A) if "key_ref" in r.attributes]
    assert len(refs) == len(set(refs)) == 3


def test_adapter_rejects_unacceptable_tunnel_matrix() -> None:
    clock, _provider, keys, adapter = build()
    ctx = make_context(clock)
    bad = good_matrix(stop_authority=()).to_data()
    receipt = adapter.execute(
        ctx, req("access.tunnel.create", "t", "poc", route_matrix=bad, expires_at=bad["expires_at"])
    )
    assert receipt.error_code == "route_matrix_invalid" and keys.calls == []


def test_adapter_route_must_be_an_approved_prefix() -> None:
    clock, _provider, _keys, adapter = build()
    ctx = make_context(clock)
    _run_all(adapter, ctx)
    receipt = adapter.execute(
        ctx, req("access.route.assign", "x", "alice:other", grant="alice", prefix="10.20.7.0/24")
    )
    assert receipt.error_code == "route_policy_violation"


def test_adapter_cleanup_withdraws_routes_before_revoking_credentials() -> None:
    clock, provider, keys, adapter = build()
    ctx = make_context(clock)
    _run_all(adapter, ctx)
    keys.calls.clear()
    cleanup = adapter.cleanup(ctx, "clean-1")
    assert cleanup.ok and provider.inventory(RES_A) == ()
    kinds = [r.kind for r in cleanup.resources_released]
    assert kinds.index("route") < kinds.index("grant") and kinds.index("grant") < kinds.index(
        "tunnel"
    )
    first_revoke = next(i for i, c in enumerate(keys.calls) if c.startswith("keys.revoke"))
    assert first_revoke < next(i for i, c in enumerate(keys.calls) if c.startswith("keys.destroy"))
    assert all(not keys.exists(f"fake-key-{i:04d}") for i in range(1, 4))


def test_adapter_stop_disables_peers_and_keeps_everything() -> None:
    clock, provider, _keys, adapter = build()
    ctx = make_context(clock)
    _run_all(adapter, ctx)
    held = provider.inventory(RES_A)
    assert adapter.stop(ctx, "stop-1").ok
    after = provider.inventory(RES_A)
    assert len(after) == len(held) and not any(r.running for r in after)


def test_adapter_refuses_user_routes_outside_the_range_space() -> None:
    clock, provider, keys, adapter = build()
    ctx = make_context(clock)
    expires = (DEFAULT_EPOCH + timedelta(hours=1)).isoformat()
    for n, route in enumerate(["8.8.8.8/32", "1.2.3.0/24"]):
        receipt = adapter.execute(
            ctx,
            req(
                "access.grant.issue",
                f"pub{n}",
                "alice",
                principal="alice",
                routes=[route],
                expires_at=expires,
            ),
        )
        assert receipt.status is ReceiptStatus.REJECTED
        assert receipt.error_code == "route_policy_violation"
    assert keys.calls == [] and provider.inventory(RES_A) == ()
