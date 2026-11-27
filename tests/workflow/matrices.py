"""A valid route matrix aligned to the workflow world's reservation window."""

from __future__ import annotations

from datetime import timedelta

from cyberrange.access import DnsMode, DnsPolicy, RouteEntry, RouteMatrix
from cyberrange.domain import TimeWindow, TransportProtocol, VpnProtocol

from .world import BASE


def matrix_for_window(**changes: object) -> RouteMatrix:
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
        "window": TimeWindow(start=BASE + timedelta(minutes=10), end=BASE + timedelta(hours=3)),
        "expires_at": BASE + timedelta(hours=3),
        "stop_authority": ("poc-owner",),
    }
    data.update(changes)
    return RouteMatrix(**data)  # type: ignore[arg-type]
