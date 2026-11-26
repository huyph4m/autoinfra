"""Simulated tunnel dataplane behind a protocol, with fault injection for tests.

Nothing here touches an interface: :class:`InMemoryTunnelBackend` only records what a real
backend (VRF, peer, firewall, route advertisement) would hold, so teardown and validation
can be proven against it.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Protocol

from cyberrange.access.matrix import RouteMatrix
from cyberrange.domain import DomainModel, InvariantViolationError, TransportProtocol


class FirewallRule(DomainModel):
    id: str
    action: str
    source: str
    destination: str
    protocol: TransportProtocol = TransportProtocol.ANY
    ports: tuple[int, ...] = ()
    bandwidth_mbps: int | None = None
    rate_limit_pps: int | None = None


DEFAULT_DENY_ID = "deny-all"


def rules_for(matrix: RouteMatrix) -> tuple[FirewallRule, ...]:
    """One allow rule per matrix entry, then a final default deny."""
    rules = [
        FirewallRule(
            id=f"allow-{i:03d}",
            action="allow",
            source=e.source_prefix,
            destination=e.destination_prefix,
            protocol=e.protocol,
            ports=e.ports,
            bandwidth_mbps=e.bandwidth_mbps or matrix.bandwidth_limit_mbps,
            rate_limit_pps=e.rate_limit_pps or matrix.rate_limit_pps,
        )
        for i, e in enumerate(matrix.entries)
    ]
    rules.append(FirewallRule(id=DEFAULT_DENY_ID, action="deny", source="any", destination="any"))
    return tuple(rules)


class TunnelBackend(Protocol):
    def create_vrf(self, tunnel_id: str, vrf: str) -> None: ...
    def delete_vrf(self, tunnel_id: str) -> None: ...
    def install_peer(self, tunnel_id: str, *, key_id: str, peer_public_key: str | None) -> None: ...
    def remove_peer(self, tunnel_id: str) -> None: ...
    def install_firewall_rules(self, tunnel_id: str, rules: Sequence[FirewallRule]) -> None: ...
    def firewall_rules(self, tunnel_id: str) -> tuple[FirewallRule, ...]: ...
    def remove_firewall_rules(self, tunnel_id: str) -> None: ...
    def announce_route(self, tunnel_id: str, prefix: str) -> None: ...
    def withdraw_route(self, tunnel_id: str, prefix: str) -> None: ...
    def advertised_routes(self, tunnel_id: str) -> tuple[str, ...]: ...
    def source_validation_enabled(self, tunnel_id: str) -> bool: ...
    def probe_health(self, tunnel_id: str) -> bool: ...
    def measure_mtu(self, tunnel_id: str) -> int: ...
    def reachable_prefixes(self, tunnel_id: str) -> tuple[str, ...]: ...
    def remaining_paths(self, tunnel_id: str) -> tuple[str, ...]: ...


class InMemoryTunnelBackend:
    """Records dataplane state. ``calls`` is the ordered operation log; ``fail`` makes the
    next calls of an operation raise; ``leak`` simulates an unapproved reachable prefix."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.calls: list[str] = log if log is not None else []
        self._vrf: dict[str, str] = {}
        self._peer: dict[str, str] = {}
        self._rules: dict[str, tuple[FirewallRule, ...]] = {}
        self._routes: dict[str, list[str]] = {}
        self._fail: dict[str, int] = {}
        self.leaks: dict[str, list[str]] = {}
        self.mtu = 1420
        self.healthy = True
        self.source_validation = True
        self._lock = threading.RLock()

    def fail(self, operation: str, times: int = 1) -> None:
        self._fail[operation] = times

    def _enter(self, operation: str, detail: str = "") -> None:
        with self._lock:
            self.calls.append(f"dataplane.{operation}{':' + detail if detail else ''}")
            if self._fail.get(operation, 0) > 0:
                self._fail[operation] -= 1
                raise InvariantViolationError(
                    "injected dataplane failure", code="injected_dataplane_failure"
                )

    def create_vrf(self, tunnel_id: str, vrf: str) -> None:
        self._enter("create_vrf")
        self._vrf[tunnel_id] = vrf

    def delete_vrf(self, tunnel_id: str) -> None:
        self._enter("delete_vrf")
        self._vrf.pop(tunnel_id, None)

    def install_peer(self, tunnel_id: str, *, key_id: str, peer_public_key: str | None) -> None:
        self._enter("install_peer")
        self._peer[tunnel_id] = key_id

    def remove_peer(self, tunnel_id: str) -> None:
        self._enter("remove_peer")
        self._peer.pop(tunnel_id, None)

    def install_firewall_rules(self, tunnel_id: str, rules: Sequence[FirewallRule]) -> None:
        self._enter("install_firewall_rules")
        self._rules[tunnel_id] = tuple(rules)

    def firewall_rules(self, tunnel_id: str) -> tuple[FirewallRule, ...]:
        return self._rules.get(tunnel_id, ())

    def remove_firewall_rules(self, tunnel_id: str) -> None:
        self._enter("remove_firewall_rules")
        self._rules.pop(tunnel_id, None)

    def announce_route(self, tunnel_id: str, prefix: str) -> None:
        self._enter("announce_route", prefix)
        routes = self._routes.setdefault(tunnel_id, [])
        if prefix not in routes:
            routes.append(prefix)

    def withdraw_route(self, tunnel_id: str, prefix: str) -> None:
        self._enter("withdraw_route", prefix)
        routes = self._routes.get(tunnel_id, [])
        if prefix in routes:
            routes.remove(prefix)

    def advertised_routes(self, tunnel_id: str) -> tuple[str, ...]:
        return tuple(sorted(self._routes.get(tunnel_id, [])))

    def source_validation_enabled(self, tunnel_id: str) -> bool:
        return self.source_validation

    def probe_health(self, tunnel_id: str) -> bool:
        return self.healthy and tunnel_id in self._peer

    def measure_mtu(self, tunnel_id: str) -> int:
        return self.mtu

    def reachable_prefixes(self, tunnel_id: str) -> tuple[str, ...]:
        if tunnel_id not in self._peer:
            return ()
        return tuple(sorted({*self._routes.get(tunnel_id, []), *self.leaks.get(tunnel_id, [])}))

    def remaining_paths(self, tunnel_id: str) -> tuple[str, ...]:
        out = [f"route:{p}" for p in self.advertised_routes(tunnel_id)]
        if tunnel_id in self._peer:
            out += [f"leak:{p}" for p in self.leaks.get(tunnel_id, [])]
            out.append("peer")
        if self._rules.get(tunnel_id):
            out.append("firewall_rules")
        if tunnel_id in self._vrf:
            out.append("vrf")
        return tuple(sorted(out))
