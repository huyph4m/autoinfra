"""Models of integration health (task T50).

An **integration** is a saved connection plus the adapter that uses it, or one of the
platform's own parts (database, blob store, workflow engine, secret store). Its health is a
:class:`IntegrationHealth` record (status, reason, latency, damping counters, schedule,
maintenance) and a trimmed history of :class:`HealthSample` rows.

Nothing here can carry a secret or free text from a probe: reasons are members of a closed
set (:data:`HEALTH_REASONS`, the adapter contract's probe reasons plus the check reasons
below) and the detail map holds a fixed set of keys with numbers or version strings.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, PositiveInt, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.adapters import PROBE_REASONS
from cyberrange.domain import (
    DomainModel,
    FrozenMap,
    HealthStatus,
    Name,
    Text,
    UtcDatetime,
    looks_like_secret_value,
)


class IntegrationKind(StrEnum):
    CONNECTION = "connection"
    PLATFORM = "platform"


PLATFORM_PARTS: tuple[str, ...] = ("blob_store", "database", "secret_store", "workflow_engine")
"""The platform's own parts that count as integrations (sorted)."""

INTEGRATION_ID_PATTERN = r"^(con_[A-Za-z0-9]{1,64}|plt_[a-z][a-z_]{0,30})$"
_INTEGRATION_ID = re.compile(INTEGRATION_ID_PATTERN)
IntegrationId = Annotated[str, StringConstraints(pattern=INTEGRATION_ID_PATTERN)]


def is_integration_id(value: str) -> bool:
    return bool(_INTEGRATION_ID.match(value))


def platform_id(part: str) -> str:
    return f"plt_{part}"


class CheckReason(StrEnum):
    """Reasons of the checks beyond reachability (the adapter's own reasons stay in
    :class:`~cyberrange.adapters.ProbeReason`)."""

    CERTIFICATE_EXPIRING = "certificate_expiring"
    CERTIFICATE_EXPIRED = "certificate_expired"
    API_VERSION_OUT_OF_RANGE = "api_version_out_of_range"
    API_VERSION_UNREADABLE = "api_version_unreadable"
    CREDENTIAL_INVALID = "credential_invalid"
    LICENCE_LOW = "licence_low"
    CAPACITY_LOW = "capacity_low"
    CHECK_ERROR = "check_error"
    CHECK_TIMEOUT = "check_timeout"
    NOT_CHECKED = "not_checked"


HEALTH_REASONS: frozenset[str] = PROBE_REASONS | frozenset(r.value for r in CheckReason)
"""Every reason code a health record or event can carry."""

Reason = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,59}$")]
VersionText = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,4}(\.[0-9]{1,4}){0,3}$")]

DetailValue = str | int | bool
DETAIL_KEYS: frozenset[str] = frozenset(
    {
        "api_version",
        "capacity_free_percent",
        "certificate_days_left",
        "failing_checks",
        "licence_remaining",
    }
)

_SEVERITY = {
    HealthStatus.HEALTHY: 0,
    HealthStatus.UNKNOWN: 1,
    HealthStatus.DEGRADED: 2,
    HealthStatus.DOWN: 3,
}


def severity(status: HealthStatus) -> int:
    return _SEVERITY[status]


class HealthPolicy(DomainModel):
    """Intervals, damping thresholds, retention and check thresholds (all injected)."""

    interval_seconds: PositiveInt = 60
    """Between checks while the integration is healthy."""
    retry_interval_seconds: PositiveInt = 15
    """Between checks while it is degraded or down (recover and detect sooner)."""
    probe_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    degrade_after: PositiveInt = 2
    """Consecutive non-healthy results before a healthy integration turns degraded."""
    down_after: PositiveInt = 3
    """Consecutive down results before the status becomes down."""
    recover_after: PositiveInt = 2
    """Consecutive healthy (or, from down, not-down) results before the status improves."""
    retention_seconds: PositiveInt = 7 * 24 * 3600
    max_samples: PositiveInt = 500
    stale_after_seconds: PositiveInt = 300
    """A launch pre-flight re-checks an integration whose last check is older than this."""
    certificate_warn_days: PositiveInt = 14
    licence_warn_below: NonNegativeInt = 1
    capacity_warn_below_percent: Annotated[int, Field(ge=0, le=100)] = 10
    api_versions: FrozenMap[str, str] = Field(default_factory=dict)
    """Supported API version range per connection type, ``"min-max"`` (e.g. ``"7.0-8.9"``);
    inclusive, compared numerically part by part. A type without an entry is not checked."""

    @model_validator(mode="after")
    def _consistent(self) -> HealthPolicy:
        if self.down_after < self.degrade_after:
            raise PydanticCustomError(
                "thresholds", "down_after must not be smaller than degrade_after"
            )
        for connection_type, text in self.api_versions.items():
            parse_range(text, connection_type)
        return self


def parse_version(text: str) -> tuple[int, ...] | None:
    if not re.fullmatch(r"[0-9]{1,4}(\.[0-9]{1,4}){0,3}", text):
        return None
    return tuple(int(p) for p in text.split("."))


