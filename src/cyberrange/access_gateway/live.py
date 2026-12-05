"""The live gateway client: HTTPS to the management agent, standard library only.

Opt-in (the third exception in ``CLAUDE.md``): a client over the real network is built only
when the owner sets ``CYBERRANGE_LIVE_VPN_GATEWAY=1`` *and* names a ``vpn_gateway`` connection
(``CYBERRANGE_VPN_GATEWAY_CONNECTION``). It reaches the gateway only through that connection:
the endpoint and settings come from the resolved :class:`~cyberrange.adapters.ProbeTarget`, the
bearer token from ``target.credential()`` at the moment of each request. It never accepts a
URL, follows redirects, or echoes a response body, an endpoint or a token into an error.

Tests inject ``transport`` (a function ``(method, path, headers, body, timeout) ->
(status, body)``) so the whole protocol is exercised without a socket.
"""

from __future__ import annotations

import http.client
import json
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from cyberrange.access_gateway.errors import (
    AUTH_FAILED,
    PROTOCOL,
    REJECTED,
    TIMEOUT,
    TLS_FAILED,
    UNREACHABLE,
    GatewayConflictError,
    GatewayError,
    LiveGatewayDisabledError,
    PeerNotManagedError,
)
from cyberrange.access_gateway.models import GatewayHealth, GatewayPeer, PeerSpec
from cyberrange.adapters import ProbeTarget
from cyberrange.domain import CyberRangeError, load_json

LIVE_VARIABLE = "CYBERRANGE_LIVE_VPN_GATEWAY"
CONNECTION_VARIABLE = "CYBERRANGE_VPN_GATEWAY_CONNECTION"
MAX_RESPONSE_BYTES = 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 10.0
GATEWAY_CONNECTION_TYPE = "vpn_gateway"

Transport = Callable[[str, str, Mapping[str, str], bytes | None, float], tuple[int, bytes]]
"""``(method, path, headers, body, timeout_seconds) -> (status, body)``."""


@dataclass(frozen=True)
class LiveGate:
    ok: bool
    reason: str
    connection_id: str | None = None


def live_gateway_gate(environ: Mapping[str, str]) -> LiveGate:
    """Whether the owner opted in to reaching a real gateway, and through which connection."""
    if environ.get(LIVE_VARIABLE) != "1":
        return LiveGate(False, f"{LIVE_VARIABLE}=1 is not set")
    connection = environ.get(CONNECTION_VARIABLE, "")
    if not connection:
        return LiveGate(False, f"{CONNECTION_VARIABLE} does not name a connection")
    return LiveGate(True, "opted in", connection)


def _split_endpoint(endpoint: str | None) -> tuple[str, int]:
    """``host``, ``host:port`` or ``[ipv6]:port`` to ``(host, port)``; anything malformed is
    an unreachable gateway (never a bare ValueError)."""
    bad = GatewayError("the connection endpoint is not usable", code=UNREACHABLE)
    if not endpoint:
        raise bad
    host, port_text, has_port = endpoint, "", False
    if endpoint.startswith("["):
        host, closed, rest = endpoint[1:].partition("]")
        if not closed or not host or (rest and not rest.startswith(":")):
            raise bad
        port_text, has_port = rest[1:], bool(rest)
    elif endpoint.count(":") == 1:
        host, _, port_text = endpoint.partition(":")
        has_port = True
    elif endpoint.count(":") > 1:
        raise bad  # a bare IPv6 address is ambiguous: it must be bracketed
    if not host:
        raise bad
    if not has_port:
        return host, 443
    if not (port_text.isascii() and port_text.isdigit()) or not 1 <= int(port_text) <= 65535:
        raise bad
    return host, int(port_text)


def _https_transport(target: ProbeTarget) -> Transport:
    host, port = _split_endpoint(target.endpoint)
    context = ssl.create_default_context()
    if not target.tls_verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    def send(
        method: str, path: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, bytes]:
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=context)
        try:
            conn.request(method, path, body=body, headers=dict(headers))
            response = conn.getresponse()
            data = response.read(MAX_RESPONSE_BYTES + 1)
            return response.status, data
        finally:
            conn.close()

    return send


