"""Requests and recorded facts of the reservation and allocation services.

* :class:`ReservationRequest` - what a caller asks for (parsed with ``extra="forbid"``).
  Its canonical hash (minus the correlation ID) is the idempotency fingerprint.
* :class:`ReservationRecord` - a stored :class:`~cyberrange.domain.Reservation` plus its
  holding state (``held`` while it holds locks and allocations), the request hash and
  close-out facts.
* :class:`AllocationRequest` / :class:`Allocation` - one IPAM/VLAN/VXLAN/VRF/DNS
  allocation bound to a reservation; ``released_at`` is set when it is returned.
"""

from __future__ import annotations

import ipaddress
from enum import StrEnum
from typing import Annotated, ClassVar

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    AccessGrantSpec,
    ApprovalStatus,
    ContentHash,
    CorrelationId,
    DomainModel,
    EntityId,
    ExpiryPolicy,
    FrozenMap,
    IdempotencyKey,
    InvariantViolationError,
    Name,
    Plane,
    Reservation,
    ReservationId,
    ResourceKind,
    Text,
    TimeWindow,
    UtcDatetime,
    canonical_hash,
)
from cyberrange.inventory.models import Capacity

DNS_LABEL_PATTERN = r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$"
DnsLabel = Annotated[str, Field(pattern=DNS_LABEL_PATTERN)]


class AllocationKind(StrEnum):
    SUBNET = "subnet"
    VLAN = "vlan"
    VXLAN = "vxlan"
    VRF = "vrf"
    DNS_NAME = "dns_name"


_KIND_FIELDS: dict[AllocationKind, frozenset[str]] = {
    AllocationKind.SUBNET: frozenset({"plane", "prefix_length", "subnet", "pool"}),
    AllocationKind.VLAN: frozenset({"vlan"}),
    AllocationKind.VXLAN: frozenset({"vni"}),
    AllocationKind.VRF: frozenset(),
    AllocationKind.DNS_NAME: frozenset({"label"}),
}
_OPTIONAL_FIELDS = ("plane", "prefix_length", "subnet", "pool", "vlan", "vni", "label")


