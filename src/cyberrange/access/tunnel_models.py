"""Site-to-site tunnel, its state machine and the hashed teardown record."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.access.matrix import RouteMatrix
from cyberrange.access.models import Prefix, ReasonText
from cyberrange.domain import (
    ContentHash,
    CorrelationId,
    DomainModel,
    EntityId,
    InvalidTransitionError,
    Name,
    ReservationId,
    UtcDatetime,
    VpnProtocol,
)


class TunnelState(StrEnum):
    REQUESTED = "requested"
    """Matrix accepted, nothing provisioned yet (or provisioning in progress)."""
    PROVISIONED = "provisioned"
    """VRF, keys, peer and default-deny firewall in place; no route advertised."""
    VALIDATING = "validating"
    ACTIVE = "active"
    """Validated; the approved routes are advertised."""
    SUSPENDED = "suspended"
    """Routes withdrawn (violation, pause); credentials still in place."""
    TEARING_DOWN = "tearing_down"
    TEARDOWN_INCOMPLETE = "teardown_incomplete"
    """A teardown step failed or a path remains; retry. Never reported as closed."""
    CLOSED = "closed"


TUNNEL_TRANSITIONS: dict[TunnelState, frozenset[TunnelState]] = {
    TunnelState.REQUESTED: frozenset({TunnelState.PROVISIONED, TunnelState.TEARING_DOWN}),
    TunnelState.PROVISIONED: frozenset({TunnelState.VALIDATING, TunnelState.TEARING_DOWN}),
    TunnelState.VALIDATING: frozenset(
        {
            TunnelState.ACTIVE,
            TunnelState.PROVISIONED,
            TunnelState.SUSPENDED,
            TunnelState.TEARING_DOWN,
        }
    ),
    TunnelState.ACTIVE: frozenset({TunnelState.SUSPENDED, TunnelState.TEARING_DOWN}),
    TunnelState.SUSPENDED: frozenset({TunnelState.VALIDATING, TunnelState.TEARING_DOWN}),
    TunnelState.TEARING_DOWN: frozenset({TunnelState.CLOSED, TunnelState.TEARDOWN_INCOMPLETE}),
    TunnelState.TEARDOWN_INCOMPLETE: frozenset({TunnelState.TEARING_DOWN}),
    TunnelState.CLOSED: frozenset(),
}
"""Legal transitions. ``closed`` is terminal and reachable only from a teardown whose
every step succeeded and which left no path."""


class TunnelTransition(DomainModel):
    state: TunnelState
    at: UtcDatetime
    actor: Name
    reason: ReasonText


class Tunnel(DomainModel):
    """A per-POC routed tunnel in its own tenant VRF (never a bridged L2 domain)."""

    id: EntityId
    poc_id: EntityId
    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    vrf: Name
    protocol: VpnProtocol
    matrix: RouteMatrix
    matrix_hash: ContentHash
    state: TunnelState = TunnelState.REQUESTED
    key_id: Name | None = None
    peer_public_key: Annotated[str, StringConstraints(min_length=1, max_length=400)] | None = None
    advertised_routes: tuple[Prefix, ...] = ()
    firewall_rule_ids: tuple[Name, ...] = ()
    created_at: UtcDatetime
    expires_at: UtcDatetime
    activated_at: UtcDatetime | None = None
    closed_at: UtcDatetime | None = None
    history: tuple[TunnelTransition, ...] = ()

    @property
    def terminal(self) -> bool:
        return self.state is TunnelState.CLOSED

    def transition(
        self, state: TunnelState, *, at: datetime, actor: str, reason: str, **changes: object
    ) -> Tunnel:
        """A copy in ``state``; an illegal move raises ``InvalidTransitionError``."""
        if state not in TUNNEL_TRANSITIONS[self.state]:
            raise InvalidTransitionError(
                f"tunnel cannot go from {self.state.value} to {state.value}",
                details={"from": self.state.value, "to": state.value},
            )
        entry = TunnelTransition(state=state, at=at, actor=actor, reason=reason)
        return self.evolve(state=state, history=(*self.history, entry), **changes)


class TeardownStepName(StrEnum):
    WITHDRAW_ROUTES = "withdraw_routes"
    REVOKE_CREDENTIALS = "revoke_credentials"
    REMOVE_KEYS = "remove_keys"
    REMOVE_FIREWALL_RULES = "remove_firewall_rules"
    VERIFY_NO_PATH = "verify_no_path"


TEARDOWN_ORDER: tuple[TeardownStepName, ...] = tuple(TeardownStepName)
"""The mandated order: withdraw routes, revoke credentials, remove keys and firewall rules,
verify that no path remains (plan §8.2, §10.5 step 6; safety invariant 7)."""


class StepStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"
    SKIPPED = "skipped"


class TeardownStep(DomainModel):
    name: TeardownStepName
    status: StepStatus
    detail: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,79}$")] = "done"
    at: UtcDatetime


class TeardownRecord(DomainModel):
    """The evidence that a tunnel was (or was not) fully removed.

    Append-only and content-hashed: ``record_hash`` covers every other field, so any change
    to a step, the residual list or the verdict is detectable with :meth:`verify`. Signing
    the hash is left to the evidence service."""

    hash_exclude = frozenset({"record_hash"})

    id: EntityId
    tunnel_id: EntityId
    poc_id: EntityId
    reservation_id: ReservationId
    tenant: Name
    correlation_id: CorrelationId
    matrix_hash: ContentHash
    final_state_hash: ContentHash
    """Digest of the tunnel and its advertised routes as found when the teardown began."""
    attempt: Annotated[int, Field(ge=1)]
    actor: Name
    reason: ReasonText
    started_at: UtcDatetime
    finished_at: UtcDatetime
    steps: tuple[TeardownStep, ...]
    complete: bool
    residual_paths: tuple[str, ...] = ()
    operator_action: ReasonText | None = None
    record_hash: ContentHash | None = None

    @model_validator(mode="after")
    def _consistent(self) -> TeardownRecord:
        names = [s.name for s in self.steps]
        positions = [TEARDOWN_ORDER.index(n) for n in names]
        if positions != sorted(set(positions)):
            raise PydanticCustomError(
                "teardown_out_of_order", "teardown steps must follow the mandated order"
            )
        all_ok = len(self.steps) == len(TEARDOWN_ORDER) and all(
            s.status is StepStatus.OK for s in self.steps
        )
        if self.complete != (all_ok and not self.residual_paths):
            raise PydanticCustomError(
                "teardown_verdict_inconsistent",
                "complete requires every step ok and no residual path",
            )
        return self

    def seal(self) -> TeardownRecord:
        """A copy carrying its content hash."""
        return self.evolve(record_hash=self.compute_hash())

    def verify(self) -> bool:
        """True if the stored hash matches the content."""
        return self.record_hash is not None and self.record_hash == self.compute_hash()
