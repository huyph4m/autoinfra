"""Route policy for user access (plan §8.1, §10.2; safety invariant 6).

Routes are *derived from the reservation*: the grant's targets (assigned jump host or lab
segment) map to the prefixes allocated for them in the :class:`ReservationAccessScope`. The
role never widens them. Every candidate prefix, derived or explicitly requested, must pass
the shared egress prefix rules (``cyberrange.policy.prefix_problems``: no default route, no
private-wide or over-broad prefix, no reserved range, no management plane, no other
tenant's space) and an explicit requested route must lie inside a prefix assigned to one of
the grant's targets. Anything else is a rejection with no override path.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Sequence
from typing import Annotated

from pydantic import Field

from cyberrange.access.models import AssignedRoute, Network, ReservationAccessScope, TargetRoute
from cyberrange.domain import AccessGrantSpec, DomainModel
from cyberrange.policy import EgressContext, EgressSettings, PolicyBundle, prefix_problems

RULE_TARGET_UNKNOWN = "access.target_unknown"
RULE_TARGET_NOT_ASSIGNABLE = "access.target_not_assignable"
RULE_NOT_ASSIGNED = "access.route_not_assigned"
RULE_INVALID_PREFIX = "access.invalid_prefix"
RULE_TOO_MANY_ROUTES = "access.too_many_routes"
RULE_BANDWIDTH = "access.bandwidth_limit"
RULE_TTL = "access.ttl_limit"


class RouteViolation(DomainModel):
    code: str
    prefix: str
    reason: str


class AccessPolicy(DomainModel):
    """Limits for user grants. ``egress`` carries the prefix minimums of the policy bundle."""

    egress: EgressSettings = EgressSettings()
    max_routes_per_grant: Annotated[int, Field(ge=1, le=256)] = 16
    default_bandwidth_mbps: Annotated[int, Field(ge=1, le=10_000)] = 20
    max_bandwidth_mbps: Annotated[int, Field(ge=1, le=10_000)] = 100
    default_ttl_seconds: Annotated[int, Field(ge=60, le=86_400)] = 4 * 3600
    max_ttl_seconds: Annotated[int, Field(ge=60, le=86_400)] = 8 * 3600
    mtu: Annotated[int, Field(ge=576, le=9000)] = 1380
    require_mfa: bool = True

    @classmethod
    def from_bundle(cls, bundle: PolicyBundle) -> AccessPolicy:
        """The default limits with the egress minimums of ``bundle``."""
        return cls(egress=bundle.egress)


def _egress_context(scope: ReservationAccessScope) -> EgressContext:
    return EgressContext(
        tenant=scope.tenant,
        management_prefixes=tuple(ipaddress.ip_network(p) for p in scope.management_prefixes),
        tenant_prefixes={
            tenant: tuple(ipaddress.ip_network(p) for p in prefixes)
            for tenant, prefixes in scope.tenant_prefixes.items()
        },
    )


def _prefix_violations(
    prefix: str, policy: AccessPolicy, scope: ReservationAccessScope
) -> list[RouteViolation]:
    try:
        net = ipaddress.ip_network(prefix, strict=True)
    except ValueError:
        return [
            RouteViolation(
                code=RULE_INVALID_PREFIX,
                prefix=str(prefix)[:64],
                reason="not a canonical IP network",
            )
        ]
    return [
        RouteViolation(code=code, prefix=str(net), reason=reason)
        for code, reason in prefix_problems(net, policy.egress, _egress_context(scope))
    ]


def derive_routes(
    scope: ReservationAccessScope, spec: AccessGrantSpec, policy: AccessPolicy
) -> tuple[tuple[AssignedRoute, ...], tuple[RouteViolation, ...]]:
    """Routes for ``spec.targets`` from the reservation, and every violation found.

    A target the scope does not allocate, or one whose allocated prefix breaks the prefix
    rules (e.g. lives in a management network), is a violation: the grant is refused
    rather than issued without it.
    """
    routes: list[AssignedRoute] = []
    violations: list[RouteViolation] = []
    for target in spec.targets:
        allocated: Sequence[TargetRoute] = scope.targets.get(target, ())
        if not allocated:
            violations.append(
                RouteViolation(
                    code=RULE_TARGET_UNKNOWN,
                    prefix="-",
                    reason=f"target {target!r} has no route allocated in this reservation",
                )
            )
            continue
        for item in allocated:
            found = _prefix_violations(item.prefix, policy, scope)
            violations.extend(found)
            if not found:
                routes.append(
                    AssignedRoute(
                        prefix=item.prefix,
                        target=target,
                        ports=item.ports,
                        protocol=item.protocol,
                    )
                )
    if len(routes) > policy.max_routes_per_grant:
        violations.append(
            RouteViolation(
                code=RULE_TOO_MANY_ROUTES,
                prefix="-",
                reason=f"more than {policy.max_routes_per_grant} routes",
            )
        )
    return tuple(routes), tuple(violations)


def narrow_to_requested(
    assigned: Sequence[AssignedRoute],
    requested: Iterable[str],
    policy: AccessPolicy,
    scope: ReservationAccessScope,
) -> tuple[tuple[AssignedRoute, ...], tuple[RouteViolation, ...]]:
    """Restrict ``assigned`` to explicitly requested prefixes.

    Each requested prefix must pass the prefix rules and lie inside a prefix already
    assigned for one of the grant's targets; the result holds exactly the requested
    prefixes. Asking for management, cross-tenant, default or unassigned routes is a
    violation.
    """
    chosen: dict[tuple[str, str], AssignedRoute] = {}
    violations: list[RouteViolation] = []
    for raw in requested:
        found = _prefix_violations(raw, policy, scope)
        violations.extend(found)
        if found:
            continue
        net = ipaddress.ip_network(raw, strict=True)
        owner = next(
            (r for r in assigned if _subnet(net, ipaddress.ip_network(r.prefix))),
            None,
        )
        if owner is None:
            violations.append(
                RouteViolation(
                    code=RULE_NOT_ASSIGNED,
                    prefix=str(net),
                    reason="not inside a prefix assigned to the grant's targets",
                )
            )
            continue
        chosen[(owner.target, str(net))] = AssignedRoute(
            prefix=str(net), target=owner.target, ports=owner.ports, protocol=owner.protocol
        )
    return tuple(chosen.values()), tuple(violations)


def _subnet(net: Network, other: Network) -> bool:
    return net.version == other.version and net.subnet_of(other)  # type: ignore[arg-type]
