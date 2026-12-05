"""Builders for the gateway adapter tests: a simulated gateway behind a resolver and factory
that record how it was reached, a marker token as the connection's credential."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from cyberrange.access import MatrixContext
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.access_gateway import (
    SimulatedGateway,
    WireGuardGatewayAdapter,
    gateway_manifest,
)
from cyberrange.adapters import AdapterRequest, ConnectionRef, ProbeTarget, WorkloadContext
from cyberrange.adapters.mock import MockProvider
from cyberrange.adapters.testing import RES_A, RES_B, SITE, approve, make_context, req
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
)

MARKER = "hunter2-MARKER-9f3a"
POOL = "10.250.0.0/28"
CONNECTION_ID = "con_000001"
REF = ConnectionRef(connection_id=CONNECTION_ID, connection_type="vpn_gateway")


def matrix_for(ctx: WorkloadContext) -> MatrixContext:
    return MatrixContext.from_scope(sample_scope(ctx.reservation_id))


def target_for(ref: ConnectionRef, *, pool: str | None = POOL) -> ProbeTarget:
    settings: dict[str, str | int | bool] = {"interface": "wg0"}
    if pool is not None:
        settings["client_pool"] = pool
    return ProbeTarget(
        ref=ref,
        endpoint="gw.lab.invalid:8443",
        settings=settings,
        credential=lambda: MARKER,
    )


@dataclass
class Rig:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    provider: MockProvider
    keys: FakeKeyProvider
    gateway: SimulatedGateway
    adapter: WireGuardGatewayAdapter
    resolved: list[tuple[str, str, bool]] = field(default_factory=list)
    """``(connection id, tenant, new_launch)`` of every connection resolution."""
    built: list[str] = field(default_factory=list)
    """Connection IDs a gateway client was built for."""

    def ctx(
        self, reservation_id: str = RES_A, correlation: str = "cor_000001", **overrides: Any
    ) -> WorkloadContext:
        data: dict[str, Any] = {"connections": {"vpn_gateway": REF}}
        data.update(overrides)
        return make_context(self.clock, reservation_id, correlation, **data)

    def peers(self) -> dict[str, Any]:
        return {p.public_key: p for p in self.gateway.snapshot()}


def build(*, pool: str | None = POOL) -> Rig:
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    provider = MockProvider(site=SITE, ids=ids)
    keys = FakeKeyProvider()
    gateway = SimulatedGateway(clock=clock)
    rig: Rig

    def targets(ref: ConnectionRef, tenant: str, new_launch: bool) -> ProbeTarget:
        rig.resolved.append((ref.connection_id, tenant, new_launch))
        return target_for(ref, pool=pool)

    def clients(target: ProbeTarget) -> SimulatedGateway:
        rig.built.append(target.ref.connection_id)
        return gateway

    adapter = WireGuardGatewayAdapter(
        provider=provider,
        manifest=approve(gateway_manifest(), clock, ids),
        clock=clock,
        ids=ids,
        audit=audit,
        keys=keys,
        matrix_context=matrix_for,
        targets=targets,
        clients=clients,
        health_gateway=gateway,
        management_prefixes=("10.99.0.0/24",),
        tenant_prefixes={"tenant-a": ("10.20.0.0/16",), "tenant-b": ("10.30.0.0/16",)},
    )
    rig = Rig(clock, ids, audit, provider, keys, gateway, adapter)
    return rig


def expires(hours: float = 2) -> str:
    return (DEFAULT_EPOCH + timedelta(hours=hours)).isoformat()


def grant_request(
    name: str = "alice",
    routes: tuple[str, ...] = ("10.20.1.10/32", "10.20.2.0/24"),
    key: str | None = None,
    **extra: Any,
) -> AdapterRequest:
    return req(
        "access.grant.issue",
        key or f"g.{name}",
        name,
        principal=name,
        routes=list(routes),
        expires_at=expires(),
        protocol="wireguard",
        bandwidth_mbps=20,
        **extra,
    )


__all__ = ["MARKER", "POOL", "REF", "RES_A", "RES_B", "Rig", "build", "grant_request", "req"]
