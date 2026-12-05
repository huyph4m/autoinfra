"""The HTTPS client speaks the proposed agent API (docs/runbooks/vpn.md) and is opt-in.

The transport is injected, so no socket is opened: a fake agent implements the agent API on top
of the simulated gateway, and the same protocol checks run against it.
"""

from __future__ import annotations

import json
import ssl
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

import pytest

from cyberrange.access_gateway import (
    GatewayConflictError,
    GatewayError,
    HttpGatewayClient,
    LiveGatewayDisabledError,
    PeerNotManagedError,
    PeerSpec,
    SimulatedGateway,
    ensure_peer,
    live_gateway_gate,
    remove_platform_peer,
)
from cyberrange.adapters import ConnectionRef, ProbeTarget
from cyberrange.domain import FixedClock

from .harness import MARKER, REF, target_for

SPEC = PeerSpec(
    public_key="KEY+/abc=",
    client_address="10.250.0.1/32",
    routes=("10.20.1.10/32",),
    label="cyberrange:lab-1:res_000001:alice",
    bandwidth_mbps=20,
)


class FakeAgent:
    """The agent API over a SimulatedGateway; records every request it saw."""

    def __init__(self) -> None:
        self.gateway = SimulatedGateway(clock=FixedClock())
        self.requests: list[tuple[str, str, dict[str, str], bytes | None]] = []
        self.token = MARKER
        self.raise_error: BaseException | None = None
        self.status_override: int | None = None
        self.body_override: bytes | None = None

    def __call__(
        self, method: str, path: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, bytes]:
        self.requests.append((method, path, dict(headers), body))
        if self.raise_error is not None:
            raise self.raise_error
        if self.body_override is not None:
            return self.status_override or 200, self.body_override
        if headers.get("Authorization") != f"Bearer {self.token}":
            return 401, b'{"error":"nope"}'
        if self.status_override is not None:
            return self.status_override, b"{}"
        if (method, path) == ("GET", "/v1/health"):
            h = self.gateway.health()
            return 200, json.dumps(
                {
                    "status": "ok" if h.healthy else "degraded",
                    "interface": h.interface,
                    "peers": h.peers,
                }
            ).encode()
        if (method, path) == ("GET", "/v1/peers"):
            return 200, json.dumps(
                {"peers": [json.loads(p.to_canonical_json()) for p in self.gateway.list_peers()]}
            ).encode()
        key = unquote(path.rsplit("/", 1)[-1]) if path.startswith("/v1/peers/") else ""
        if method == "PUT" and key:
            data: dict[str, Any] = json.loads(body or b"{}")
            try:
                peer = self.gateway.add_peer(PeerSpec(public_key=key, **data))
            except GatewayConflictError:
                return 409, b"{}"
            return 201, peer.to_canonical_json().encode()
        if method == "DELETE" and key:
            try:
                return (204, b"") if self.gateway.remove_peer(key) else (404, b"{}")
            except PeerNotManagedError:
                return 409, b"{}"
        return 404, b"{}"


def client(agent: FakeAgent, *, target: ProbeTarget | None = None) -> HttpGatewayClient:
    return HttpGatewayClient(target or target_for(REF), transport=agent)


def test_the_client_runs_the_whole_peer_lifecycle_over_the_agent_api() -> None:
    agent = FakeAgent()
    gw = client(agent)
    assert gw.health().healthy and gw.list_peers() == ()
    peer = ensure_peer(gw, SPEC)
    assert peer.managed and peer.routes == SPEC.routes and peer.client_address == "10.250.0.1/32"
    ensure_peer(gw, SPEC)  # idempotent
    assert len(gw.list_peers()) == 1
    assert remove_platform_peer(gw, SPEC.public_key) is True
    assert remove_platform_peer(gw, SPEC.public_key) is False
    assert gw.list_peers() == ()
    methods = [(m, p) for m, p, _h, _b in agent.requests]
    assert ("PUT", "/v1/peers/KEY%2B%2Fabc%3D") in methods  # keys are escaped in the path


def test_requests_carry_the_connection_credential_only_as_a_bearer_header() -> None:
    agent = FakeAgent()
    gw = client(agent)
    ensure_peer(gw, SPEC)
    for _m, path, headers, body in agent.requests:
        assert headers["Authorization"] == f"Bearer {MARKER}"
        assert MARKER not in path and MARKER not in (body or b"").decode()
    put = next(b for m, _p, _h, b in agent.requests if m == "PUT")
    assert json.loads(put or b"{}") == {
        "bandwidth_mbps": 20,
        "client_address": "10.250.0.1/32",
        "label": SPEC.label,
        "routes": ["10.20.1.10/32"],
    }  # no public key, no managed flag: the agent decides ownership


def test_a_conflicting_or_foreign_peer_is_refused_never_overwritten() -> None:
    agent = FakeAgent()
    agent.gateway.plant_foreign_peer(SPEC.public_key, "10.250.0.5/32", ("10.20.9.0/24",))
    gw = client(agent)
    with pytest.raises(GatewayConflictError):
        ensure_peer(gw, SPEC)
    with pytest.raises(PeerNotManagedError):
        remove_platform_peer(gw, SPEC.public_key)
    with pytest.raises(PeerNotManagedError):
        gw.remove_peer(SPEC.public_key)  # the agent itself says 409
    assert [m for m, *_ in agent.requests].count("DELETE") == 1  # the helper never asked


