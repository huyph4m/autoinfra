"""Range and run lifecycles (plan §4.3, §9) with explicit transition tables.

Rules shared by both lifecycles (see :class:`LifecycleSpec`):

* the *primary* path is an explicit table of forward transitions;
* the exception states Degraded, Invalid and Stopped are reachable from every primary
  non-terminal state; among the exception states only escalation is allowed
  (Degraded → Invalid/Stopped, Invalid ↔ Stopped; nothing returns to Degraded);
* from an exception state the only way forward is the *recovery* state (range: Teardown,
  run: Cleaning); Degraded may additionally return to the primary state it came from;
* terminal states (Archived, Closed) have no exits.

No transition erases anything: :class:`StateMachine` only appends to its history.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import PositiveInt

from cyberrange.domain.common import (
    Clock,
    DomainModel,
    InvalidTransitionError,
    InvariantViolationError,
    Name,
    Text,
    UtcDatetime,
)


class RangeState(StrEnum):
    DRAFT = "draft"
    VALIDATING = "validating"
    WAITING_FOR_APPROVAL = "waiting_for_approval"
    SCHEDULED = "scheduled"
    PROVISIONING = "provisioning"
    CONFIGURING = "configuring"
    READINESS_VERIFICATION = "readiness_verification"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    RESETTING = "resetting"
    EXPIRING = "expiring"
    TEARDOWN = "teardown"
    ARCHIVED = "archived"
    DEGRADED = "degraded"
    INVALID = "invalid"
    STOPPED = "stopped"


class RunState(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    PLANNED = "planned"
    PROVISIONING = "provisioning"
    READY = "ready"
    EXECUTING = "executing"
    COLLECTING = "collecting"
    SCORING = "scoring"
    CLEANING = "cleaning"
    CLOSED = "closed"
    DEGRADED = "degraded"
    INVALID = "invalid"
    STOPPED = "stopped"


@dataclass(frozen=True)
class LifecycleSpec[S: StrEnum]:
    """Static description of a lifecycle."""

    name: str
    state_type: type[S]
    initial: S
    primary: Mapping[S, frozenset[S]]
    """Explicit transitions between primary (non-exception) states."""
    terminal: frozenset[S]
    degraded: S
    halted: frozenset[S]
    """Exception states that can only move to recovery (Invalid, Stopped)."""
    recovery: S
    """Where exception states go to finish safely (Teardown / Cleaning)."""
    _all: tuple[S, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_all", tuple(self.state_type))
        exceptional = self.exception_states
        declared = set(self.primary) | {t for ts in self.primary.values() for t in ts}
        if declared & exceptional:
            raise InvariantViolationError(
                f"{self.name}: exception states must not appear in the primary table"
            )
        if any(self.primary.get(t) for t in self.terminal):
            raise InvariantViolationError(f"{self.name}: terminal states must have no exits")

    @property
    def states(self) -> tuple[S, ...]:
        return self._all

    @property
    def exception_states(self) -> frozenset[S]:
        return frozenset({self.degraded, *self.halted})

    def coerce(self, state: S | str) -> S:
        try:
            return self.state_type(state)
        except ValueError:
            raise InvalidTransitionError(
                f"{self.name}: unknown state {state!r}",
                code="unknown_state",
                details={"lifecycle": self.name, "state": str(state)},
            ) from None

    def targets(self, state: S, resume: S | None = None) -> frozenset[S]:
        """Legal next states from ``state``.

        ``resume`` is the primary state a Degraded machine came from; it is the only extra
        target Degraded gains and is ignored for every other state.
        """
        if state in self.terminal:
            return frozenset()
        if state == self.degraded:
            out = {self.recovery, *self.halted}
            if resume is not None and resume not in self.exception_states:
                out.add(resume)
            return frozenset(out - {state})
        if state in self.halted:
            return frozenset({self.recovery, *self.halted} - {state})
        return frozenset(self.primary.get(state, frozenset()) | self.exception_states)

    def is_legal(self, source: S, target: S, resume: S | None = None) -> bool:
        return target in self.targets(source, resume)


def _chain[S: StrEnum](states: Iterable[S]) -> dict[S, set[S]]:
    seq = list(states)
    return {a: {b} for a, b in itertools.pairwise(seq)}


def _freeze_table[S: StrEnum](table: dict[S, set[S]]) -> dict[S, frozenset[S]]:
    return {k: frozenset(v) for k, v in table.items()}


_range_table = _chain(
    [
        RangeState.DRAFT,
        RangeState.VALIDATING,
        RangeState.WAITING_FOR_APPROVAL,
        RangeState.SCHEDULED,
        RangeState.PROVISIONING,
        RangeState.CONFIGURING,
        RangeState.READINESS_VERIFICATION,
        RangeState.ACTIVE,
        RangeState.EXPIRING,
        RangeState.TEARDOWN,
        RangeState.ARCHIVED,
    ]
)
# Validation failed or approval rejected: back to Draft for rework.
_range_table[RangeState.VALIDATING].add(RangeState.DRAFT)
_range_table[RangeState.WAITING_FOR_APPROVAL].add(RangeState.DRAFT)
# Cancel before provisioning: teardown releases the reservation (nothing else exists).
_range_table[RangeState.SCHEDULED].add(RangeState.TEARDOWN)
# Reset to checkpoint: reconfigure and re-verify readiness.
_range_table[RangeState.ACTIVE].add(RangeState.CONFIGURING)
# Closeout before the window ends.
_range_table[RangeState.ACTIVE].add(RangeState.TEARDOWN)
# Extension granted while expiring, before teardown begins (D14).
_range_table[RangeState.EXPIRING].add(RangeState.ACTIVE)
# Suspend and resume (D14): the reservation and addresses are kept while suspended.
_range_table[RangeState.ACTIVE].add(RangeState.SUSPENDED)
_range_table[RangeState.SUSPENDED] = {RangeState.ACTIVE}
# Reset to checkpoint (D14): re-verify readiness afterwards, then back to Active.
_range_table[RangeState.ACTIVE].add(RangeState.RESETTING)
_range_table[RangeState.RESETTING] = {RangeState.READINESS_VERIFICATION}

RANGE_LIFECYCLE: LifecycleSpec[RangeState] = LifecycleSpec(
    name="range",
    state_type=RangeState,
    initial=RangeState.DRAFT,
    primary=_freeze_table(_range_table),
    terminal=frozenset({RangeState.ARCHIVED}),
    degraded=RangeState.DEGRADED,
    halted=frozenset({RangeState.INVALID, RangeState.STOPPED}),
    recovery=RangeState.TEARDOWN,
)

RUN_LIFECYCLE: LifecycleSpec[RunState] = LifecycleSpec(
    name="run",
    state_type=RunState,
    initial=RunState.DRAFT,
    primary=_freeze_table(
        _chain(
            [
                RunState.DRAFT,
                RunState.APPROVED,
                RunState.PLANNED,
                RunState.PROVISIONING,
                RunState.READY,
                RunState.EXECUTING,
                RunState.COLLECTING,
                RunState.SCORING,
                RunState.CLEANING,
                RunState.CLOSED,
            ]
        )
    ),
    terminal=frozenset({RunState.CLOSED}),
    degraded=RunState.DEGRADED,
    halted=frozenset({RunState.INVALID, RunState.STOPPED}),
    recovery=RunState.CLEANING,
)


class TransitionRecord(DomainModel):
    """One recorded state change."""

    lifecycle: str
    subject_id: str
    sequence: PositiveInt
    from_state: str
    to_state: str
    at: UtcDatetime
    actor: Name
    reason: Text = ""


class StateMachine[S: StrEnum]:
    """A lifecycle instance for one subject, with an append-only transition history."""

    def __init__(
        self,
        spec: LifecycleSpec[S],
        clock: Clock,
        *,
        subject_id: str,
    ) -> None:
        self._spec = spec
        self._clock = clock
        self._subject_id = subject_id
        self._state: S = spec.initial
        self._resume: S | None = None
        self._history: list[TransitionRecord] = []

    @classmethod
    def restore(
        cls,
        spec: LifecycleSpec[S],
        clock: Clock,
        *,
        subject_id: str,
        history: Iterable[TransitionRecord],
    ) -> StateMachine[S]:
        """Rebuild a machine by replaying a persisted history from the initial state.

        A history that is out of sequence, for another subject, timestamped out of order,
        or contains an illegal transition raises ``InvariantViolationError`` (corruption or
        tampering).
        """
        machine = cls(spec, clock, subject_id=subject_id)
        for expected_seq, record in enumerate(history, start=1):
            problem = None
            if record.lifecycle != spec.name or record.subject_id != subject_id:
                problem = "belongs to another lifecycle or subject"
            elif record.sequence != expected_seq:
                problem = f"has sequence {record.sequence}, expected {expected_seq}"
            elif record.from_state != machine._state.value:
                problem = f"starts from {record.from_state!r}, machine is in {machine._state!r}"
            elif not machine.can_transition(record.to_state):
                problem = f"is an illegal transition to {record.to_state!r}"
            elif machine._history and record.at < machine._history[-1].at:
                problem = "is timestamped before the previous record"
            if problem is not None:
                raise InvariantViolationError(
                    f"{spec.name} history for {subject_id!r}: record {expected_seq} {problem}",
                    code="corrupt_history",
                    details={"subject_id": subject_id, "sequence": expected_seq},
                )
            machine._apply(spec.coerce(record.to_state))
            machine._history.append(record)
        return machine

    @property
    def spec(self) -> LifecycleSpec[S]:
        return self._spec

    @property
    def subject_id(self) -> str:
        return self._subject_id

    @property
    def state(self) -> S:
        return self._state

    @property
    def resume_state(self) -> S | None:
        """The primary state Degraded may return to (``None`` unless Degraded)."""
        return self._resume if self._state == self._spec.degraded else None

    @property
    def history(self) -> tuple[TransitionRecord, ...]:
        return tuple(self._history)

    @property
    def is_terminal(self) -> bool:
        return self._state in self._spec.terminal

    def allowed_targets(self) -> frozenset[S]:
        return self._spec.targets(self._state, self.resume_state)

    def can_transition(self, target: S | str) -> bool:
        try:
            to = self._spec.coerce(target)
        except InvalidTransitionError:
            return False
        return to in self.allowed_targets()

    def transition(self, target: S | str, *, actor: str, reason: str = "") -> TransitionRecord:
        """Move to ``target`` or raise ``InvalidTransitionError`` (state unchanged)."""
        to = self._spec.coerce(target)
        allowed = self.allowed_targets()
        if to not in allowed:
            raise InvalidTransitionError(
                f"{self._spec.name} {self._subject_id!r}: {self._state.value} -> {to.value} "
                "is not allowed",
                details={
                    "lifecycle": self._spec.name,
                    "subject_id": self._subject_id,
                    "from": self._state.value,
                    "to": to.value,
                    "allowed": sorted(s.value for s in allowed),
                },
            )
        record = TransitionRecord(
            lifecycle=self._spec.name,
            subject_id=self._subject_id,
            sequence=len(self._history) + 1,
            from_state=self._state.value,
            to_state=to.value,
            at=self._clock.now(),
            actor=actor,
            reason=reason,
        )
        self._apply(to)
        self._history.append(record)
        return record

    def _apply(self, to: S) -> None:
        if to == self._spec.degraded and self._state not in self._spec.exception_states:
            self._resume = self._state
        elif to not in self._spec.exception_states:
            self._resume = None
        self._state = to


def range_state_machine(clock: Clock, *, subject_id: str) -> StateMachine[RangeState]:
    return StateMachine(RANGE_LIFECYCLE, clock, subject_id=subject_id)


def run_state_machine(clock: Clock, *, subject_id: str) -> StateMachine[RunState]:
    return StateMachine(RUN_LIFECYCLE, clock, subject_id=subject_id)
