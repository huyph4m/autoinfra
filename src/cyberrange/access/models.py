"""Models of the access package: scope, grants, sessions, quarantine, rendered configs.

All are frozen. Prefixes are canonical network strings (strictly parsed, host bits clear)
so equality and hashing never depend on spelling.
"""

from __future__ import annotations

import ipaddress
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.access.keys import SecretRefText
from cyberrange.domain import (
    AccessGrantSpec,
    AccessKind,
    ContentHash,
    CorrelationId,
    DomainModel,
    EntityId,
    FrozenMap,
    Name,
    PortNumber,
    ReservationId,
    Role,
    TimeWindow,
    TransportProtocol,
    UtcDatetime,
    VpnProtocol,
)

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def canonical_prefix(value: str) -> str:
    """The canonical text of a network; host bits set or a bad value is a rejection."""
    try:
        return str(ipaddress.ip_network(value, strict=True))
    except (ValueError, TypeError):
        raise PydanticCustomError(
            "invalid_prefix", "must be a canonical IP network such as 10.0.0.0/24"
        ) from None


def canonical_address(value: str) -> str:
    try:
        return str(ipaddress.ip_address(value))
    except (ValueError, TypeError):
        raise PydanticCustomError("invalid_address", "must be an IP address") from None


Prefix = Annotated[str, AfterValidator(canonical_prefix)]
Address = Annotated[str, AfterValidator(canonical_address)]
ReasonText = Annotated[
    str,
    StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.,:;()/-]*$"),
]
"""Short operator-supplied reason: plain words only, so it can never carry a credential."""


