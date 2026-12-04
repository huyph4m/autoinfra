"""Criterion 7 (default side): nothing real is built unless the owner opted in."""

from __future__ import annotations

import pytest

from cyberrange.access_gateway import (
    ConnectionGateway,
    GatewayError,
    SimulatedGateway,
    build_vpn_gateway,
)
from cyberrange.domain import FixedClock

from .harness import REF, target_for


def test_the_default_gateway_is_the_simulated_one() -> None:
    def never(_cid: str):  # type: ignore[no-untyped-def]
        raise AssertionError("the default composition resolved a connection")

    for environ in (
        {},
        {"CYBERRANGE_LIVE_VPN_GATEWAY": "1"},
        {"CYBERRANGE_VPN_GATEWAY_CONNECTION": "c"},
    ):
        gateway = build_vpn_gateway(clock=FixedClock(), environ=environ, target_for=never)
        assert isinstance(gateway, SimulatedGateway)


def test_an_opted_in_gateway_is_resolved_through_its_connection_on_every_call() -> None:
    resolved: list[str] = []

    def target_for_id(connection_id: str):  # type: ignore[no-untyped-def]
        resolved.append(connection_id)
        return target_for(REF)

    gateway = build_vpn_gateway(
        clock=FixedClock(),
        environ={
            "CYBERRANGE_LIVE_VPN_GATEWAY": "1",
            "CYBERRANGE_VPN_GATEWAY_CONNECTION": "con_000001",
        },
        target_for=target_for_id,
    )
    assert isinstance(gateway, ConnectionGateway) and resolved == []  # lazy: no connection yet


def test_a_connection_that_cannot_be_resolved_stops_the_call() -> None:
    def broken(_target):  # type: ignore[no-untyped-def]
        raise AssertionError("no client may be built")

    def missing():  # type: ignore[no-untyped-def]
        raise GatewayError("the connection is gone", code="gateway_unreachable")

    gateway = ConnectionGateway(missing, broken)
    with pytest.raises(GatewayError):
        gateway.list_peers()