@pytest.mark.parametrize(
    "error,code",
    [
        (
            ssl.SSLCertVerificationError("bad cert for gw.lab.invalid"),
            "gateway_tls_verification_failed",
        ),
        (TimeoutError("slow"), "gateway_timeout"),
        (ConnectionRefusedError("refused 10.1.2.3"), "gateway_unreachable"),
    ],
)
def test_transport_failures_map_to_stable_codes_without_echoing_details(
    error: BaseException, code: str
) -> None:
    agent = FakeAgent()
    agent.raise_error = error
    with pytest.raises(GatewayError) as caught:
        client(agent).health()
    assert caught.value.code == code
    text = repr(caught.value) + str(caught.value.details)
    assert MARKER not in text and "gw.lab.invalid" not in text and "10.1.2.3" not in text


def test_http_statuses_and_bad_answers_map_to_stable_codes() -> None:
    agent = FakeAgent()
    agent.token = "someone-else"
    with pytest.raises(GatewayError) as auth:
        client(agent).list_peers()
    assert auth.value.code == "gateway_auth_failed" and MARKER not in repr(auth.value)
    agent = FakeAgent()
    agent.status_override = 503
    with pytest.raises(GatewayError) as down:
        client(agent).health()
    assert down.value.code == "gateway_protocol_error" and down.value.retryable
    for body in (b"not json", b'{"peers": "x"}', b'{"peers": [{"public_key": "k"}]}'):
        agent = FakeAgent()
        agent.body_override = body
        with pytest.raises(GatewayError) as bad:
            client(agent).list_peers()
        assert bad.value.code == "gateway_protocol_error"
        assert "not json" not in str(bad.value)  # the body is never echoed
    agent = FakeAgent()
    agent.body_override = b"x" * (1024 * 1024 + 2)
    with pytest.raises(GatewayError):
        client(agent).list_peers()


def test_a_missing_or_unusable_credential_is_refused_before_any_request() -> None:
    agent = FakeAgent()
    no_credential = ProbeTarget(ref=REF, endpoint="gw.lab.invalid:8443")
    with pytest.raises(GatewayError) as caught:
        client(agent, target=no_credential).health()
    assert caught.value.code == "gateway_auth_failed" and agent.requests == []
    newline = ProbeTarget(ref=REF, endpoint="x:1", credential=lambda: "a\r\nX-Evil: 1")
    with pytest.raises(GatewayError):
        client(agent, target=newline).health()
    assert agent.requests == []


def test_a_connection_of_another_type_is_refused() -> None:
    other = ProbeTarget(
        ref=ConnectionRef(connection_id="con_000002", connection_type="vcenter"),
        endpoint="vc.lab.invalid",
    )
    with pytest.raises(GatewayError) as caught:
        HttpGatewayClient(other, transport=FakeAgent())
    assert caught.value.code == "gateway_wrong_connection"


def test_no_real_client_without_the_owners_opt_in() -> None:
    with pytest.raises(LiveGatewayDisabledError):
        HttpGatewayClient(target_for(REF))  # no transport, no allow_live
    assert "con_000001" in repr(client(FakeAgent())) and MARKER not in repr(client(FakeAgent()))


def test_the_gate_needs_the_variable_and_a_connection() -> None:
    assert not live_gateway_gate({}).ok
    assert not live_gateway_gate({"CYBERRANGE_LIVE_VPN_GATEWAY": "1"}).ok
    assert not live_gateway_gate(
        {"CYBERRANGE_LIVE_VPN_GATEWAY": "true", "CYBERRANGE_VPN_GATEWAY_CONNECTION": "con_1"}
    ).ok
    gate = live_gateway_gate(
        {"CYBERRANGE_LIVE_VPN_GATEWAY": "1", "CYBERRANGE_VPN_GATEWAY_CONNECTION": "con_000001"}
    )
    assert gate.ok and gate.connection_id == "con_000001"


@pytest.mark.parametrize(
    "endpoint,expected",
    [
        ("gw.lab.invalid", ("gw.lab.invalid", 443)),
        ("gw.lab.invalid:8443", ("gw.lab.invalid", 8443)),
        ("[2001:db8::1]:8443", ("2001:db8::1", 8443)),
        ("[2001:db8::1]", ("2001:db8::1", 443)),
    ],
)
def test_endpoints_are_parsed_once_including_bracketed_ipv6(
    endpoint: str, expected: tuple[str, int]
) -> None:
    from cyberrange.access_gateway.live import _split_endpoint

    assert _split_endpoint(endpoint) == expected


@pytest.mark.parametrize(
    "endpoint",
    ["", "host:", "host:abc", "host:0", "host:99999", "host:-1", ":8443", "2001:db8::1",
     "[2001:db8::1", "[]:80", "[::1]x", "host:١٢"],
)  # fmt: skip
def test_a_malformed_endpoint_is_an_unreachable_gateway_not_a_value_error(endpoint: str) -> None:
    target = ProbeTarget(ref=REF, endpoint=endpoint, credential=lambda: MARKER)
    with pytest.raises(GatewayError) as caught:
        HttpGatewayClient(target, allow_live=True)
    assert caught.value.code == "gateway_unreachable"
