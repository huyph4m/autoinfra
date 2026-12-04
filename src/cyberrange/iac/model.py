"""Data model of the IaC runner: state keys, run requests and receipts.

Nothing here holds engine state, a credential or raw engine output. A receipt lists what
exists (or was removed) by kind, name and ID; the state itself stays in the
:class:`~cyberrange.iac.state.StateStore`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, Field, StringConstraints

from cyberrange.compiler import DefinitionBinding
from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    FrozenMap,
    IdempotencyKey,
    IdPrefix,
    JsonData,
    Name,
    NodeDefinitionPin,
    SafeInt,
    UtcDatetime,
    check_no_secrets,
    prefixed_id,
)

IacReceiptId = prefixed_id(IdPrefix.OPERATION)

_PART = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$")

DEFAULT_TIMEOUT_SECONDS = 1800
MAX_TIMEOUT_SECONDS = 7200


class IacOperation(StrEnum):
    APPLY = "apply"
    DESTROY = "destroy"


class IacStatus(StrEnum):
    SUCCEEDED = "succeeded"
    NOOP = "noop"
    """A destroy with no recorded state: nothing was touched."""
    FAILED = "failed"
    TIMED_OUT = "timed_out"


@dataclass(frozen=True, order=True)
class StateKey:
    """Whose engine state this is: tenant, instance and node. Every store call carries all
    three, so one tenant (or instance) can never address another's state."""

    tenant: str
    instance: str
    node: str

    def __post_init__(self) -> None:
        for part in (self.tenant, self.instance, self.node):
            if not isinstance(part, str) or not _PART.match(part):
                raise DomainValidationError(
                    "a state key part is not a plain identifier", code="invalid_state_key"
                )


class ResourceView(DomainModel):
    """One resource as a receipt shows it (never its attributes)."""

    id: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    kind: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
    name: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class IacErrorInfo(DomainModel):
    code: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,79}$")]
    message: Annotated[str, StringConstraints(max_length=1000)]
    retryable: bool = False


class RunRequest(DomainModel):
    """One apply or destroy of one node of one instance."""

    tenant: Name
    instance: Name
    actor: Name
    correlation_id: Annotated[str, StringConstraints(pattern=r"^cor_[A-Za-z0-9]{1,64}$")]
    idempotency_key: IdempotencyKey
    binding: DefinitionBinding
    request_hash: Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None
    """What the idempotency key is bound to; defaults to a hash of the binding."""
    timeout_seconds: SafeInt = Field(default=DEFAULT_TIMEOUT_SECONDS, ge=1, le=MAX_TIMEOUT_SECONDS)
    identity: Name | None = None
    """Principal for visibility of private definitions (usually the actor)."""

    @property
    def key(self) -> StateKey:
        return StateKey(self.tenant, self.instance, self.binding.node)


class IacReceipt(DomainModel):
    """The frozen result of one runner operation."""

    id: IacReceiptId  # type: ignore[valid-type]
    operation: IacOperation
    status: IacStatus
    tenant: Name
    instance: Name
    node: Name
    idempotency_key: IdempotencyKey
    request_hash: str
    definition: NodeDefinitionPin
    engine: Name
    existing: tuple[ResourceView, ...] = ()
    """What exists for this node after the operation (truthful, also after a failure)."""
    removed: tuple[ResourceView, ...] = ()
    outputs: Annotated[FrozenMap[str, JsonData], AfterValidator(check_no_secrets)] = Field(
        default_factory=dict
    )
    error: IacErrorInfo | None = None
    compensation: Annotated[str, StringConstraints(pattern=r"^(none|destroyed|failed)$")] = "none"
    log_lines: int = 0
    started_at: UtcDatetime
    finished_at: UtcDatetime

    @property
    def ok(self) -> bool:
        return self.status in (IacStatus.SUCCEEDED, IacStatus.NOOP)
