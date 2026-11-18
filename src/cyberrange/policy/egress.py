"""Egress policy evaluation (plan §2 non-goals, §8.1, §11 isolation; CLAUDE.md invariant 6).

Egress is default-deny. A destination is allowed only when it lies inside an approved
allowance with a matching protocol and port, and neither the destination nor the
allowance is:

* a default route (``0.0.0.0/0``, ``::/0``);
* private-wide: covering a whole RFC 1918 block (or the IPv6 ULA block ``fc00::/7``);
* over-broad: shorter than the bundle's minimum prefix length;
* reserved (loopback, link-local - including cloud metadata - multicast, ``0/8``, and
  IPv6 forms that embed an IPv4 address - mapped, compatible, NAT64, 6to4 - so IPv4
  checks cannot be bypassed through IPv6 notation);
* on the platform management/control plane;
* another tenant's address space.

Allowances must also be bounded: a concrete protocol and, for TCP/UDP, explicit ports.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from typing import Annotated

from pydantic import Field, IPvAnyNetwork, StringConstraints

from cyberrange.domain import (
    DomainModel,
    EgressRule,
    FrozenMap,
    Name,
    Plane,
    PolicyRef,
    PortNumber,
    TransportProtocol,
    canonical_hash,
)
from cyberrange.policy.bundle import EgressSettings
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision, make_decision

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

RULE_DEFAULT_DENY = "egress.default_deny"
RULE_ALLOWED = "egress.approved_prefix"
RULE_DEFAULT_ROUTE = "egress.default_route"
RULE_PRIVATE_WIDE = "egress.private_wide"
RULE_OVERBROAD = "egress.overbroad"
RULE_RESERVED = "egress.reserved_destination"
RULE_MANAGEMENT = "egress.management_plane"
RULE_CROSS_TENANT = "egress.cross_tenant"
RULE_RESTRICTED_PLANE = "egress.restricted_plane"
RULE_INVALID = "egress.invalid_destination"
RULE_TENANT_MISMATCH = "egress.tenant_mismatch"
RULE_PORT_REQUIRED = "egress.port_required"
RULE_UNBOUNDED = "egress.allowance_unbounded"
RULE_AGGREGATE = "egress.aggregate_overbroad"
RULE_ALLOWANCES_VALID = "egress.allowances_valid"

PRIVATE_WIDE_BLOCKS: tuple[Network, ...] = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
)
RESERVED_BLOCKS: tuple[Network, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/96"),  # unspecified, loopback, IPv4-compatible
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64 well-known prefix
    ipaddress.ip_network("64:ff9b:1::/48"),  # local-use NAT64
    ipaddress.ip_network("2002::/16"),  # 6to4
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)
RESTRICTED_PLANES: frozenset[Plane] = frozenset(
    {Plane.MANAGEMENT, Plane.CONTROL, Plane.EVIDENCE, Plane.ACCESS}
)


class EgressContext(DomainModel):
    """Address facts the evaluation needs, for the tenant whose range egresses."""

    tenant: Name
    approved: tuple[EgressRule, ...] = ()
    """Approved allowances (e.g. the approved topology revision's egress rules)."""
    management_prefixes: tuple[IPvAnyNetwork, ...] = ()
    """Site management/control networks, in addition to the bundle's."""
    tenant_prefixes: FrozenMap[Name, tuple[IPvAnyNetwork, ...]] = Field(default_factory=dict)
    """Address space by tenant; every other tenant's space is off limits."""


class EgressRequest(DomainModel):
    """One requested egress destination."""

    tenant: Name
    destination: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    """A canonical network (``198.51.100.0/24``) or address; parsed strictly."""
    protocol: TransportProtocol
    port: PortNumber | None = None
    destination_plane: Plane | None = None


def _overlaps(net: Network, other: Network) -> bool:
    return net.version == other.version and net.overlaps(other)  # type: ignore[arg-type]


def _subnet_of(net: Network, other: Network) -> bool:
    return net.version == other.version and net.subnet_of(other)  # type: ignore[arg-type]


def prefix_problems(
    net: Network, settings: EgressSettings, context: EgressContext
) -> list[tuple[str, str]]:
    """Every reason ``net`` can never be an egress destination (empty if none)."""
    problems: list[tuple[str, str]] = []
    if net.prefixlen == 0:
        problems.append((RULE_DEFAULT_ROUTE, f"{net} is a default route"))
    wide = [b for b in PRIVATE_WIDE_BLOCKS if _subnet_of(b, net)]
    if wide:
        problems.append((RULE_PRIVATE_WIDE, f"{net} covers the whole private block {wide[0]}"))
    minimum = settings.min_prefixlen_v4 if net.version == 4 else settings.min_prefixlen_v6
    if net.prefixlen < minimum:
        problems.append(
            (RULE_OVERBROAD, f"{net} is broader than the /{minimum} minimum for IPv{net.version}")
        )
    reserved = [b for b in RESERVED_BLOCKS if _overlaps(net, b)]
    if reserved:
        problems.append((RULE_RESERVED, f"{net} overlaps reserved range {reserved[0]}"))
    management = sorted(
        {
            *(ipaddress.ip_network(p) for p in settings.management_prefixes),
            *context.management_prefixes,
        },
        key=lambda n: (n.version, n),
    )
    hit = [m for m in management if _overlaps(net, m)]
    if hit:
        problems.append((RULE_MANAGEMENT, f"{net} overlaps management network {hit[0]}"))
    for tenant in sorted(context.tenant_prefixes):
        if tenant == context.tenant:
            continue
        if any(_overlaps(net, p) for p in context.tenant_prefixes[tenant]):
            problems.append((RULE_CROSS_TENANT, f"{net} overlaps another tenant's address space"))
            break
    return problems


def allowance_problems(
    rule: EgressRule, settings: EgressSettings, context: EgressContext
) -> list[tuple[str, str]]:
    """Every reason an allowance cannot be used (prefix problems plus boundedness)."""
    problems = prefix_problems(rule.destination, settings, context)
    if rule.protocol is TransportProtocol.ANY:
        problems.append((RULE_UNBOUNDED, f"allowance {rule.id} does not name a protocol"))
    elif rule.protocol in (TransportProtocol.TCP, TransportProtocol.UDP) and not rule.ports:
        problems.append((RULE_UNBOUNDED, f"allowance {rule.id} does not name ports"))
    return problems


def evaluate_egress(
    settings: EgressSettings,
    policy: PolicyRef,
    request: EgressRequest,
    context: EgressContext,
) -> PolicyDecision:
    """Decide one egress destination. Default deny."""
    input_hash = canonical_hash({"request": request, "context": context})
    subject = f"egress:{request.destination}"

    def decide(effect: Effect, found: list[tuple[str, str]]) -> PolicyDecision:
        return make_decision(
            kind=DecisionKind.EGRESS,
            effect=effect,
            subject=subject,
            reasons=[r for _, r in found],
            rule_ids=[i for i, _ in found],
            policy=policy,
            input_hash=input_hash,
        )

    try:
        net: Network = ipaddress.ip_network(request.destination, strict=True)
    except ValueError:
        return decide(
            Effect.DENY, [(RULE_INVALID, "destination is not a canonical network or address")]
        )
    problems: list[tuple[str, str]] = []
    if request.tenant != context.tenant:
        problems.append((RULE_TENANT_MISMATCH, "request and context name different tenants"))
    if request.destination_plane in RESTRICTED_PLANES:
        assert request.destination_plane is not None
        problems.append(
            (
                RULE_RESTRICTED_PLANE,
                f"{request.destination_plane.value} plane is never an egress destination",
            )
        )
    problems.extend(prefix_problems(net, settings, context))
    if request.protocol is TransportProtocol.ANY:
        problems.append((RULE_PORT_REQUIRED, "egress must name a concrete protocol"))
    elif request.protocol is not TransportProtocol.ICMP and request.port is None:
        problems.append((RULE_PORT_REQUIRED, f"{request.protocol.value} egress must name a port"))
    if problems:
        return decide(Effect.DENY, problems)

    unusable: list[tuple[str, str]] = []
    for rule in context.approved:
        if not _subnet_of(net, rule.destination) or rule.protocol is not request.protocol:
            continue
        if request.protocol is not TransportProtocol.ICMP and request.port not in rule.ports:
            continue
        rule_problems = allowance_problems(rule, settings, context)
        if rule_problems:
            unusable.extend(
                (rid, f"approved allowance {rule.id} is unusable: {reason}")
                for rid, reason in rule_problems
            )
            continue
        return decide(
            Effect.ALLOW,
            [(RULE_ALLOWED, f"{net} {request.protocol.value} is inside allowance {rule.id}")],
        )
    return decide(
        Effect.DENY,
        [
            (RULE_DEFAULT_DENY, f"no approved allowance covers {net} {request.protocol.value}"),
            *unusable,
        ],
    )


def evaluate_egress_rules(
    settings: EgressSettings,
    policy: PolicyRef,
    rules: Sequence[EgressRule],
    context: EgressContext,
) -> PolicyDecision:
    """Decide whether a set of allowances (e.g. a topology's egress policy) is acceptable.

    Each allowance must pass :func:`allowance_problems`, and together they must not
    aggregate to anything broader than the minimum prefix length.
    """
    ordered = tuple(sorted(rules, key=lambda r: r.id))
    input_hash = canonical_hash({"rules": list(ordered), "context": context})
    problems: list[tuple[str, str]] = []
    for rule in ordered:
        problems.extend(allowance_problems(rule, settings, context))
    for version, minimum in ((4, settings.min_prefixlen_v4), (6, settings.min_prefixlen_v6)):
        nets = sorted({r.destination for r in ordered if r.destination.version == version})
        for aggregate in ipaddress.collapse_addresses(nets):  # type: ignore[type-var]
            if aggregate.prefixlen < minimum:
                problems.append(
                    (
                        RULE_AGGREGATE,
                        f"allowances together cover {aggregate}, broader than /{minimum}",
                    )
                )
    if problems:
        return make_decision(
            kind=DecisionKind.EGRESS,
            effect=Effect.DENY,
            subject="egress:allowances",
            reasons=[r for _, r in problems],
            rule_ids=[i for i, _ in problems],
            policy=policy,
            input_hash=input_hash,
        )
    return make_decision(
        kind=DecisionKind.EGRESS,
        effect=Effect.ALLOW,
        subject="egress:allowances",
        reasons=[f"{len(ordered)} allowance(s) are exact and bounded"],
        rule_ids=[RULE_ALLOWANCES_VALID],
        policy=policy,
        input_hash=input_hash,
    )