class HttpGatewayClient:
    """:class:`~cyberrange.access_gateway.client.GatewayClient` over the agent's HTTPS API."""

    def __init__(
        self,
        target: ProbeTarget,
        *,
        transport: Transport | None = None,
        allow_live: bool = False,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if target.connection_type != GATEWAY_CONNECTION_TYPE:
            raise GatewayError(
                "the connection is not a VPN gateway connection", code="gateway_wrong_connection"
            )
        if transport is None:
            if not allow_live:
                raise LiveGatewayDisabledError(
                    f"a live gateway client needs the owner's opt-in ({LIVE_VARIABLE}=1)"
                )
            transport = _https_transport(target)
        self._target = target
        self._transport = transport
        self._timeout = timeout_seconds

    def __repr__(self) -> str:
        return f"HttpGatewayClient(connection={self._target.ref.connection_id!r})"

    # -- request plumbing -----------------------------------------------------------

    def _token(self) -> str:
        credential = self._target.credential
        if credential is None:
            raise GatewayError("the connection has no credential", code=AUTH_FAILED)
        try:
            token = credential()
        except CyberRangeError:
            raise GatewayError(
                "the gateway credential could not be resolved", code=AUTH_FAILED
            ) from None
        if not token or any(c in token for c in "\r\n"):
            raise GatewayError("the gateway credential is not usable", code=AUTH_FAILED)
        return token

    def _call(
        self, method: str, path: str, payload: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        headers = {
            "Authorization": f"Bearer {self._token()}",
            "Accept": "application/json",
        }
        body: bytes | None = None
        if payload is not None:
            body = json.dumps(payload, sort_keys=True).encode("utf-8")
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self._transport(method, path, headers, body, self._timeout)
        except ssl.SSLCertVerificationError:
            raise GatewayError(
                "the gateway certificate could not be verified", code=TLS_FAILED
            ) from None
        except TimeoutError:
            raise GatewayError("the gateway agent did not answer in time", code=TIMEOUT) from None
        except (OSError, http.client.HTTPException):
            raise GatewayError("the gateway agent is unreachable", code=UNREACHABLE) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            raise GatewayError("the gateway answer is too large", code=PROTOCOL)
        if status in (401, 403):
            raise GatewayError("the gateway refused the credential", code=AUTH_FAILED)
        if status >= 500:
            raise GatewayError(
                "the gateway agent failed", code=PROTOCOL, details={"status": status}
            )
        if not raw:
            return status, None
        try:
            return status, load_json(raw, max_bytes=MAX_RESPONSE_BYTES)
        except (CyberRangeError, ValueError):
            raise GatewayError("the gateway answer is not JSON", code=PROTOCOL) from None

    @staticmethod
    def _peer(data: Any) -> GatewayPeer:
        if not isinstance(data, dict):
            raise GatewayError("the gateway answer has the wrong shape", code=PROTOCOL)
        try:
            return GatewayPeer.parse(data)
        except CyberRangeError:
            raise GatewayError("the gateway answer is not a valid peer", code=PROTOCOL) from None

    @staticmethod
    def _key(public_key: str) -> str:
        return quote(public_key, safe="")

    # -- the protocol ---------------------------------------------------------------

    def health(self) -> GatewayHealth:
        status, data = self._call("GET", "/v1/health")
        if status != 200 or not isinstance(data, dict):
            raise GatewayError("the gateway health answer is invalid", code=PROTOCOL)
        try:
            return GatewayHealth(
                healthy=data.get("status") == "ok",
                interface=data.get("interface", "wg0"),
                peers=data.get("peers", 0),
            )
        except (CyberRangeError, ValueError):
            raise GatewayError("the gateway health answer is invalid", code=PROTOCOL) from None

    def list_peers(self) -> tuple[GatewayPeer, ...]:
        status, data = self._call("GET", "/v1/peers")
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("peers"), list):
            raise GatewayError("the gateway peer list is invalid", code=PROTOCOL)
        return tuple(sorted((self._peer(p) for p in data["peers"]), key=lambda p: p.public_key))

    def add_peer(self, spec: PeerSpec) -> GatewayPeer:
        body = {
            "client_address": spec.client_address,
            "routes": list(spec.routes),
            "label": spec.label,
        }
        if spec.bandwidth_mbps is not None:
            body["bandwidth_mbps"] = spec.bandwidth_mbps
        status, data = self._call("PUT", f"/v1/peers/{self._key(spec.public_key)}", body)
        if status == 409:
            raise GatewayConflictError("the gateway holds a different peer for this key")
        if status in (400, 404, 422):
            raise GatewayError("the gateway rejected the peer", code=REJECTED)
        if status not in (200, 201):
            raise GatewayError("the gateway answer is invalid", code=PROTOCOL)
        return self._peer(data)

    def remove_peer(self, public_key: str) -> bool:
        status, _data = self._call("DELETE", f"/v1/peers/{self._key(public_key)}")
        if status == 404:
            return False
        if status == 409:
            raise PeerNotManagedError("the peer is not managed by this platform")
        if status not in (200, 204):
            raise GatewayError("the gateway rejected the removal", code=REJECTED)
        return True
