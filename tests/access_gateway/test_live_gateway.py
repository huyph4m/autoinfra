"""OPT-IN smoke test against a real gateway agent (decision D16). Skipped by default.

    export CYBERRANGE_LIVE_VPN_GATEWAY=1
    export CYBERRANGE_LIVE_VPN_GATEWAY_ENDPOINT=gw.example:8443       # host[:port] of the agent
    export CYBERRANGE_LIVE_VPN_GATEWAY_CREDENTIAL_VAR=MY_AGENT_TOKEN  # NAME of a variable
    export CYBERRANGE_LIVE_VPN_GATEWAY_CLIENT_ADDRESS=10.250.0.200/32 # unused test-pool host
    export CYBERRANGE_LIVE_VPN_GATEWAY_ROUTE=10.20.1.10/32            # a test route you allow
    python -m pytest tests/access_gateway/test_live_gateway.py -m live_vpn_gateway -rs -v

It adds one throw-away peer (a random public key, label ``cyberrange:live-test:...``), reads it
back, removes it, and removes it again in a ``finally``; it never touches any other peer. See
``docs/runbooks/vpn.md``. CI sets none of these variables.
"""

from __future__ import annotations

import base64
import os

import pytest

from cyberrange.access_gateway import (
    HttpGatewayClient,
    PeerSpec,
    ensure_peer,
    find_peer,
    remove_platform_peer,
)
from cyberrange.adapters import ConnectionRef, ProbeTarget

PREFIX = "CYBERRANGE_LIVE_VPN_GATEWAY"
_NEEDED = ("", "_ENDPOINT", "_CREDENTIAL_VAR", "_CLIENT_ADDRESS", "_ROUTE")


def _missing() -> str | None:
    if os.environ.get(PREFIX) != "1":
        return f"{PREFIX}=1 is not set"
    for suffix in _NEEDED[1:]:
        if not os.environ.get(PREFIX + suffix):
            return f"{PREFIX}{suffix} is not set"
    if not os.environ.get(os.environ[PREFIX + "_CREDENTIAL_VAR"]):
        return "the credential variable is empty"
    return None


_REASON = _missing()
pytestmark = [
    pytest.mark.live_vpn_gateway,
    pytest.mark.skipif(_REASON is not None, reason=_REASON or ""),
]


def test_add_read_back_and_remove_a_throwaway_peer() -> None:
    env = os.environ
    token_var = env[PREFIX + "_CREDENTIAL_VAR"]
    target = ProbeTarget(
        ref=ConnectionRef(connection_id="con_live", connection_type="vpn_gateway"),
        endpoint=env[PREFIX + "_ENDPOINT"],
        credential=lambda: env[token_var],
    )
    gateway = HttpGatewayClient(target, allow_live=True)
    assert gateway.health().healthy
    key = base64.b64encode(os.urandom(32)).decode()
    spec = PeerSpec(
        public_key=key,
        client_address=env[PREFIX + "_CLIENT_ADDRESS"],
        routes=(env[PREFIX + "_ROUTE"],),
        label="cyberrange:live-test:res_000000:smoke",
    )
    before = {p.public_key for p in gateway.list_peers()}
    try:
        peer = ensure_peer(gateway, spec)
        assert peer.managed and peer.routes == spec.routes
        assert len([p for p in gateway.list_peers() if p.public_key == key]) == 1
    finally:
        remove_platform_peer(gateway, key, label_prefix="cyberrange:live-test:")
    assert find_peer(gateway, key) is None
    assert {p.public_key for p in gateway.list_peers()} == before