class TargetRoute(DomainModel):
    """One routable destination of a topology node, as allocated for the reservation."""

    node: Name
    prefix: Prefix
    ports: tuple[PortNumber, ...] = ()
    protocol: TransportProtocol = TransportProtocol.ANY

    @field_validator("ports")
    @classmethod
    def _sorted(cls, ports: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(sorted(set(ports)))


class AssignedRoute(DomainModel):
    """A route a grant may use: an exact prefix assigned for one target node."""

    prefix: Prefix
    target: Name
    ports: tuple[PortNumber, ...] = ()
    protocol: TransportProtocol = TransportProtocol.ANY

    @field_validator("ports")
    @classmethod
    def _sorted(cls, ports: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(sorted(set(ports)))


class ReservationAccessScope(DomainModel):
    """Everything the access service may use for one reservation.

    Built from the approved reservation and its topology (``scope.build_scope``), never from
    the caller's role: ``targets`` are the nodes (jump hosts, lab segments) that grants may
    reach and the prefixes allocated to them.
    """

    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    window: TimeWindow
    approved: bool
    requested_grants: tuple[AccessGrantSpec, ...] = ()
    targets: FrozenMap[Name, tuple[TargetRoute, ...]] = Field(default_factory=dict)
    client_pool: Prefix
    """Access-plane address pool client tunnel addresses are taken from (one per grant)."""
    dns: tuple[Address, ...] = ()
    management_prefixes: tuple[Prefix, ...] = ()
    tenant_prefixes: FrozenMap[Name, tuple[Prefix, ...]] = Field(default_factory=dict)
    """Address space of every tenant at the site (other tenants' space is off limits)."""
    range_prefixes: tuple[Prefix, ...] = ()
    """The reservation's own lab address space (used by site-to-site validation)."""


class GrantStatus(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"
    EXPIRED = "expired"


class AccessGrant(DomainModel):
    """An individual, time-bound VPN grant bound to identity, reservation, tenant, routes."""

    id: EntityId
    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    identity: Name
    role: Role
    kind: AccessKind = AccessKind.USER_VPN
    protocol: VpnProtocol
    targets: tuple[Name, ...] = Field(min_length=1)
    routes: tuple[AssignedRoute, ...] = Field(min_length=1)
    client_address: Prefix
    key_id: Name
    private_key_ref: SecretRefText
    public_key: Annotated[str, StringConstraints(min_length=1, max_length=400)]
    psk_ref: SecretRefText | None = None
    cert_ref: SecretRefText | None = None
    dns: tuple[Address, ...] = ()
    mtu: Annotated[int, Field(ge=576, le=9000)] = 1380
    bandwidth_limit_mbps: Annotated[int, Field(ge=1, le=10_000)]
    source_address_validation: bool = True
    """The gateway accepts only ``client_address`` from this peer. Always on."""
    issued_at: UtcDatetime
    expires_at: UtcDatetime
    status: GrantStatus = GrantStatus.ACTIVE
    revoked_at: UtcDatetime | None = None
    end_reason: ReasonText | None = None
    credentials_revoked: bool = False
    """True once the key provider confirmed revoke and destroy of this grant's keys."""

    @field_validator("targets")
    @classmethod
    def _sorted_targets(cls, targets: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(targets)))

    @field_validator("routes")
    @classmethod
    def _sorted_routes(cls, routes: tuple[AssignedRoute, ...]) -> tuple[AssignedRoute, ...]:
        return tuple(sorted(routes, key=lambda r: (r.target, r.prefix)))

    @model_validator(mode="after")
    def _consistent(self) -> AccessGrant:
        if not self.source_address_validation:
            raise PydanticCustomError(
                "source_validation_required", "source-address validation cannot be disabled"
            )
        if self.expires_at <= self.issued_at:
            raise PydanticCustomError("grant_window", "expires_at must be after issued_at")
        net = ipaddress.ip_network(self.client_address)
        if net.prefixlen != net.max_prefixlen:
            raise PydanticCustomError(
                "client_address_not_host", "a client address is a single host (/32 or /128)"
            )
        return self

    def is_active_at(self, moment: datetime) -> bool:
        return self.status is GrantStatus.ACTIVE and self.issued_at <= moment < self.expires_at

    @property
    def route_prefixes(self) -> tuple[str, ...]:
        return tuple(r.prefix for r in self.routes)


class AccessSession(DomainModel):
    """One VPN session of a grant (login and connection are recorded, never the traffic)."""

    id: EntityId
    grant_id: EntityId
    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    identity: Name
    peer_address: Address
    mfa_verified: bool
    started_at: UtcDatetime
    ended_at: UtcDatetime | None = None
    end_reason: ReasonText | None = None

    @property
    def is_open(self) -> bool:
        return self.ended_at is None


class QuarantineRecord(DomainModel):
    """A reservation's access is quarantined: no new grants or sessions until lifted.

    Quarantine touches access only; compute, evidence and audit are left exactly as they
    are (plan §10.2 safeguards)."""

    reservation_id: ReservationId
    tenant: Name | None
    correlation_id: CorrelationId
    actor: Name
    reason: ReasonText
    quarantined_at: UtcDatetime
    lifted_at: UtcDatetime | None = None
    lifted_by: Name | None = None
    lift_reason: ReasonText | None = None

    @property
    def active(self) -> bool:
        return self.lifted_at is None


class GatewaySettings(DomainModel):
    """Public settings of the access gateway a client config points at."""

    endpoint: Annotated[
        str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}:[0-9]{1,5}$")
    ]
    server_public_key: Annotated[str, StringConstraints(min_length=1, max_length=400)]
    server_name: Name = "access-gw"
    """Expected server certificate name (OpenVPN ``verify-x509-name``)."""
    ca_ref: SecretRefText | None = None
    tls_crypt_ref: SecretRefText | None = None


class RenderedConfig(DomainModel):
    """A rendered client config plus the matching gateway-side peer stanza (text only)."""

    grant_id: EntityId
    protocol: VpnProtocol
    filename: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")]
    client_text: str
    server_text: str
    routes: tuple[Prefix, ...]
    content_hash: ContentHash


class EmergencyDisconnectResult(DomainModel):
    """Outcome of an emergency disconnect."""

    reservation_id: ReservationId
    revoked_grants: tuple[EntityId, ...]
    ended_sessions: tuple[EntityId, ...]
    quarantine: QuarantineRecord | None
    failures: tuple[str, ...] = ()
    """Grants whose credential revocation failed (access is cut regardless)."""