class AllocationRequest(DomainModel):
    """One allocation for a reservation; ``purpose`` names it within the reservation.

    Repeating a request with the same reservation, kind and purpose returns the existing
    allocation when the request is identical and is an idempotency conflict otherwise.

    * ``subnet``: ``plane`` and ``prefix_length`` are required; ``subnet`` asks for a
      specific prefix (it must lie in an eligible pool); ``pool`` restricts the pool.
    * ``vlan`` / ``vxlan``: optionally a specific ``vlan`` / ``vni``; otherwise the lowest
      free ID in the site's range.
    * ``vrf``: the name is derived from the reservation and purpose.
    * ``dns_name``: ``label`` becomes ``<label>.<reservation>.<site zone>``.
    """

    kind: AllocationKind
    purpose: Name
    plane: Plane | None = None
    prefix_length: Annotated[int, Field(ge=1, le=128)] | None = None
    subnet: str | None = None
    pool: Name | None = None
    vlan: Annotated[int, Field(ge=1, le=4094)] | None = None
    vni: Annotated[int, Field(ge=1, le=16_777_215)] | None = None
    label: DnsLabel | None = None

    @field_validator("subnet")
    @classmethod
    def _subnet(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(ipaddress.ip_network(value, strict=True))
        except ValueError:
            raise PydanticCustomError(
                "invalid_prefix", "subnet must be a network address with a prefix length"
            ) from None

    @model_validator(mode="after")
    def _fields_for_kind(self) -> AllocationRequest:
        allowed = _KIND_FIELDS[self.kind]
        for name in _OPTIONAL_FIELDS:
            if getattr(self, name) is not None and name not in allowed:
                raise PydanticCustomError(
                    "field_not_allowed",
                    "{field} is not allowed for a {kind} allocation",
                    {"field": name, "kind": self.kind.value},
                )
        if self.kind is AllocationKind.SUBNET:
            if self.plane is None or self.prefix_length is None:
                raise PydanticCustomError(
                    "subnet_request_incomplete", "subnet allocations need plane and prefix_length"
                )
            if (
                self.subnet is not None
                and ipaddress.ip_network(self.subnet).prefixlen != self.prefix_length
            ):
                raise PydanticCustomError(
                    "prefix_length_mismatch", "subnet does not have the requested prefix_length"
                )
        if self.kind is AllocationKind.DNS_NAME and self.label is None:
            raise PydanticCustomError("dns_label_required", "dns_name allocations need a label")
        return self

    @property
    def fingerprint(self) -> str:
        return canonical_hash(self)


class Allocation(DomainModel):
    """A recorded allocation. Live while ``released_at`` is ``None``."""

    id: Annotated[str, Field(pattern=r"^alc_[A-Za-z0-9]{1,64}$")]
    reservation_id: ReservationId
    tenant: Name
    site: Name
    kind: AllocationKind
    purpose: Name
    value: Annotated[str, Field(min_length=1, max_length=253)]
    """The allocated value: CIDR, VLAN/VNI as decimal text, VRF name or FQDN."""
    pool: Name | None = None
    plane: Plane | None = None
    request_hash: ContentHash
    allocated_at: UtcDatetime
    released_at: UtcDatetime | None = None

    @property
    def is_live(self) -> bool:
        return self.released_at is None

    @property
    def number(self) -> int:
        """The VLAN ID or VNI of a ``vlan``/``vxlan`` allocation."""
        return int(self.value)


class ResourceClaim(DomainModel):
    """An exclusive claim on one lockable site resource for the reservation window.

    DUTs, generator ports and appliance interfaces are always exclusive (a DUT lock also
    covers its appliance interfaces); a licence claim takes one seat.
    """

    kind: ResourceKind
    resource_id: Name


class ReservationState(StrEnum):
    HELD = "held"
    """Holds its locks, capacity and allocations (approval pending or approved)."""
    RELEASED = "released"
    EXPIRED = "expired"
    REJECTED = "rejected"
    REVOKED = "revoked"


_STATE_APPROVALS: dict[ReservationState, frozenset[ApprovalStatus]] = {
    ReservationState.HELD: frozenset({ApprovalStatus.PENDING, ApprovalStatus.APPROVED}),
    ReservationState.RELEASED: frozenset({ApprovalStatus.PENDING, ApprovalStatus.APPROVED}),
    ReservationState.EXPIRED: frozenset({ApprovalStatus.EXPIRED}),
    ReservationState.REJECTED: frozenset({ApprovalStatus.REJECTED}),
    ReservationState.REVOKED: frozenset({ApprovalStatus.REVOKED}),
}


class ReservationRequest(DomainModel):
    """A request for a reservation at one site.

    ``compute`` is accounted against site capacity; ``resources`` become exclusive locks;
    ``allocations`` are made atomically with the reservation. The quota counts of DUTs,
    generator ports, licences and access grants are derived from the claims and grants.
    """

    hash_exclude: ClassVar[frozenset[str]] = frozenset({"correlation_id"})

    tenant: Name
    owner: Name
    project: Name | None = None
    site: Name
    window: TimeWindow
    compute: Capacity = Capacity()
    resources: tuple[ResourceClaim, ...] = ()
    access_grants: tuple[AccessGrantSpec, ...] = ()
    allocations: tuple[AllocationRequest, ...] = ()
    expiry: ExpiryPolicy = ExpiryPolicy()
    topology_revision_id: EntityId | None = None
    idempotency_key: IdempotencyKey | None = None
    correlation_id: CorrelationId | None = None
    """Correlation ID to use; generated when omitted. Not part of the request hash."""

    @field_validator("resources")
    @classmethod
    def _resources(cls, claims: tuple[ResourceClaim, ...]) -> tuple[ResourceClaim, ...]:
        ordered = tuple(sorted(claims, key=lambda c: (c.kind, c.resource_id)))
        if len(set(ordered)) != len(ordered):
            raise PydanticCustomError("duplicate_claim", "a resource is claimed twice")
        return ordered

    @field_validator("access_grants")
    @classmethod
    def _grants(cls, grants: tuple[AccessGrantSpec, ...]) -> tuple[AccessGrantSpec, ...]:
        return tuple(sorted(grants, key=lambda g: (g.principal, g.kind)))

    @field_validator("allocations")
    @classmethod
    def _allocations(cls, requests: tuple[AllocationRequest, ...]) -> tuple[AllocationRequest, ...]:
        ordered = tuple(sorted(requests, key=lambda r: (r.kind, r.purpose)))
        keys = [(r.kind, r.purpose) for r in ordered]
        if len(keys) != len(set(keys)):
            raise PydanticCustomError(
                "duplicate_allocation_purpose", "two allocations share a kind and purpose"
            )
        return ordered

    @property
    def fingerprint(self) -> str:
        """Idempotency fingerprint: canonical hash without the correlation ID."""
        return canonical_hash(self)

    def count(self, kind: ResourceKind) -> int:
        return sum(1 for c in self.resources if c.kind is kind)


class ReservationRecord(DomainModel):
    """A stored reservation and whether it still holds resources."""

    reservation: Reservation
    compute: Capacity
    state: ReservationState
    request_hash: ContentHash
    extensions: Annotated[int, Field(ge=0)] = 0
    updated_at: UtcDatetime
    closed_at: UtcDatetime | None = None
    close_reason: Text | None = None
    approval_deadline: UtcDatetime | None = None
    """Pending reservations not approved by this time expire."""

    @model_validator(mode="after")
    def _consistent(self) -> ReservationRecord:
        if self.reservation.approval_status not in _STATE_APPROVALS[self.state]:
            raise PydanticCustomError(
                "state_approval_mismatch",
                "reservation state {state} does not allow approval status {status}",
                {"state": self.state.value, "status": self.reservation.approval_status.value},
            )
        if (self.state is ReservationState.HELD) != (self.closed_at is None):
            raise PydanticCustomError(
                "closed_at_mismatch", "closed_at is set exactly when the reservation is closed"
            )
        quota = self.reservation.quota
        if (quota.vcpu, quota.memory_mb, quota.storage_gb) != (
            self.compute.vcpu,
            self.compute.memory_mb,
            self.compute.storage_gb,
        ):
            raise PydanticCustomError("compute_mismatch", "compute does not match the quota")
        return self

    @property
    def id(self) -> str:
        return self.reservation.id

    @property
    def tenant(self) -> str:
        return self.reservation.tenant

    @property
    def site(self) -> str:
        site = self.reservation.site
        if site is None:
            raise InvariantViolationError(
                f"reservation {self.reservation.id} has no site", code="reservation_corrupt"
            )
        return site

    @property
    def is_held(self) -> bool:
        return self.state is ReservationState.HELD

    @property
    def occupancy(self) -> TimeWindow:
        """The window resources are held for: the reservation window plus grace."""
        return TimeWindow(start=self.reservation.window.start, end=self.reservation.expires_at)


class ReserveResult(DomainModel):
    """Outcome of :meth:`ReservationService.reserve`."""

    record: ReservationRecord
    allocations: tuple[Allocation, ...] = ()
    created: bool
    """False when an identical request with the same idempotency key was replayed."""


class SiteAvailability(DomainModel):
    """What is still free at a site for a window (used by site selection, T10)."""

    site: Name
    window: TimeWindow
    capacity: Capacity
    free_capacity: Capacity
    free_resources: FrozenMap[ResourceKind, tuple[Name, ...]]
    free_license_seats: FrozenMap[Name, int]
    maintenance_conflict: bool

    def is_free(self, kind: ResourceKind, resource_id: str) -> bool:
        return resource_id in self.free_resources.get(kind, ())
