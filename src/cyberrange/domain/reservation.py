"""Reservation model (plan §4.2): owner, tenant, window, quota, locks, grants, approval, expiry.

Pure data and predicates. Allocation, conflict detection across reservations, quotas and
idempotency handling are the reservation service's job (``cyberrange.inventory``).
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from pydantic import Field, NonNegativeInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain.common import (
    DomainModel,
    DomainValidationError,
    EntityId,
    IdempotencyKey,
    Name,
    ReservationId,
    UtcDatetime,
    ensure_utc,
)
from cyberrange.domain.enums import AccessKind, ApprovalStatus, ResourceKind, VpnProtocol
from cyberrange.domain.roles import RoleRef


class TimeWindow(DomainModel):
    """A half-open UTC interval ``[start, end)``; ``end`` must be after ``start``."""

    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _ordered(self) -> TimeWindow:
        if self.end <= self.start:
            raise PydanticCustomError("empty_time_window", "time window end must be after start")
        return self

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    def overlaps(self, other: TimeWindow) -> bool:
        """True if the windows share any instant. Touching windows do not overlap."""
        return self.start < other.end and other.start < self.end

    def contains(self, moment: datetime) -> bool:
        instant = ensure_utc(moment)
        return self.start <= instant < self.end

    def covers(self, other: TimeWindow) -> bool:
        """True if ``other`` lies entirely inside this window."""
        return self.start <= other.start and other.end <= self.end


class QuotaRequest(DomainModel):
    """Resources a reservation asks for (and, reused, a quota limit)."""

    vcpu: NonNegativeInt = 0
    memory_mb: NonNegativeInt = 0
    storage_gb: NonNegativeInt = 0
    physical_duts: NonNegativeInt = 0
    generator_ports: NonNegativeInt = 0
    licenses: NonNegativeInt = 0
    access_grants: NonNegativeInt = 0

    def exceeding(self, limit: QuotaRequest) -> tuple[str, ...]:
        """Names of the dimensions where this request is above ``limit`` (sorted)."""
        return tuple(
            name
            for name in sorted(type(self).model_fields)
            if getattr(self, name) > getattr(limit, name)
        )

    def plus(self, other: QuotaRequest) -> QuotaRequest:
        return QuotaRequest(
            **{name: getattr(self, name) + getattr(other, name) for name in type(self).model_fields}
        )


class ResourceLock(DomainModel):
    """An exclusive (or shared) claim on a physical/licensed resource for a window."""

    kind: ResourceKind
    resource_id: Name
    site: Name | None = None
    window: TimeWindow
    exclusive: bool = True

    def same_resource(self, other: ResourceLock) -> bool:
        return (self.kind, self.resource_id, self.site) == (
            other.kind,
            other.resource_id,
            other.site,
        )

    def conflicts_with(self, other: ResourceLock) -> bool:
        """Same resource, overlapping windows, and at least one side exclusive."""
        return (
            self.same_resource(other)
            and self.window.overlaps(other.window)
            and (self.exclusive or other.exclusive)
        )


class AccessGrantSpec(DomainModel):
    """A requested access grant: one identity, one kind, routes to named nodes only.

    Routes are derived from ``targets`` (jump host / lab nodes of the reservation's
    topology), never from the role alone (plan §8.1). Issuance is ``cyberrange.access``.
    """

    principal: Name
    role: RoleRef
    kind: AccessKind
    protocol: VpnProtocol | None = None
    targets: tuple[Name, ...] = Field(min_length=1)

    @field_validator("targets")
    @classmethod
    def _targets(cls, targets: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(targets)))

    @model_validator(mode="after")
    def _protocol(self) -> AccessGrantSpec:
        if self.kind is AccessKind.USER_VPN and self.protocol is None:
            raise PydanticCustomError("vpn_protocol_required", "user VPN grants need a protocol")
        return self


class ExpiryPolicy(DomainModel):
    """What happens at the end of the window. Expiry always leads to teardown."""

    grace_seconds: Annotated[int, Field(ge=0, le=86_400)] = 0
    warn_before_seconds: Annotated[int, Field(ge=0, le=604_800)] = 900
    max_extensions: Annotated[int, Field(ge=0, le=10)] = 0


class Reservation(DomainModel):
    """A time-bound claim on range resources (plan §4.2)."""

    id: ReservationId
    tenant: Name
    owner: Name
    project: Name | None = None
    site: Name | None = None
    topology_revision_id: EntityId | None = None
    window: TimeWindow
    quota: QuotaRequest = QuotaRequest()
    locks: tuple[ResourceLock, ...] = ()
    access_grants: tuple[AccessGrantSpec, ...] = ()
    approval_status: ApprovalStatus = ApprovalStatus.PENDING
    expiry: ExpiryPolicy = ExpiryPolicy()
    correlation_id: EntityId
    idempotency_key: IdempotencyKey | None = None
    created_at: UtcDatetime

    @field_validator("locks")
    @classmethod
    def _sort_locks(cls, locks: tuple[ResourceLock, ...]) -> tuple[ResourceLock, ...]:
        return tuple(sorted(locks, key=lambda lk: (lk.kind, lk.resource_id, lk.site or "")))

    @field_validator("access_grants")
    @classmethod
    def _sort_grants(cls, grants: tuple[AccessGrantSpec, ...]) -> tuple[AccessGrantSpec, ...]:
        return tuple(sorted(grants, key=lambda g: (g.principal, g.kind)))

    @model_validator(mode="after")
    def _consistent(self) -> Reservation:
        for lock in self.locks:
            if not self.window.covers(lock.window):
                raise PydanticCustomError(
                    "lock_outside_window",
                    "lock on {resource} extends outside the reservation window",
                    {"resource": lock.resource_id},
                )
        for i, lock in enumerate(self.locks):
            for other in self.locks[i + 1 :]:
                if lock.same_resource(other):
                    raise PydanticCustomError(
                        "duplicate_lock",
                        "resource {resource} is locked twice",
                        {"resource": lock.resource_id},
                    )
        seen: set[tuple[str, str]] = set()
        for grant in self.access_grants:
            key = (grant.principal, grant.kind.value)
            if key in seen:
                raise PydanticCustomError(
                    "duplicate_access_grant",
                    "principal {principal} has more than one {kind} grant (no shared accounts)",
                    {"principal": grant.principal, "kind": grant.kind.value},
                )
            seen.add(key)
        return self

    @property
    def expires_at(self) -> datetime:
        """End of the window plus the grace period."""
        return self.window.end + timedelta(seconds=self.expiry.grace_seconds)

    def extend_to(self, new_end: datetime) -> Reservation:
        """A new reservation identical to this one except for a later window end (D14).

        The ID, correlation ID, idempotency key, quota, locks and grants are unchanged. Locks
        keep their own (shorter) windows: extending a lock over the added time is a capacity
        and conflict decision for the reservation service, not a domain operation. An end
        that is not strictly later than the current end raises ``DomainValidationError``
        (``reservation_extension_not_later``).
        """
        end = ensure_utc(new_end)
        if end <= self.window.end:
            raise DomainValidationError(
                f"reservation {self.id!r}: new end must be later than the current end",
                code="reservation_extension_not_later",
                details={"reservation": self.id},
            )
        return self.evolve(window=TimeWindow(start=self.window.start, end=end))

    def is_active_at(self, moment: datetime) -> bool:
        """Approved and inside the window."""
        return self.approval_status is ApprovalStatus.APPROVED and self.window.contains(moment)

    def is_expired_at(self, moment: datetime) -> bool:
        return ensure_utc(moment) >= self.expires_at

    def is_member(self, principal: str) -> bool:
        """True if ``principal`` owns the reservation or holds a grant in it."""
        return principal == self.owner or any(g.principal == principal for g in self.access_grants)
