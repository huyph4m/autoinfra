"""Site-to-site route matrix and its validation (plan §8.2, §10.5; safety invariant 6).

The matrix is the approved contract between the two network teams: exact source and
destination prefixes, protocols and ports, bandwidth and rate limits, DNS behaviour, MTU,
NAT design, ownership, maintenance window, expiry and stop authority. Parsing only checks
shape; :func:`validate_route_matrix` decides acceptability and returns *every* finding, so a
reviewer sees all problems at once. A matrix with any finding is never realised.

Rules (finding codes):

* ``matrix.default_route`` - a default route (``0.0.0.0/0``, ``::/0``) as source or destination.
* ``matrix.overbroad_prefix`` - shorter than the bundle minimum, or a whole private block;
  ``matrix.aggregate_overbroad`` - entries that together collapse into one;
  ``matrix.reserved_prefix`` - loopback, link-local, multicast and the like;
  ``matrix.management_prefix`` - overlaps a management/control network.
* ``matrix.overlap_unhandled`` - a remote source prefix overlaps the range's own space or any
  tenant's space and no source-NAT design covers it (``matrix.nat_invalid`` when the design
  itself is unusable).
* ``matrix.destination_outside_range`` / ``matrix.destination_forbidden`` - a destination must
  lie inside the reservation's range space and never overlap another tenant's.
* ``matrix.protocol_unbounded`` / ``matrix.ports_missing`` / ``matrix.ports_not_allowed`` -
  every entry names a concrete protocol, and ports for TCP/UDP.
* ``matrix.bandwidth_missing`` / ``matrix.rate_limit_missing`` - limits per entry or matrix-wide.
* ``matrix.mtu_invalid``, ``matrix.dns_invalid``.
* ``matrix.expiry_missing`` / ``matrix.expiry_in_past`` / ``matrix.expiry_outside_window`` /
  ``matrix.window_outside_reservation`` / ``matrix.stop_authority_missing`` /
  ``matrix.tenant_mismatch`` / ``matrix.duplicate_entry``.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.access.errors import RouteMatrixInvalid
from cyberrange.access.models import Address, Network, Prefix, ReservationAccessScope
from cyberrange.access.route_policy import AccessPolicy
from cyberrange.domain import (
    DomainModel,
    EntityId,
    FrozenMap,
    Name,
    PortNumber,
    TimeWindow,
    TransportProtocol,
    UtcDatetime,
    VpnProtocol,
    ensure_utc,
)
from cyberrange.policy import (
    EgressContext,
    prefix_problems,
)
from cyberrange.policy.egress import (
    RULE_DEFAULT_ROUTE,
    RULE_MANAGEMENT,
    RULE_OVERBROAD,
    RULE_PRIVATE_WIDE,
    RULE_RESERVED,
)

F_DEFAULT_ROUTE = "matrix.default_route"
F_OVERBROAD = "matrix.overbroad_prefix"
F_AGGREGATE = "matrix.aggregate_overbroad"
F_RESERVED = "matrix.reserved_prefix"
F_MANAGEMENT = "matrix.management_prefix"
F_OVERLAP = "matrix.overlap_unhandled"
F_NAT_INVALID = "matrix.nat_invalid"
F_DEST_OUTSIDE = "matrix.destination_outside_range"
F_DEST_FORBIDDEN = "matrix.destination_forbidden"
F_PROTOCOL = "matrix.protocol_unbounded"
F_PORTS_MISSING = "matrix.ports_missing"
F_PORTS_NOT_ALLOWED = "matrix.ports_not_allowed"
F_BANDWIDTH = "matrix.bandwidth_missing"
F_RATE = "matrix.rate_limit_missing"
F_MTU = "matrix.mtu_invalid"
F_DNS = "matrix.dns_invalid"
F_EXPIRY_MISSING = "matrix.expiry_missing"
F_EXPIRY_PAST = "matrix.expiry_in_past"
F_EXPIRY_WINDOW = "matrix.expiry_outside_window"
F_WINDOW = "matrix.window_outside_reservation"
F_STOP_AUTHORITY = "matrix.stop_authority_missing"
F_TENANT = "matrix.tenant_mismatch"
F_DUPLICATE = "matrix.duplicate_entry"

_RULE_TO_FINDING = {
    RULE_DEFAULT_ROUTE: F_DEFAULT_ROUTE,
    RULE_PRIVATE_WIDE: F_OVERBROAD,
    RULE_OVERBROAD: F_OVERBROAD,
    RULE_RESERVED: F_RESERVED,
    RULE_MANAGEMENT: F_MANAGEMENT,
}


class DnsMode(StrEnum):
    NONE = "none"
    """No DNS crosses the tunnel (an explicit statement, not an omission)."""
    FORWARD = "forward"
    PRIVATE_ZONE = "private_zone"


class DnsPolicy(DomainModel):
    mode: DnsMode
    servers: tuple[Address, ...] = ()
    zones: tuple[Name, ...] = ()

    @model_validator(mode="after")
    def _servers(self) -> DnsPolicy:
        if self.mode is DnsMode.NONE and (self.servers or self.zones):
            raise PydanticCustomError(
                "dns_none_with_servers", "mode none takes no servers or zones"
            )
        if self.mode is not DnsMode.NONE and not self.servers:
            raise PydanticCustomError("dns_servers_required", "this DNS mode needs servers")
        return self


class NatDesign(DomainModel):
    """Source NAT of remote-enclave addresses that collide with range or tenant space."""

    original: Prefix
    translated: Prefix


class RouteEntry(DomainModel):
    """One permitted flow: exact prefixes, protocol, ports and limits."""

    source_prefix: Prefix
    destination_prefix: Prefix
    protocol: TransportProtocol
    ports: tuple[PortNumber, ...] = ()
    bandwidth_mbps: Annotated[int, Field(ge=1, le=100_000)] | None = None
    rate_limit_pps: Annotated[int, Field(ge=1, le=100_000_000)] | None = None

    @field_validator("ports")
    @classmethod
    def _sorted(cls, ports: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(sorted(set(ports)))


class RouteMatrix(DomainModel):
    """The approved route matrix of one POC tunnel."""

    poc_id: EntityId
    tenant: Name
    protocol: VpnProtocol
    entries: tuple[RouteEntry, ...] = Field(min_length=1)
    dns: DnsPolicy
    mtu: Annotated[int, Field(ge=576, le=9000)]
    nat: tuple[NatDesign, ...] = ()
    owner: Name
    """Owner of the range-side prefixes."""
    remote_owner: Name
    """Owner of the remote enclave prefixes."""
    window: TimeWindow
    """The maintenance window the tunnel may carry traffic in."""
    expires_at: UtcDatetime | None = None
    stop_authority: tuple[Name, ...] = ()
    bandwidth_limit_mbps: Annotated[int, Field(ge=1, le=100_000)] | None = None
    rate_limit_pps: Annotated[int, Field(ge=1, le=100_000_000)] | None = None

    @field_validator("entries")
    @classmethod
    def _sort_entries(cls, entries: tuple[RouteEntry, ...]) -> tuple[RouteEntry, ...]:
        return tuple(
            sorted(entries, key=lambda e: (e.source_prefix, e.destination_prefix, e.protocol))
        )

    @field_validator("stop_authority")
    @classmethod
    def _authority(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(names)))

    @property
    def destination_prefixes(self) -> tuple[str, ...]:
        return tuple(sorted({e.destination_prefix for e in self.entries}))

    @property
    def source_prefixes(self) -> tuple[str, ...]:
        return tuple(sorted({e.source_prefix for e in self.entries}))


class MatrixFinding(DomainModel):
    code: str
    path: str
    reason: str


class MatrixContext(DomainModel):
    """Address and time facts the validation needs."""

    tenant: Name
    reservation_window: TimeWindow
    range_prefixes: tuple[Prefix, ...] = ()
    management_prefixes: tuple[Prefix, ...] = ()
    tenant_prefixes: FrozenMap[Name, tuple[Prefix, ...]] = Field(default_factory=dict)
    """Address space of every tenant at the site, including this one."""

    @classmethod
    def from_scope(cls, scope: ReservationAccessScope) -> MatrixContext:
        return cls(
            tenant=scope.tenant,
            reservation_window=scope.window,
            range_prefixes=scope.range_prefixes,
            management_prefixes=scope.management_prefixes,
            tenant_prefixes=dict(scope.tenant_prefixes),
        )


class MatrixValidation(DomainModel):
    findings: tuple[MatrixFinding, ...]

    @property
    def ok(self) -> bool:
        return not self.findings

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(sorted({f.code for f in self.findings}))

    def require(self) -> None:
        """Raise :class:`RouteMatrixInvalid` carrying every finding if there are any."""
        if self.findings:
            raise RouteMatrixInvalid(
                "the route matrix is not acceptable",
                details={"findings": [f.to_data() for f in self.findings]},
            )


def _nets(values: Iterable[str]) -> list[Network]:
    return [ipaddress.ip_network(v) for v in values]


def _overlaps(a: Network, b: Network) -> bool:
    return a.version == b.version and a.overlaps(b)  # type: ignore[arg-type]


def _inside(a: Network, b: Network) -> bool:
    return a.version == b.version and a.subnet_of(b)  # type: ignore[arg-type]


def validate_route_matrix(
    matrix: RouteMatrix, context: MatrixContext, policy: AccessPolicy, *, now: datetime
) -> MatrixValidation:
    """Every reason ``matrix`` cannot be realised (empty findings means acceptable)."""
    found: list[MatrixFinding] = []

    def add(code: str, path: str, reason: str) -> None:
        found.append(MatrixFinding(code=code, path=path, reason=reason))

    now = ensure_utc(now)
    if matrix.tenant != context.tenant:
        add(F_TENANT, "tenant", "the matrix names another tenant than the reservation's")

    egress = EgressContext(
        tenant=context.tenant,
        management_prefixes=tuple(_nets(context.management_prefixes)),
    )
    own_space = _nets(context.range_prefixes)
    all_tenant_space = [
        net for prefixes in context.tenant_prefixes.values() for net in _nets(prefixes)
    ]
    other_tenant_space = [
        net
        for tenant, prefixes in context.tenant_prefixes.items()
        if tenant != context.tenant
        for net in _nets(prefixes)
    ]
    collide_with = [*own_space, *all_tenant_space]

    def prefix_findings(prefix: str, path: str) -> bool:
        problems = prefix_problems(ipaddress.ip_network(prefix), policy.egress, egress)
        for rule, reason in problems:
            add(_RULE_TO_FINDING.get(rule, F_OVERBROAD), path, reason)
        return bool(problems)

    # NAT designs: each must itself be a usable, non-colliding prefix.
    usable_nat: list[NatDesign] = []
    for i, nat in enumerate(matrix.nat):
        bad = prefix_findings(nat.translated, f"nat[{i}].translated")
        bad = prefix_findings(nat.original, f"nat[{i}].original") or bad
        translated = ipaddress.ip_network(nat.translated)
        if any(
            _overlaps(translated, n) for n in [*collide_with, *_nets(context.management_prefixes)]
        ):
            add(
                F_NAT_INVALID,
                f"nat[{i}]",
                "the translated prefix collides with range or tenant space",
            )
            bad = True
        original = ipaddress.ip_network(nat.original)
        if original.version != translated.version or translated.prefixlen > original.prefixlen:
            add(
                F_NAT_INVALID,
                f"nat[{i}]",
                "the translated prefix must be the same family and no smaller than the original",
            )
            bad = True
        if not bad:
            usable_nat.append(nat)

    seen: set[tuple[str, str, str, tuple[int, ...]]] = set()
    for i, entry in enumerate(matrix.entries):
        base = f"entries[{i}]"
        src = ipaddress.ip_network(entry.source_prefix)
        dst = ipaddress.ip_network(entry.destination_prefix)
        prefix_findings(entry.source_prefix, f"{base}.source_prefix")
        prefix_findings(entry.destination_prefix, f"{base}.destination_prefix")

        # Remote source collisions need a covering, usable source-NAT design.
        if any(_overlaps(src, n) for n in collide_with):
            covered = any(_inside(src, ipaddress.ip_network(n.original)) for n in usable_nat)
            if not covered:
                add(
                    F_OVERLAP,
                    f"{base}.source_prefix",
                    "the source overlaps range or tenant address space and no NAT design covers it",
                )
        # Destinations are the range's own protected workloads.
        if not any(_inside(dst, n) for n in own_space):
            add(
                F_DEST_OUTSIDE,
                f"{base}.destination_prefix",
                "the destination is not inside the reservation's range address space",
            )
        if any(_overlaps(dst, n) for n in other_tenant_space):
            add(
                F_DEST_FORBIDDEN,
                f"{base}.destination_prefix",
                "the destination overlaps another tenant's address space",
            )
        if entry.protocol is TransportProtocol.ANY:
            add(F_PROTOCOL, f"{base}.protocol", "name a concrete protocol")
        elif entry.protocol is TransportProtocol.ICMP:
            if entry.ports:
                add(F_PORTS_NOT_ALLOWED, f"{base}.ports", "ICMP entries take no ports")
        elif not entry.ports:
            add(F_PORTS_MISSING, f"{base}.ports", "TCP/UDP entries name their ports")
        if entry.bandwidth_mbps is None and matrix.bandwidth_limit_mbps is None:
            add(F_BANDWIDTH, f"{base}.bandwidth_mbps", "no bandwidth limit for this entry")
        if entry.rate_limit_pps is None and matrix.rate_limit_pps is None:
            add(F_RATE, f"{base}.rate_limit_pps", "no rate limit for this entry")
        key = (entry.source_prefix, entry.destination_prefix, entry.protocol.value, entry.ports)
        if key in seen:
            add(F_DUPLICATE, base, "the same flow is listed twice")
        seen.add(key)

    # Entries must not add up to something broad.
    for label, prefixes in (
        ("source", [ipaddress.ip_network(p) for p in matrix.source_prefixes]),
        ("destination", [ipaddress.ip_network(p) for p in matrix.destination_prefixes]),
    ):
        for version, minimum in (
            (4, policy.egress.min_prefixlen_v4),
            (6, policy.egress.min_prefixlen_v6),
        ):
            nets = sorted(n for n in prefixes if n.version == version)
            for aggregate in ipaddress.collapse_addresses(nets):  # type: ignore[type-var]
                if aggregate.prefixlen < minimum and aggregate.prefixlen > 0:
                    add(
                        F_AGGREGATE,
                        label,
                        f"the {label} prefixes together cover {aggregate}, broader than /{minimum}",
                    )

    if not 1280 <= matrix.mtu <= 9000:
        add(F_MTU, "mtu", "the tunnel MTU must be between 1280 and 9000")

    if matrix.expires_at is None:
        add(F_EXPIRY_MISSING, "expires_at", "the matrix has no expiry")
    else:
        if matrix.expires_at <= now:
            add(F_EXPIRY_PAST, "expires_at", "the expiry is not in the future")
        if not matrix.window.start < matrix.expires_at <= matrix.window.end:
            add(
                F_EXPIRY_WINDOW,
                "expires_at",
                "the expiry must fall inside the maintenance window",
            )
    if not context.reservation_window.covers(matrix.window):
        add(F_WINDOW, "window", "the maintenance window is not inside the reservation window")
    if not matrix.stop_authority:
        add(F_STOP_AUTHORITY, "stop_authority", "no named stop authority")
    return MatrixValidation(findings=tuple(found))
