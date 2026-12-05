"""The WireGuard gateway access adapter (task T56; decision D16), behind the T08 interface.

It is an :class:`~cyberrange.adapters.AccessAdapter` (``access.*`` vocabulary) that applies
user grants to a real WireGuard gateway through its management agent. The platform's own
record of each grant (the T08 mock provider rows: reservation tag, key reference, routes,
expiry) is written **before** the peer is added and removed **after** the peer is gone, so
the platform always knows what may exist on the gateway.

What it does, per operation
    ``access.grant.issue``  one platform record and exactly one peer: the grant's public key,
        one client address from the connection's ``client_pool``, exactly the grant's routes.
        Read back from the gateway before the call succeeds. Repeating the call with the same
        key changes nothing; a *stopped* grant is never re-enabled by a replay.
    ``access.grant.revoke`` and ``lifecycle.cleanup``  the peer first (access is cut), then
        the credentials, then the record, then the keys (the T08 order). A peer the platform
        did not create is refused, never removed.
    ``access.session.disconnect`` and ``lifecycle.stop``  remove the peer(s); records stay.
        ``lifecycle.stop`` is the emergency disconnect: it removes every peer of the
        reservation.

Tunnels, DNS records and per-route assignment are not supported here (the manifest does not
list them): routes are part of the grant and are applied as one unit.

Connections (T46)
    The adapter holds no endpoint and no credential. The workload context carries a
    ``vpn_gateway`` connection reference; ``targets`` resolves it to a ``ProbeTarget`` and
    ``clients`` builds a gateway client from that target. Teardown operations resolve with
    ``new_launch=False`` so a disabled connection still serves them.

Errors never carry a gateway response, an endpoint, a token or a key.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any

from cyberrange.access import AccessPolicy, SimulatedAccessAdapter
from cyberrange.access.adapter import GRANT, MatrixContextFor
from cyberrange.access.keys import KeyProvider
from cyberrange.access_gateway.client import (
    GatewayClient,
    ensure_peer,
    remove_platform_peer,
)
from cyberrange.access_gateway.errors import (
    AUTH_FAILED,
    TIMEOUT,
    TLS_FAILED,
    UNREACHABLE,
    GatewayConflictError,
    GatewayError,
    PeerNotManagedError,
)
from cyberrange.access_gateway.models import LABEL_PREFIX, PeerSpec
from cyberrange.access_gateway.reconcile import ReconciliationReport, reconcile_peers
from cyberrange.adapters import (
    AdapterFailedError,
    AdapterRejectedError,
    CapabilityManifest,
    ConnectionRef,
    ErrorCode,
    ProbeTarget,
    ProviderResource,
    WorkloadContext,
)
from cyberrange.adapters.connection import ProbeReason, ProbeResult
from cyberrange.adapters.connection_types import VPN_GATEWAY
from cyberrange.adapters.contract import Adapter, Call, Handler
from cyberrange.adapters.mock import MockProvider
from cyberrange.adapters.model import HealthCheckResult, HealthStatus
from cyberrange.adapters.operations import operations_for
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import (
    AdapterFamily,
    AuditEvent,
    AuditSink,
    Clock,
    CyberRangeError,
    DomainValidationError,
    IdFactory,
    VpnProtocol,
)
from cyberrange.domain import HealthStatus as ProbeStatus

ADAPTER_NAME = "wireguard-gateway"
ADAPTER_VERSION = "1.0.0"
GATEWAY_CONNECTION_TYPE = VPN_GATEWAY.connection_type
GATEWAY_ERROR_CODES = (
    "route_policy_violation",
    "gateway_unreachable",
    "gateway_timeout",
    "gateway_auth_failed",
    "gateway_tls_verification_failed",
    "gateway_protocol_error",
    "gateway_rejected",
    "gateway_peer_conflict",
    "gateway_peer_not_managed",
    "gateway_readback_mismatch",
    "gateway_peer_remains",
    "gateway_client_pool_missing",
    "gateway_client_pool_exhausted",
)

_UNSUPPORTED = (
    "access.tunnel.create",
    "access.tunnel.delete",
    "access.route.assign",
    "access.route.withdraw",
    "access.dns.publish",
    "access.dns.withdraw",
)
_PRINCIPAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")

TargetResolver = Callable[[ConnectionRef, str, bool], ProbeTarget]
"""``(reference, tenant, new_launch) -> ProbeTarget``, e.g. ``ConnectionService.target_for``."""
GatewayFactory = Callable[[ProbeTarget], GatewayClient]
"""Builds the gateway client for one resolved connection."""


def gateway_manifest(version: str = ADAPTER_VERSION) -> CapabilityManifest:
    """The sealed (not yet approved) manifest of the gateway adapter. It declares the
    ``vpn_gateway`` connection type as required."""
    operations = [
        op
        for op in operations_for(AdapterFamily.ACCESS, include_universal=True)
        if op not in _UNSUPPORTED
    ]
    return CapabilityManifest.parse(
        {
            "name": ADAPTER_NAME,
            "version": version,
            "family": AdapterFamily.ACCESS,
            "provider": "wireguard",
            "description": "User access grants as peers on a WireGuard gateway "
            "(management agent API, reached through a saved connection).",
            "operations": operations,
            "capabilities": ["wireguard", "grant", "session_state"],
            "tool": {
                "tool_type": "vpn_gateway",
                "protocols": ["wireguard"],
                "capacity": {GRANT: 256},
                "locality": "site",
                "attachment_method": "provider_api",
            },
            "policy": {
                "safety_class": "standard_training",
                "safety_limits": {"max_duration_seconds": 86400},
                "stop_semantics": "immediate",
                "max_stop_seconds": 30,
                "cleanup_method": "delete_owned",
            },
            "runtime": {
                "lifecycle_callbacks": ["discover", "reserve", "configure", "stop", "cleanup"],
                "retry": {
                    "max_attempts": 3,
                    "backoff_seconds": 1,
                    "retryable_error_codes": [
                        "provider_error",
                        "provider_timeout",
                        "cleanup_failed",
                        "gateway_unreachable",
                        "gateway_timeout",
                        "gateway_protocol_error",
                    ],
                },
                "health_checks": ["gateway_api"],
                "artifact_types": [],
                "error_codes": list(GATEWAY_ERROR_CODES),
            },
            "connection": VPN_GATEWAY.to_data(),
        }
    ).sealed()


class WireGuardGatewayAdapter(SimulatedAccessAdapter):
    KINDS = (GRANT,)

    def __init__(
        self,
        *,
        provider: MockProvider,
        manifest: CapabilityManifest,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        keys: KeyProvider,
        matrix_context: MatrixContextFor,
        targets: TargetResolver,
        clients: GatewayFactory,
        health_gateway: GatewayClient | None = None,
        policy: AccessPolicy | None = None,
        management_prefixes: Iterable[str] = (),
        tenant_prefixes: dict[str, tuple[str, ...]] | None = None,
        receipts: ReceiptStore | None = None,
    ) -> None:
        super().__init__(
            provider=provider,
            manifest=manifest,
            clock=clock,
            ids=ids,
            audit=audit,
            keys=keys,
            matrix_context=matrix_context,
            policy=policy,
            management_prefixes=management_prefixes,
            tenant_prefixes=tenant_prefixes,
            receipts=receipts,
        )
        self._targets = targets
        self._clients = clients
        self._health_gateway = health_gateway
        self._label_prefix = f"{LABEL_PREFIX}{self.site}:"

    # -- the connection -------------------------------------------------------------

    def _gateway(self, call: Call, *, new_launch: bool) -> tuple[ProbeTarget, GatewayClient]:
        ref = call.context.connections.get(GATEWAY_CONNECTION_TYPE)
        if ref is None:
            raise AdapterRejectedError(
                "the workload context carries no VPN gateway connection",
                code=ErrorCode.CONNECTION_REF_MISSING,
                details={"connection_type": GATEWAY_CONNECTION_TYPE},
            )
        try:
            target = self._targets(ref, call.context.tenant, new_launch)
        except CyberRangeError as exc:
            raise AdapterRejectedError(
                "the VPN gateway connection cannot be used",
                code=ErrorCode.CONNECTION_REF_MISSING,
                details={"connection_type": GATEWAY_CONNECTION_TYPE, "reason": exc.code},
            ) from None
        if target.connection_type != GATEWAY_CONNECTION_TYPE:
            raise AdapterRejectedError(
                "the connection is not a VPN gateway connection",
                code=ErrorCode.CONNECTION_TYPE_MISMATCH,
            )
        return target, self._clients(target)

    def _invoke(self, call: Call, handler: Handler) -> None:
        try:
            super()._invoke(call, handler)
        except (GatewayConflictError, PeerNotManagedError) as exc:
            raise AdapterRejectedError(exc.message, code=exc.code) from None
        except GatewayError as exc:
            raise AdapterFailedError(
                exc.message,
                code=exc.code,
                retryable=exc.retryable,
                operator_action="check the gateway agent, then retry with the same idempotency key",
            ) from None

    # -- health and probe -----------------------------------------------------------

    def check_health(self) -> tuple[HealthCheckResult, ...]:
        status = HealthStatus.UNHEALTHY
        if self._health_gateway is not None:
            try:
                status = (
                    HealthStatus.HEALTHY
                    if self._health_gateway.health().healthy
                    else HealthStatus.UNHEALTHY
                )
            except GatewayError:
                status = HealthStatus.UNHEALTHY
        return (HealthCheckResult(name="gateway_api", status=status),)

    def probe(
        self, target: ProbeTarget | None = None, *, timeout_seconds: float = 5.0
    ) -> ProbeResult:
        """Probe the connection's gateway (side-effect free; stable reasons only)."""
        if target is None or target.connection_type != GATEWAY_CONNECTION_TYPE:
            return super().probe(target, timeout_seconds=timeout_seconds)
        started = self.clock.now()
        try:
            health = self._clients(target).health()
        except GatewayError as exc:
            reason = {
                UNREACHABLE: ProbeReason.UNREACHABLE,
                TIMEOUT: ProbeReason.TIMEOUT,
                AUTH_FAILED: ProbeReason.AUTH_FAILED,
                TLS_FAILED: ProbeReason.TLS_VERIFICATION_FAILED,
            }.get(exc.code, ProbeReason.PROBE_ERROR)
            return self._probe_result(ProbeStatus.DOWN, reason, started)
        except Exception:  # never surface a message
            return self._probe_result(ProbeStatus.DOWN, ProbeReason.PROBE_ERROR, started)
        if not health.healthy:
            return self._probe_result(ProbeStatus.DOWN, ProbeReason.UNHEALTHY, started)
        if not target.tls_verify:
            return self._probe_result(
                ProbeStatus.DEGRADED, ProbeReason.TLS_VERIFICATION_DISABLED, started
            )
        return self._probe_result(HealthStatus.HEALTHY, ProbeReason.OK, started)

    # -- grants ---------------------------------------------------------------------

    def _label(self, call: Call, principal: str) -> str:
        return f"{self._label_prefix}{call.reservation_id}:{principal}"

    def _allocate_address(self, target: ProbeTarget, gateway: GatewayClient) -> str:
        pool = target.settings.get("client_pool")
        if not isinstance(pool, str) or not pool:
            raise AdapterRejectedError(
                "the VPN gateway connection has no client_pool setting",
                code="gateway_client_pool_missing",
            )
        try:
            net = ipaddress.ip_network(pool, strict=True)
        except ValueError:
            raise AdapterRejectedError(
                "the client_pool setting is not a network", code="gateway_client_pool_missing"
            ) from None
        used = {ipaddress.ip_network(p.client_address) for p in gateway.list_peers()}
        for row in self.mock.inventory(kinds=(GRANT,), owned_only=True):
            address = row.attributes.get("client_address")
            if address:
                used.add(ipaddress.ip_network(address))
        for host in net.hosts():
            candidate = ipaddress.ip_network(f"{host}/{host.max_prefixlen}")
            if candidate not in used:
                return str(candidate)
        raise AdapterRejectedError(
            "the client address pool is exhausted", code="gateway_client_pool_exhausted"
        )

    def do_access_grant_issue(self, call: Call) -> None:
        principal = call.typed_param("principal", str)
        if call.target != principal:
            raise AdapterRejectedError(
                "the grant target is the principal", code=ErrorCode.INVALID_PARAMETERS
            )
        if not _PRINCIPAL.match(principal):
            raise AdapterRejectedError(
                "the principal is not a plain identifier", code=ErrorCode.INVALID_PARAMETERS
            )
        target, gateway = self._gateway(call, new_launch=True)
        existing = self.mock.by_key(call.reservation_id, call.key, (GRANT,))
        material = None
        if existing is None:
            if self.mock.by_name(call.reservation_id, principal, (GRANT,)) is not None:
                raise AdapterRejectedError(
                    "this identity already has a grant (no shared accounts)",
                    code=ErrorCode.RESOURCE_CONFLICT,
                )
            routes = self._check_prefixes(call, call.typed_param("routes", tuple))
            self._require_in_range(call, routes)
            expires = self._expiry(
                call.param("expires_at"), timedelta(seconds=self._policy.max_ttl_seconds)
            )
            try:
                protocol = VpnProtocol(call.param("protocol", "wireguard"))
            except ValueError:
                raise AdapterRejectedError(
                    "unknown VPN protocol", code=ErrorCode.INVALID_PARAMETERS
                ) from None
            if protocol is not VpnProtocol.WIREGUARD:
                raise AdapterRejectedError(
                    "this gateway serves WireGuard only", code=ErrorCode.INVALID_PARAMETERS
                )
            bandwidth = call.typed_param("bandwidth_mbps", int, self._policy.default_bandwidth_mbps)
            if not 1 <= bandwidth <= self._policy.max_bandwidth_mbps:
                raise AdapterRejectedError(
                    "bandwidth is outside the policy limit", code=ErrorCode.INVALID_PARAMETERS
                )
            dns = tuple(call.param("dns", ()))
            try:
                dns = tuple(str(ipaddress.ip_address(d)) for d in dns)
            except ValueError:
                raise AdapterRejectedError(
                    "dns must list IP addresses", code=ErrorCode.INVALID_PARAMETERS
                ) from None
            address = self._allocate_address(target, gateway)
            material = self._issue_key(call, "user_vpn", principal, protocol, expires)
            attributes: dict[str, Any] = {
                "principal": principal,
                "routes": list(routes),
                "expires_at": expires.isoformat(),
                "protocol": protocol.value,
                "bandwidth_mbps": bandwidth,
                "dns": list(dns),
                "key_id": material.key_id,
                "key_ref": material.private_key_ref,
                "public_key": material.public_key,
                "client_address": address,
                "peer_label": self._label(call, principal),
                "gateway_connection": target.ref.connection_id,
                "source_address_validation": True,
            }
        else:
            attributes = dict(existing.attributes)
            attributes.pop("request_hash", None)
        try:
            record = self.create(call, kind=GRANT, attributes=attributes, running=True)
        except Exception:
            if material is not None:
                self._drop_key(material.key_id)
            raise
        if record.running:  # a stopped (emergency-disconnected) grant is never re-enabled
            try:
                spec = PeerSpec(
                    public_key=str(record.attributes["public_key"]),
                    client_address=str(record.attributes["client_address"]),
                    routes=tuple(record.attributes["routes"]),
                    label=str(record.attributes["peer_label"]),
                    bandwidth_mbps=int(record.attributes["bandwidth_mbps"]),
                )
            except (DomainValidationError, KeyError, ValueError):
                raise AdapterRejectedError(
                    "the grant cannot be expressed as a gateway peer",
                    code=ErrorCode.INVALID_PARAMETERS,
                ) from None
            ensure_peer(gateway, spec)
        call.outputs["key_id"] = attributes["key_id"]
        call.outputs["client_address"] = attributes["client_address"]

    def _peer_key(self, resource: ProviderResource) -> str:
        key = resource.attributes.get("public_key")
        if not isinstance(key, str) or not key:
            raise AdapterRejectedError(
                "the grant record has no public key", code=ErrorCode.INVALID_PARAMETERS
            )
        return key

    def _remove_peers(
        self, gateway: GatewayClient, grants: Iterable[ProviderResource]
    ) -> list[str]:
        """Remove each grant's peer (all are attempted); return the keys removed. A gateway
        failure is raised after every grant was tried."""
        removed: list[str] = []
        failure: GatewayError | None = None
        for grant in grants:
            try:
                if remove_platform_peer(
                    gateway, self._peer_key(grant), label_prefix=self._label_prefix
                ):
                    removed.append(self._peer_key(grant))
            except GatewayError as exc:
                failure = failure or exc
        if failure is not None:
            raise failure
        return removed

    def do_access_session_disconnect(self, call: Call) -> None:
        grant = self.resolve(call, (GRANT,))
        _target, gateway = self._gateway(call, new_launch=False)
        self._remove_peers(gateway, (grant,))
        changes: dict[str, Any] = {"running": False, "attributes": {"peer_removed": True}}
        if bool(call.param("quarantine", False)):
            changes["attributes"]["quarantined"] = True
        self.update(call, grant, **changes)

    def do_lifecycle_stop(self, call: Call) -> None:
        """Emergency disconnect: every peer of the reservation is removed; records stay."""
        grants = [r for r in self.provider_inventory(call.reservation_id) if r.kind == GRANT]
        if grants:
            _target, gateway = self._gateway(call, new_launch=False)
            self._remove_peers(gateway, grants)
        for grant in grants:
            if grant.running:
                self.update(call, grant, running=False, attributes={"peer_removed": True})
        call.outputs["stopped"] = [r.id for r in call.affected]

    def destroy(self, call: Call, resources: Iterable[ProviderResource]) -> None:
        resources = tuple(resources)
        expanded: list[ProviderResource] = []
        for res in resources:
            for item in self.dependents(res):
                if item not in expanded:
                    expanded.append(item)
        grants = [r for r in expanded if r.kind == GRANT]
        if grants and all(r.reservation_id == call.reservation_id for r in expanded):
            _target, gateway = self._gateway(call, new_launch=False)
            self._remove_peers(gateway, grants)  # access is cut before anything else goes
        super().destroy(call, resources)

    def sweep_expired(self, context: WorkloadContext) -> tuple[str, ...]:
        """Remove the peer of every grant of the context's reservation that is past its
        expiry (records stay, marked expired); returns the grant names. Audited."""
        now = self.clock.now()
        due = [
            r
            for r in self.provider_inventory(context.reservation_id)
            if r.kind == GRANT
            and r.running
            and datetime.fromisoformat(str(r.attributes["expires_at"])) <= now
        ]
        if not due:
            return ()
        ref = context.connections.get(GATEWAY_CONNECTION_TYPE)
        if ref is None:
            raise AdapterRejectedError(
                "the workload context carries no VPN gateway connection",
                code=ErrorCode.CONNECTION_REF_MISSING,
            )
        try:
            gateway = self._clients(self._targets(ref, context.tenant, False))
            self._remove_peers(gateway, due)
        except GatewayError as exc:
            raise AdapterFailedError(exc.message, code=exc.code, retryable=exc.retryable) from None
        for grant in due:
            self.mock.replace(
                grant.evolve(
                    running=False,
                    attributes={**grant.attributes, "expired": True, "peer_removed": True},
                )
            )
            self.audit.emit(
                AuditEvent.new(
                    clock=self.clock,
                    ids=self.ids,
                    actor=context.actor,
                    action="access.grant.expire",
                    subject_type="access_grant",
                    subject_id=grant.id,
                    tenant=context.tenant,
                    correlation_id=context.correlation_id,
                    details={"reservation_id": context.reservation_id, "grant": grant.name},
                )
            )
        return tuple(sorted(g.name for g in due))

    # -- reconciliation -------------------------------------------------------------

    def reconcile(
        self, context: WorkloadContext, *, remove_orphans: bool = False
    ) -> ReconciliationReport:
        """Report peers no grant of this adapter accounts for. Peers the platform did not
        create are only reported; platform peers of this installation with no grant are
        removed only if ``remove_orphans`` is true."""
        ref = context.connections.get(GATEWAY_CONNECTION_TYPE)
        if ref is None:
            raise AdapterRejectedError(
                "the workload context carries no VPN gateway connection",
                code=ErrorCode.CONNECTION_REF_MISSING,
            )
        try:
            gateway = self._clients(self._targets(ref, context.tenant, False))
            accounted = {
                str(r.attributes["public_key"]): r.running
                for r in self.mock.inventory(kinds=(GRANT,), owned_only=True)
                if r.attributes.get("public_key")
            }
            return reconcile_peers(
                gateway,
                accounted=accounted,
                label_prefix=self._label_prefix,
                remove_orphans=remove_orphans,
            )
        except GatewayError as exc:
            raise AdapterFailedError(exc.message, code=exc.code, retryable=exc.retryable) from None

    # -- unsupported operations (not in the manifest; refused here as well) -------------

    def _unsupported(self, call: Call) -> None:
        raise AdapterRejectedError(
            f"{call.spec.name} is not supported by the WireGuard gateway adapter",
            code=ErrorCode.UNSUPPORTED_OPERATION,
        )

    do_access_tunnel_create = _unsupported
    do_access_tunnel_delete = _unsupported
    do_access_route_assign = _unsupported
    do_access_route_withdraw = _unsupported
    do_access_dns_publish = _unsupported
    do_access_dns_withdraw = _unsupported


__all__ = [
    "ADAPTER_NAME",
    "GATEWAY_CONNECTION_TYPE",
    "GATEWAY_ERROR_CODES",
    "GatewayFactory",
    "TargetResolver",
    "WireGuardGatewayAdapter",
    "gateway_manifest",
]

_ = Adapter  # the adapter family contract this class completes (documentation import)
