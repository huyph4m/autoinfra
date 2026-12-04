"""Connection requirements, connection references and the health probe (task T46).

An adapter that talks to an external system (vCenter, a container host, a VPN gateway, a Git
source) declares **what kind of connection it needs** in its capability manifest
(:class:`ConnectionRequirement`: the connection type, the non-secret settings its endpoint
needs and whether it needs a credential). It never receives an endpoint or a credential in a
request. A :class:`~cyberrange.adapters.model.WorkloadContext` carries only a
:class:`ConnectionRef` (the connection ID, its type and the secret *version* the operation
started with); the platform's connection service resolves it to a :class:`ProbeTarget` at the
moment an adapter needs it.

Health probe
    Every adapter exposes ``probe(target=None, *, timeout_seconds=...)``: a side-effect-free
    reachability and health check that answers a :class:`ProbeResult` (status, latency, a
    **stable reason code** from :data:`PROBE_REASONS`, never free text). The platform bounds
    a probe with its own deadline (``cyberrange.connections.probe``) and a probe that raises
    or hangs is ``down``. The default implementation (``Adapter.probe``) derives the answer
    from the adapter's own ``check_health``; an adapter with an endpoint overrides it. A probe
    never creates, changes or deletes anything, never writes an audit event and never returns
    the credential, the endpoint or an exception message.

TLS
    ``tls_verify`` is on by default. A probe for which verification fails is ``down`` with
    ``tls_verification_failed``; if the operator explicitly disabled verification the best a
    probe can answer is ``degraded`` with ``tls_verification_disabled`` - it is never silently
    accepted.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Annotated, Any

from pydantic import Field, NonNegativeInt, PositiveInt, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    ConnectionId,
    DomainModel,
    DomainValidationError,
    HealthStatus,
    SecretRef,
    Text,
    UtcDatetime,
    looks_like_secret_value,
)

ConnectionTypeName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
"""A connection type identifier: ``vcenter``, ``container_host``, ``simulated``, ..."""

SettingName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]

DEFAULT_PROBE_TIMEOUT_SECONDS = 5.0
MAX_PROBE_TIMEOUT_SECONDS = 30.0
MAX_SETTING_STRING_LENGTH = 200
ENDPOINT_PATTERN = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:[0-9]{1,5})?$")
"""``host`` or ``host:port`` - no scheme, no path, no user info: the platform never fetches a
user-supplied URL and an endpoint cannot carry a credential."""


class ProbeReason(StrEnum):
    """Stable, machine-readable reasons a probe answers (never free text)."""

    OK = "ok"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNREACHABLE = "unreachable"
    TIMEOUT = "timeout"
    TLS_VERIFICATION_FAILED = "tls_verification_failed"
    TLS_VERIFICATION_DISABLED = "tls_verification_disabled"
    AUTH_FAILED = "auth_failed"
    CREDENTIAL_UNRESOLVED = "credential_unresolved"
    CONNECTION_TYPE_MISMATCH = "connection_type_mismatch"
    NOT_CONFIGURED = "not_configured"
    DISABLED = "disabled"
    PROBE_ERROR = "probe_error"
    PROBE_CAPACITY = "probe_capacity"


PROBE_REASONS: frozenset[str] = frozenset(r.value for r in ProbeReason)


class SettingKind(StrEnum):
    STRING = "string"
    INTEGER = "integer"
    BOOLEAN = "boolean"


class SettingSpec(DomainModel):
    """One non-secret setting of a connection type."""

    name: SettingName
    kind: SettingKind = SettingKind.STRING
    required: bool = False
    default: str | int | bool | None = None
    description: Text = ""
    choices: tuple[Annotated[str, StringConstraints(min_length=1, max_length=80)], ...] = ()
    pattern: Annotated[str, StringConstraints(max_length=120)] | None = None
    max_length: PositiveInt = Field(default=MAX_SETTING_STRING_LENGTH, le=1000)
    minimum: int | None = None
    maximum: int | None = None
    is_endpoint: bool = False
    """The ``host[:port]`` the connection reaches (validated as such)."""

    @model_validator(mode="after")
    def _consistent(self) -> SettingSpec:
        if self.pattern is not None:
            try:
                re.compile(self.pattern)
            except re.error:
                raise PydanticCustomError(
                    "invalid_pattern", "setting pattern must compile"
                ) from None
        if self.is_endpoint and self.kind is not SettingKind.STRING:
            raise PydanticCustomError("endpoint_kind", "an endpoint setting is a string")
        if self.default is not None:
            problem = self.problem_with(self.default)
            if problem is not None:
                raise PydanticCustomError(
                    "invalid_default", "the default does not satisfy the setting"
                )
        return self

    def problem_with(self, value: object) -> str | None:
        """The stable code naming why ``value`` is not acceptable (``None``: acceptable)."""
        if self.kind is SettingKind.BOOLEAN:
            return None if isinstance(value, bool) else "invalid_setting_type"
        if self.kind is SettingKind.INTEGER:
            if isinstance(value, bool) or not isinstance(value, int):
                return "invalid_setting_type"
            if self.minimum is not None and value < self.minimum:
                return "setting_out_of_range"
            if self.maximum is not None and value > self.maximum:
                return "setting_out_of_range"
            return None
        if not isinstance(value, str):
            return "invalid_setting_type"
        if looks_like_secret_value(value) or ("://" in value and "@" in value):
            return "secret_in_setting"
        if len(value) > self.max_length or (not value and self.required):
            return "setting_out_of_range"
        if self.is_endpoint and not ENDPOINT_PATTERN.match(value):
            return "invalid_endpoint"
        if self.choices and value not in self.choices:
            return "setting_not_allowed"
        if self.pattern is not None and not re.fullmatch(self.pattern, value):
            return "invalid_setting_format"
        return None


class ConnectionRequirement(DomainModel):
    """What a connection type is: declared by an adapter's capability manifest."""

    connection_type: ConnectionTypeName
    label: Annotated[str, StringConstraints(min_length=1, max_length=80)]
    description: Text = ""
    settings: tuple[SettingSpec, ...] = ()
    requires_credential: bool = True
    supports_tls: bool = True
    required: bool = True
    """True: the adapter refuses calls whose context carries no connection of this type.
    False: the connection is optional (the adapter can also run without one)."""

    @model_validator(mode="after")
    def _unique(self) -> ConnectionRequirement:
        names = [s.name for s in self.settings]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_setting", "setting names must be unique")
        if sum(1 for s in self.settings if s.is_endpoint) > 1:
            raise PydanticCustomError("duplicate_endpoint", "at most one endpoint setting")
        return self

    @property
    def endpoint_setting(self) -> SettingSpec | None:
        return next((s for s in self.settings if s.is_endpoint), None)

    def normalise(self, values: Mapping[str, Any]) -> dict[str, str | int | bool]:
        """Validate ``values`` against the schema and return them with defaults applied.

        Unknown settings, missing required ones, wrong types and anything that looks like a
        credential are refused with the code named in ``details["problems"]`` (``path`` is
        the setting name; the offending value is never echoed)."""
        problems: list[dict[str, str]] = []
        known = {s.name: s for s in self.settings}
        for key in sorted(values, key=str):
            if key not in known:
                code = "secret_in_setting" if _credential_named(str(key)) else "unknown_setting"
                problems.append({"path": str(key)[:60], "code": code})
        out: dict[str, str | int | bool] = {}
        for spec in self.settings:
            if spec.name in values and values[spec.name] is not None:
                value = values[spec.name]
                bad = spec.problem_with(value)
                if bad is not None:
                    problems.append({"path": spec.name, "code": bad})
                else:
                    out[spec.name] = value
            elif spec.default is not None:
                out[spec.name] = spec.default
            elif spec.required:
                problems.append({"path": spec.name, "code": "missing_setting"})
        if problems:
            raise DomainValidationError(
                "the connection settings are not valid for the connection type",
                code="connection_settings_invalid",
                details={"connection_type": self.connection_type, "problems": problems},
            )
        return out


