from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from cyberrange.access import (
    AccessPolicy,
    AccessService,
    AccessStore,
    DnsMode,
    DnsPolicy,
    GatewaySettings,
    InMemoryTunnelBackend,
    MatrixContext,
    NatDesign,
    ReservationAccessScope,
    RouteEntry,
    RouteMatrix,
    SiteToSiteService,
)
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
    TimeWindow,
    TransportProtocol,
    VpnProtocol,
)

GATEWAY = GatewaySettings(
    endpoint="vpn.lab.example:51820",
    server_public_key="FAKE-SERVER-PUBLIC-KEY",
    ca_ref="secret://fake/ca",
    tls_crypt_ref="secret://fake/tls-crypt",
)


@dataclass
class World:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    keys: FakeKeyProvider
    store: AccessStore
    access: AccessService
    backend: InMemoryTunnelBackend
    s2s: SiteToSiteService
    scope: ReservationAccessScope
    log: list[str]


def good_matrix(**changes: object) -> RouteMatrix:
    data: dict[str, object] = {
        "poc_id": "poc_000001",
        "tenant": "tenant-a",
        "protocol": VpnProtocol.WIREGUARD,
        "entries": (
            RouteEntry(
                source_prefix="198.51.100.0/28",
                destination_prefix="10.20.5.0/28",
                protocol=TransportProtocol.TCP,
                ports=(443,),
                bandwidth_mbps=50,
                rate_limit_pps=10_000,
            ),
        ),
        "dns": DnsPolicy(mode=DnsMode.NONE),
        "mtu": 1380,
        "owner": "range-team",
        "remote_owner": "partner-team",
        "window": TimeWindow(
            start=DEFAULT_EPOCH + timedelta(minutes=10), end=DEFAULT_EPOCH + timedelta(hours=3)
        ),
        "expires_at": DEFAULT_EPOCH + timedelta(hours=3),
        "stop_authority": ("poc-owner",),
    }
    data.update(changes)
    return RouteMatrix(**data)  # type: ignore[arg-type]


def matrix_context() -> MatrixContext:
    return MatrixContext.from_scope(sample_scope())


POLICY = AccessPolicy()
__all__ = ["GATEWAY", "POLICY", "NatDesign", "World", "good_matrix", "matrix_context"]