def parse_range(text: str, label: str = "") -> tuple[tuple[int, ...], tuple[int, ...]]:
    low, _, high = text.partition("-")
    lo, hi = parse_version(low), parse_version(high)
    if lo is None or hi is None or _pad(lo) > _pad(hi):
        raise PydanticCustomError(
            "api_version_range", "api version range must be 'min-max' with min <= max"
        )
    return lo, hi


def _pad(version: tuple[int, ...]) -> tuple[int, ...]:
    return version + (0,) * (4 - len(version))


def version_in_range(version: tuple[int, ...], low: tuple[int, ...], high: tuple[int, ...]) -> bool:
    """Inclusive; ``8`` as a maximum admits every ``8.x.y``."""
    padded = _pad(version)
    if padded < _pad(low):
        return False
    return padded[: len(high)] <= high


class Signals(DomainModel):
    """What a system reports beyond reachability. Every field is optional: ``None`` means the
    system does not report it, and that check is skipped."""

    credential_valid: bool | None = None
    api_version: str | None = None
    certificate_expires_at: UtcDatetime | None = None
    licence_remaining: NonNegativeInt | None = None
    capacity_free_percent: Annotated[int, Field(ge=0, le=100)] | None = None


class IntegrationHealth(DomainModel):
    """The current health record of one integration."""

    integration_id: IntegrationId
    kind: IntegrationKind
    tenant: Name | None = None
    status: HealthStatus = HealthStatus.UNKNOWN
    """The damped status (what pre-flight and screens use)."""
    reason: Reason = CheckReason.NOT_CHECKED.value
    observed_status: HealthStatus = HealthStatus.UNKNOWN
    """The raw outcome of the latest check, before damping."""
    observed_reason: Reason = CheckReason.NOT_CHECKED.value
    detail: FrozenMap[str, DetailValue] = Field(default_factory=dict)
    latency_ms: NonNegativeInt = 0
    last_checked_at: UtcDatetime | None = None
    next_check_at: UtcDatetime | None = None
    checks_total: NonNegativeInt = 0
    consecutive_failures: NonNegativeInt = 0
    """Consecutive checks whose raw outcome was not healthy."""
    consecutive_down: NonNegativeInt = 0
    consecutive_ok: NonNegativeInt = 0
    consecutive_not_down: NonNegativeInt = 0
    status_since: UtcDatetime | None = None
    change_seq: NonNegativeInt = 0
    maintenance: bool = False
    maintenance_reason: Text | None = None
    maintenance_since: UtcDatetime | None = None
    maintenance_by: Name | None = None

    @model_validator(mode="after")
    def _closed_vocabulary(self) -> IntegrationHealth:
        if self.reason not in HEALTH_REASONS or self.observed_reason not in HEALTH_REASONS:
            raise PydanticCustomError("unknown_health_reason", "the health reason is not stable")
        if set(self.detail) - DETAIL_KEYS:
            raise PydanticCustomError("unknown_detail_key", "the health detail key is not allowed")
        if self.maintenance_reason is not None and looks_like_secret_value(self.maintenance_reason):
            raise PydanticCustomError(
                "secret_value_forbidden", "text looks like it carries a credential"
            )
        return self

    @property
    def availability(self) -> str:
        """``maintenance`` while in maintenance mode, else the damped status."""
        return "maintenance" if self.maintenance else self.status.value


class HealthSample(DomainModel):
    """One row of history: the raw outcome and the damped status after it."""

    integration_id: IntegrationId
    seq: PositiveInt
    observed_at: UtcDatetime
    observed_status: HealthStatus
    status: HealthStatus
    reason: Reason
    latency_ms: NonNegativeInt = 0

    @model_validator(mode="after")
    def _reason(self) -> HealthSample:
        if self.reason not in HEALTH_REASONS:
            raise PydanticCustomError("unknown_health_reason", "the health reason is not stable")
        return self


class HealthChange(DomainModel):
    """The one event a status change emits. No names, no detail: IDs, statuses, a reason."""

    integration_id: IntegrationId
    kind: IntegrationKind
    tenant: Name | None
    previous: HealthStatus
    current: HealthStatus
    reason: Reason
    sequence: PositiveInt
    occurred_at: UtcDatetime


class Observation(DomainModel):
    """The outcome of one check, before damping."""

    status: HealthStatus
    reason: Reason
    latency_ms: NonNegativeInt = 0
    observed_at: UtcDatetime
    detail: FrozenMap[str, DetailValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _closed(self) -> Observation:
        if self.reason not in HEALTH_REASONS:
            raise PydanticCustomError("unknown_health_reason", "the health reason is not stable")
        if set(self.detail) - DETAIL_KEYS:
            raise PydanticCustomError("unknown_detail_key", "the health detail key is not allowed")
        return self


def empty_detail() -> Mapping[str, DetailValue]:
    return {}


def at(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()