_CREDENTIAL_WORDS = re.compile(
    r"(pass|pwd|secret|token|credential|apikey|api_key|private|psk|bearer)", re.IGNORECASE
)


def _credential_named(key: str) -> bool:
    return bool(_CREDENTIAL_WORDS.search(key))


class ConnectionRef(DomainModel):
    """What a workload context carries about a connection: identity, never endpoint or secret.

    ``secret_version`` pins the credential version the operation started with, so a rotation
    during a running operation never changes the credential it finishes with."""

    connection_id: ConnectionId
    connection_type: ConnectionTypeName
    secret_version: PositiveInt = 1


class ProbeResult(DomainModel):
    """The sanitised outcome of one health probe."""

    status: HealthStatus
    reason: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,59}$")]
    latency_ms: NonNegativeInt = 0
    observed_at: UtcDatetime

    @model_validator(mode="after")
    def _stable_reason(self) -> ProbeResult:
        if self.reason not in PROBE_REASONS:
            raise PydanticCustomError("unknown_probe_reason", "the probe reason is not stable")
        healthy = self.status is HealthStatus.HEALTHY
        if healthy != (self.reason == ProbeReason.OK.value):
            raise PydanticCustomError(
                "probe_reason_mismatch", "ok is the reason of a healthy result and only of it"
            )
        return self


@dataclass
class ProbeTarget:
    """A resolved connection handed to an adapter for one probe or operation.

    Deliberately not a model: it holds a callable that yields the credential only when the
    adapter asks, and ``repr`` shows neither it nor the endpoint."""

    ref: ConnectionRef
    endpoint: str | None
    settings: Mapping[str, str | int | bool] = field(default_factory=dict)
    tls_verify: bool = True
    ca_ref: SecretRef | None = None
    credential: Callable[[], str] | None = None
    """Returns the credential (raises a structured error naming the *reference*)."""

    @property
    def connection_type(self) -> str:
        return self.ref.connection_type

    def __repr__(self) -> str:
        return (
            f"ProbeTarget(connection={self.ref.connection_id!r}, "
            f"type={self.ref.connection_type!r}, tls_verify={self.tls_verify})"
        )

    __str__ = __repr__
