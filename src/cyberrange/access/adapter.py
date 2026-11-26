"""Access-family adapter (T06 contract, ``access.*`` vocabulary) over a simulated gateway.

This is what the compiler's plan steps call to realise ``external_enclave`` nodes and
``encrypted_site_to_site`` links, and user grants. State lives in a ``MockProvider``
inventory (the simulated gateway); keys come from the injected ``KeyProvider`` and only
their references are stored. Policy is shared with the services: routes pass the egress
prefix rules, tunnel matrices pass ``validate_route_matrix``.

Resource kinds: ``grant`` (a VPN peer, ``running`` while enabled), ``tunnel``, ``route``
(child of a grant or tunnel) and ``dns_record``. Removal order everywhere is the mandated
one: DNS and routes first, then credentials revoked, then the grant/tunnel removed, then
the keys destroyed. ``lifecycle.stop`` disables peers (nothing is removed).
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any

from cyberrange.access.keys import KeyMaterial, KeyProvider
from cyberrange.access.matrix import MatrixContext, RouteMatrix, validate_route_matrix
from cyberrange.access.route_policy import AccessPolicy
from cyberrange.adapters import (
    AccessAdapter,
    AdapterFailedError,
    AdapterRejectedError,
    CapabilityManifest,
    ErrorCode,
    ProviderResource,
    WorkloadContext,
)
from cyberrange.adapters.contract import Call
from cyberrange.adapters.mock import MockAdapter, MockProvider
from cyberrange.adapters.operations import operations_for
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import (
    AdapterFamily,
    AuditSink,
    Clock,
    DomainValidationError,
    IdFactory,
    VpnProtocol,
)
from cyberrange.policy import EgressContext, prefix_problems

ROUTE_DENIED = "route_policy_violation"
MATRIX_INVALID = "route_matrix_invalid"
ACCESS_VERSION = "1.0.0"
GRANT, TUNNEL, ROUTE, DNS = "grant", "tunnel", "route", "dns_record"
_CREDENTIALED = (GRANT, TUNNEL)

MatrixContextFor = Callable[[WorkloadContext], MatrixContext]


def access_manifest(version: str = ACCESS_VERSION) -> CapabilityManifest:
    """The sealed (not yet approved) manifest of the simulated access adapter."""
    return CapabilityManifest.parse(
        {
            "name": "sim-access",
            "version": version,
            "family": AdapterFamily.ACCESS,
            "provider": "mock",
            "description": "Simulated VPN gateway: user grants, site-to-site tunnels, routes, DNS.",
            "operations": list(operations_for(AdapterFamily.ACCESS, include_universal=True)),
            "capabilities": ["wireguard", "openvpn", "grant", "site_to_site", "dns"],
            "tool": {
                "tool_type": "vpn_gateway",
                "protocols": ["wireguard", "openvpn"],
                "capacity": {GRANT: 256, TUNNEL: 32},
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
                    ],
                },
                "health_checks": ["gateway_api"],
                "artifact_types": [],
                "error_codes": [ROUTE_DENIED, MATRIX_INVALID],
            },
        }
    ).sealed()


class SimulatedAccessAdapter(MockAdapter, AccessAdapter):
    KINDS = (DNS, ROUTE, GRANT, TUNNEL)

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
            receipts=receipts,
        )
        self._keys = keys
        self._matrix_context = matrix_context
        self._policy = policy or AccessPolicy()
        self._management = tuple(ipaddress.ip_network(p) for p in management_prefixes)
        self._tenants = {
            t: tuple(ipaddress.ip_network(p) for p in ps)
            for t, ps in (tenant_prefixes or {}).items()
        }

    # -- validation helpers ---------------------------------------------------------

    def _check_prefixes(self, call: Call, prefixes: Iterable[Any]) -> tuple[str, ...]:
        context = EgressContext(
            tenant=call.context.tenant,
            management_prefixes=self._management,
            tenant_prefixes=self._tenants,
        )
        out: list[str] = []
        problems: list[str] = []
        for raw in prefixes:
            try:
                net = ipaddress.ip_network(raw, strict=True)
            except (ValueError, TypeError):
                problems.append("access.invalid_prefix")
                continue
            found = prefix_problems(net, self._policy.egress, context)
            problems += [f"{code} {net}" for code, _ in found]
            out.append(str(net))
        if problems:
            raise AdapterRejectedError(
                "routes break the route policy",
                code=ROUTE_DENIED,
                details={"violations": sorted(set(problems))},
            )
        if not out:
            raise AdapterRejectedError(
                "at least one route is required", code=ErrorCode.INVALID_PARAMETERS
            )
        return tuple(out)

    def _require_in_range(self, call: Call, routes: Iterable[str]) -> None:
        """User routes must lie inside the reservation's range space (fail closed when the
        range space is unknown)."""
        space = [ipaddress.ip_network(p) for p in self._matrix_context(call.context).range_prefixes]
        outside = sorted(
            r
            for r in routes
            if not any(
                ipaddress.ip_network(r).version == n.version
                and ipaddress.ip_network(r).subnet_of(n)  # type: ignore[arg-type]
                for n in space
            )
        )
        if outside:
            raise AdapterRejectedError(
                "routes are outside the reservation's range address space",
                code=ROUTE_DENIED,
                details={"violations": [f"access.route_not_assigned {p}" for p in outside]},
            )

    def _expiry(self, value: Any, limit: timedelta | None) -> datetime:
        try:
            when = datetime.fromisoformat(str(value))
        except ValueError:
            raise AdapterRejectedError(
                "expires_at must be an ISO-8601 time", code=ErrorCode.INVALID_PARAMETERS
            ) from None
        if when.tzinfo is None:
            raise AdapterRejectedError(
                "expires_at must carry a time zone", code=ErrorCode.INVALID_PARAMETERS
            )
        now = self.clock.now()
        if when <= now or (limit is not None and when > now + limit):
            raise AdapterRejectedError(
                "expires_at is outside the allowed lifetime", code=ErrorCode.INVALID_PARAMETERS
            )
        return when

    def _issue_key(
        self, call: Call, purpose: str, owner: str, protocol: VpnProtocol, expires: datetime
    ) -> KeyMaterial:
        return self._keys.issue(
            purpose=purpose,
            owner=owner,
            reservation_id=call.reservation_id,
            protocol=protocol,
            expires_at=expires,
        )

    def _drop_key(self, key_id: str) -> None:
        self._keys.revoke(key_id)
        self._keys.destroy(key_id)

    # -- grants ---------------------------------------------------------------------

    def do_access_grant_issue(self, call: Call) -> None:
        principal = call.typed_param("principal", str)
        if call.target != principal:
            raise AdapterRejectedError(
                "the grant target is the principal", code=ErrorCode.INVALID_PARAMETERS
            )
        existing = self.mock.by_key(call.reservation_id, call.key, (GRANT,))
        material: KeyMaterial | None = None
        attributes: dict[str, Any]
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
            material = self._issue_key(call, "user_vpn", principal, protocol, expires)
            attributes = {
                "principal": principal,
                "routes": list(routes),
                "expires_at": expires.isoformat(),
                "protocol": protocol.value,
                "bandwidth_mbps": bandwidth,
                "dns": list(dns),
                "key_id": material.key_id,
                "key_ref": material.private_key_ref,
                "source_address_validation": True,
            }
        else:
            attributes = dict(existing.attributes)
            attributes.pop("request_hash", None)
        try:
            self.create(call, kind=GRANT, attributes=attributes, running=True)
        except Exception:
            if material is not None:
                self._drop_key(material.key_id)
            raise
        call.outputs["key_id"] = attributes["key_id"]

    def do_access_grant_revoke(self, call: Call) -> None:
        found = self.find(call, (GRANT,))
        if found is None:
            call.outputs["already_absent"] = True
            return
        self._remove_credentialed(call, found, GRANT)

    def _remove_credentialed(self, call: Call, found: ProviderResource, kind: str) -> None:
        if found.kind != kind:
            raise AdapterRejectedError(
                f"resource is not a {kind}", code=ErrorCode.INVALID_PARAMETERS
            )
        self.destroy(call, [found])  # routes, credentials, resource, keys: in that order

    def do_access_session_disconnect(self, call: Call) -> None:
        target = self.resolve(call, (GRANT, TUNNEL))
        quarantine = bool(call.param("quarantine", False))
        changes: dict[str, Any] = {"running": False}
        if quarantine:
            changes["attributes"] = {"quarantined": True}
        if target.running or quarantine:
            self.update(call, target, **changes)

    # -- tunnels --------------------------------------------------------------------

    def do_access_tunnel_create(self, call: Call) -> None:
        existing = self.mock.by_key(call.reservation_id, call.key, (TUNNEL,))
        material: KeyMaterial | None = None
        if existing is None:
            if self.mock.by_name(call.reservation_id, call.target, (TUNNEL,)) is not None:
                raise AdapterRejectedError(
                    "tunnel already exists", code=ErrorCode.RESOURCE_CONFLICT
                )
            try:
                matrix = RouteMatrix.parse(call.typed_param("route_matrix", dict))
            except DomainValidationError as exc:
                raise AdapterRejectedError(
                    "route matrix does not parse",
                    code=ErrorCode.INVALID_PARAMETERS,
                    details={"errors": len(exc.details.get("errors", []))},
                ) from None
            result = validate_route_matrix(
                matrix, self._matrix_context(call.context), self._policy, now=self.clock.now()
            )
            if not result.ok:
                raise AdapterRejectedError(
                    "the route matrix is not acceptable",
                    code=MATRIX_INVALID,
                    details={"findings": list(result.codes)},
                )
            expires = self._expiry(call.param("expires_at"), None)
            vrf = f"vrf-{matrix.poc_id}"
            if expires != matrix.expires_at or call.param("vrf", vrf) != vrf:
                raise AdapterRejectedError(
                    "expires_at and vrf must match the route matrix",
                    code=ErrorCode.INVALID_PARAMETERS,
                )
            if call.param("mtu", matrix.mtu) != matrix.mtu:
                raise AdapterRejectedError(
                    "mtu must match the matrix", code=ErrorCode.INVALID_PARAMETERS
                )
            material = self._issue_key(
                call, "site_to_site", matrix.poc_id, matrix.protocol, expires
            )
            attributes: dict[str, Any] = {
                "poc_id": matrix.poc_id,
                "matrix_hash": matrix.compute_hash(),
                "vrf": vrf,
                "expires_at": expires.isoformat(),
                "destinations": list(matrix.destination_prefixes),
                "key_id": material.key_id,
                "key_ref": material.private_key_ref,
                "default_action": "deny",
            }
        else:
            attributes = dict(existing.attributes)
            attributes.pop("request_hash", None)
        try:
            self.create(call, kind=TUNNEL, attributes=attributes, running=True)
        except Exception:
            if material is not None:
                self._drop_key(material.key_id)
            raise
        call.outputs["vrf"] = attributes["vrf"]

    def do_access_tunnel_delete(self, call: Call) -> None:
        found = self.find(call, (TUNNEL,))
        if found is None:
            call.outputs["already_absent"] = True
            return
        self._remove_credentialed(call, found, TUNNEL)

    # -- routes and DNS ---------------------------------------------------------------

    def do_access_route_assign(self, call: Call) -> None:
        owner = self.resolve(call, (GRANT, TUNNEL), name=call.typed_param("grant", str))
        (prefix,) = self._check_prefixes(call, (call.param("prefix"),))
        allowed = (
            owner.attributes.get("routes", ())
            if owner.kind == GRANT
            else owner.attributes.get("destinations", ())
        )
        net = ipaddress.ip_network(prefix)
        if not any(
            net.version == ipaddress.ip_network(a).version
            and net.subnet_of(ipaddress.ip_network(a))  # type: ignore[arg-type]
            for a in allowed
        ):
            raise AdapterRejectedError(
                "the route is not one of the grant's or tunnel's approved prefixes",
                code=ROUTE_DENIED,
                details={"violations": [f"access.route_not_assigned {prefix}"]},
            )
        self.create(
            call, kind=ROUTE, parent_id=owner.id, attributes={"prefix": prefix, "owner": owner.name}
        )

    def do_access_route_withdraw(self, call: Call) -> None:
        self._delete(call, ROUTE)

    def do_access_dns_publish(self, call: Call) -> None:
        raw = call.typed_param("address", str)
        bits = 128 if ":" in raw else 32
        (address,) = self._check_prefixes(call, (f"{raw}/{bits}",))
        attrs: dict[str, Any] = {
            "record": call.typed_param("record", str),
            "address": address.split("/")[0],
        }
        if call.param("zone", None) is not None:
            attrs["zone"] = call.typed_param("zone", str)
        self.create(call, kind=DNS, attributes=attrs)

    def do_access_dns_withdraw(self, call: Call) -> None:
        self._delete(call, DNS)

    def _delete(self, call: Call, kind: str) -> None:
        found = self.find(call, (kind,))
        if found is None:
            call.outputs["already_absent"] = True
            return
        if found.kind != kind:
            raise AdapterRejectedError(
                f"resource is not a {kind}", code=ErrorCode.INVALID_PARAMETERS
            )
        self.destroy(call, [found])

    # -- teardown order over everything (cleanup) -------------------------------------

    def destroy(self, call: Call, resources: Iterable[ProviderResource]) -> None:
        expanded: list[ProviderResource] = []
        for res in resources:
            for item in self.dependents(res):
                if item not in expanded:
                    expanded.append(item)
        if any(r.reservation_id != call.reservation_id for r in expanded):
            super().destroy(call, resources)  # refuses, removing nothing
            return
        plain = [r for r in expanded if r.kind not in _CREDENTIALED]
        credentialed = [r for r in expanded if r.kind in _CREDENTIALED]
        if plain:
            super().destroy(call, plain)
        if not credentialed:
            return
        key_ids = [str(r.attributes["key_id"]) for r in credentialed if r.attributes.get("key_id")]
        try:
            for key_id in key_ids:
                self._keys.revoke(key_id)
            super().destroy(call, credentialed)
            for key_id in key_ids:
                self._keys.destroy(key_id)
        except AdapterRejectedError:
            raise
        except AdapterFailedError:
            raise
        except Exception as exc:
            raise AdapterFailedError(
                "credential removal failed",
                code=ErrorCode.CLEANUP_FAILED,
                retryable=True,
                details={"exception": type(exc).__name__},
                operator_action="retry cleanup with a fresh idempotency key",
            ) from exc
