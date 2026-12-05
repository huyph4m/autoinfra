# VPN gateway (WireGuard) runbook

Task T56, decision D16. User access to an instance is a WireGuard peer on a gateway the owner
operates. The platform reaches the gateway only through a saved `vpn_gateway` connection (T46)
and a small **management agent** that runs on the gateway. This is the third opt-in exception to
"nothing real is touched by default" (`CLAUDE.md`). Default gates use a simulated gateway with the
same protocol.

## What the platform does

| Event | On the gateway |
|---|---|
| `access.grant.issue` | exactly one peer: the grant's public key, one `/32` from the connection's `client_pool`, exactly the grant's routes. Read back before the call succeeds. |
| `access.grant.revoke`, `lifecycle.cleanup` | the peer is removed first, then credentials, record and keys. |
| expiry (`sweep_expired`) | the peer of each expired grant is removed. |
| `lifecycle.stop` (emergency disconnect), `access.session.disconnect` | every peer of the reservation (or the one grant) is removed; records stay. |
| session list (API) | read-only: last handshake, bytes, remote endpoint. |
| reconciliation (`adapter.reconcile`) | read-only report; with `remove_orphans=True` only platform-created peers of this installation that no grant accounts for are removed. |

Peers the platform did not create are **never** changed or removed: not by revoke, cleanup,
emergency disconnect or reconciliation (they are reported as `foreign`). A peer is the platform's
only if the agent reports `managed: true` (set by the agent for peers added through its API) **and**
its label starts with `cyberrange:<site>:`. Run one platform installation per gateway interface.

Routes are never a default route, never broader than the policy minimum (`/24` IPv4 by default),
and always inside the reservation's range space. The peer's `client_address` is one host, so the
gateway accepts only that source from the peer (source-address validation). PSK and OpenVPN are
not supported by this adapter.

## Connection

Create a connection of type `vpn_gateway` (Connections screen or `POST /connections`):

* `endpoint`: `host[:port]` of the agent (HTTPS only; no scheme, path or user info).
* `settings.interface`: the WireGuard interface (default `wg0`).
* `settings.client_pool`: CIDR the platform allocates client addresses from. Must be unused by
  any other peer; addresses of existing peers (even unmanaged ones) are never reused.
* credential: a `secret://` reference to the agent's bearer token, resolved by the operator
  secret store (`CR_SECRET_<REF>_PASSWORD` environment variable or a file under `CR_SECRET_DIR`).
* TLS verification is on. A custom CA is not read from `ca_ref` by this client: add it to the
  platform process's trust store (`SSL_CERT_FILE`). Turning verification off is allowed only
  explicitly and makes a probe `degraded` (`tls_verification_disabled`).

## Proposed management agent API

The agent is a small service on the gateway (not shipped here; confirm with the owner). HTTPS,
`Authorization: Bearer <token>`, JSON bodies, answers under 1 MiB. Public keys are URL-escaped
in paths.

| Request | Answer |
|---|---|
| `GET /v1/health` | `200 {"status": "ok" or other, "interface": "wg0", "peers": N}` |
| `GET /v1/peers` | `200 {"peers": [Peer, ...]}` |
| `PUT /v1/peers/{public_key}` body `{"client_address": "10.250.0.5/32", "routes": ["10.20.1.10/32"], "label": "cyberrange:<site>:<reservation>:<user>", "bandwidth_mbps": 20}` | `201` created, or `200` if an identical peer exists; `409` if the key (or address) is held by a different peer; `400/422` invalid. The agent sets `managed: true`; a request cannot. |
| `DELETE /v1/peers/{public_key}` | `204` removed; `404` absent; `409` if the peer is not `managed`. |

`Peer` is `{"public_key", "client_address", "routes": [], "label", "managed": bool,
"bandwidth_mbps", "last_handshake": ISO-8601 UTC or null, "connected_since": ISO-8601 UTC or null,
"rx_bytes", "tx_bytes", "remote_endpoint": "ip:port" or null}`. `last_handshake` comes from
`wg show <iface> dump`; `connected_since` is tracked by the agent (first handshake of the current
run of handshakes). The agent enforces each peer's `routes` as forwarding rules, and refuses
default routes and anything broader than a `/24` on its own.

Errors: `401/403` mean the token is refused; `5xx` is retried by the platform later.

## Sessions and handshakes

`GET /api/v1/vpn/sessions` lists a tenant's sessions. A peer is **connected** if its last
handshake is at most 180 seconds old (WireGuard rekeys about every 120 seconds while traffic
flows); older or none: not connected. If the gateway cannot be read, every session is shown not
connected with `gateway_readable: false`. `POST /api/v1/vpn/sessions/{id}/revoke` removes the
peer, then revokes the grant and its credentials; if the gateway is unreachable nothing changes
(`502 vpn_session_revocation_failed`) and the call can be repeated.

Permissions: `vpn.session.view` (trainer, range operator, tenant administrator, platform
administrator) and `vpn.session.revoke` (tenant administrator, platform administrator). Scope is
the caller's tenant only; another tenant's session is a 404 like a missing one.

## Opting in to the live gateway

Nothing real is reached unless **both** are set for the platform process:

```
CYBERRANGE_LIVE_VPN_GATEWAY=1
CYBERRANGE_VPN_GATEWAY_CONNECTION=con_xxxxxx     # ID of the vpn_gateway connection
```

The session list and revocation then read and change the real gateway through that connection
(resolved on every call, so rotating or disabling the connection takes effect at once). Applying
grants from a workflow plan needs the adapter registered for the site with
`access_gateway.WireGuardGatewayAdapter` (a `vpn_gateway` connection reference in the workload
context); that registration is site composition, not enabled by default.

## Live test

`tests/access_gateway/test_live_gateway.py` (marker `live_vpn_gateway`) adds one throw-away
peer, reads it back and removes it. Skipped unless:

```
export CYBERRANGE_LIVE_VPN_GATEWAY=1
export CYBERRANGE_LIVE_VPN_GATEWAY_ENDPOINT=gw.example:8443
export CYBERRANGE_LIVE_VPN_GATEWAY_CREDENTIAL_VAR=MY_AGENT_TOKEN   # name of a variable
export CYBERRANGE_LIVE_VPN_GATEWAY_CLIENT_ADDRESS=10.250.0.200/32  # unused address
export CYBERRANGE_LIVE_VPN_GATEWAY_ROUTE=10.20.1.10/32
python -m pytest tests/access_gateway/test_live_gateway.py -m live_vpn_gateway -rs -v
```

Every other test in `tests/access_gateway/` runs with sockets and subprocesses disabled.

## Troubleshooting

* `gateway_unreachable` / `gateway_timeout`: agent down or network path blocked; grants and
  revocations are retried with the same idempotency key.
* `gateway_auth_failed`: rotate the connection's secret version.
* `gateway_peer_conflict`: the key or address is held by a peer the platform did not create.
  Remove it by hand if it is yours; the platform will not.
* `gateway_peer_not_managed` on revoke: a hand-made peer has the grant's key; same remedy.
* Reconciliation `foreign` peers are informational; `orphaned` peers are removable with
  `remove_orphans=True`; `missing` peers are restored by repeating the grant with its key.
