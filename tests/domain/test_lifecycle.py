"""Acceptance 3: every legal transition succeeds and every other pair raises, exhaustively.

The expected tables below are written out independently of the implementation. Every
reachable machine configuration (state, plus for Degraded the state it came from) is
reached by driving a real StateMachine along legal transitions, then every possible target
state is attempted from it.
"""

from __future__ import annotations

from collections import deque
from datetime import timedelta
from enum import StrEnum

import pytest

from cyberrange.domain import (
    RANGE_LIFECYCLE,
    RUN_LIFECYCLE,
    FixedClock,
    InvalidTransitionError,
    InvariantViolationError,
    LifecycleSpec,
    RangeState,
    RunState,
    StateMachine,
    TransitionRecord,
    range_state_machine,
    run_state_machine,
)

R = RangeState
U = RunState

RANGE_PRIMARY: set[tuple[RangeState, RangeState]] = {
    (R.DRAFT, R.VALIDATING),
    (R.VALIDATING, R.WAITING_FOR_APPROVAL),
    (R.VALIDATING, R.DRAFT),
    (R.WAITING_FOR_APPROVAL, R.SCHEDULED),
    (R.WAITING_FOR_APPROVAL, R.DRAFT),
    (R.SCHEDULED, R.PROVISIONING),
    (R.SCHEDULED, R.TEARDOWN),
    (R.PROVISIONING, R.CONFIGURING),
    (R.CONFIGURING, R.READINESS_VERIFICATION),
    (R.READINESS_VERIFICATION, R.ACTIVE),
    (R.ACTIVE, R.EXPIRING),
    (R.ACTIVE, R.CONFIGURING),
    (R.ACTIVE, R.TEARDOWN),
    (R.EXPIRING, R.TEARDOWN),
    (R.EXPIRING, R.ACTIVE),
    # T39 / D14
    (R.ACTIVE, R.SUSPENDED),
    (R.SUSPENDED, R.ACTIVE),
    (R.ACTIVE, R.RESETTING),
    (R.RESETTING, R.READINESS_VERIFICATION),
    (R.TEARDOWN, R.ARCHIVED),
}
RUN_PRIMARY: set[tuple[RunState, RunState]] = {
    (U.DRAFT, U.APPROVED),
    (U.APPROVED, U.PLANNED),
    (U.PLANNED, U.PROVISIONING),
    (U.PROVISIONING, U.READY),
    (U.READY, U.EXECUTING),
    (U.EXECUTING, U.COLLECTING),
    (U.COLLECTING, U.SCORING),
    (U.SCORING, U.CLEANING),
    (U.CLEANING, U.CLOSED),
}

CASES = [
    pytest.param(RANGE_LIFECYCLE, RANGE_PRIMARY, R.ARCHIVED, R.TEARDOWN, id="range"),
    pytest.param(RUN_LIFECYCLE, RUN_PRIMARY, U.CLOSED, U.CLEANING, id="run"),
]


def expected_targets(
    spec: LifecycleSpec[StrEnum],
    primary: set[tuple[StrEnum, StrEnum]],
    terminal: StrEnum,
    recovery: StrEnum,
    state: StrEnum,
    came_from: StrEnum | None,
) -> set[StrEnum]:
    t = spec.state_type
    degraded, invalid, stopped = t("degraded"), t("invalid"), t("stopped")
    if state == terminal:
        return set()
    if state == degraded:
        assert came_from is not None
        return {recovery, invalid, stopped, came_from}
    if state == invalid:
        return {recovery, stopped}
    if state == stopped:
        return {recovery, invalid}
    return {b for a, b in primary if a == state} | {degraded, invalid, stopped}


Config = tuple[StrEnum, StrEnum | None]


def reachable_configs(spec: LifecycleSpec[StrEnum]) -> dict[Config, list[StrEnum]]:
    """BFS over (state, resume) configurations using a real machine; returns a path to each."""
    paths: dict[Config, list[StrEnum]] = {(spec.initial, None): []}
    queue: deque[Config] = deque(paths)
    while queue:
        config = queue.popleft()
        machine = drive(spec, paths[config])
        for target in spec.states:
            if not machine.can_transition(target):
                continue
            nxt = drive(spec, [*paths[config], target])
            key = (nxt.state, nxt.resume_state)
            if key not in paths:
                paths[key] = [*paths[config], target]
                queue.append(key)
    return paths


def drive(spec: LifecycleSpec[StrEnum], path: list[StrEnum]) -> StateMachine[StrEnum]:
    machine = StateMachine(spec, FixedClock(), subject_id="subject-1")
    for target in path:
        machine.transition(target, actor="tester")
    return machine


@pytest.mark.parametrize("spec,primary,terminal,recovery", CASES)
def test_every_state_is_reachable(spec, primary, terminal, recovery) -> None:
    configs = reachable_configs(spec)
    assert {state for state, _ in configs} == set(spec.states)
    degraded = spec.state_type("degraded")
    # Degraded is reachable from every non-terminal, non-exception state.
    resumes = {resume for state, resume in configs if state == degraded}
    assert resumes == set(spec.states) - {terminal} - spec.exception_states


@pytest.mark.parametrize("spec,primary,terminal,recovery", CASES)
def test_exhaustive_transition_product(spec, primary, terminal, recovery) -> None:
    configs = reachable_configs(spec)
    checked = 0
    for (state, resume), path in sorted(configs.items(), key=lambda kv: str(kv[0])):
        legal = expected_targets(spec, primary, terminal, recovery, state, resume)
        assert spec.targets(state, resume) == legal, (state, resume)
        for target in spec.states:
            machine = drive(spec, path)
            before = machine.history
            if target in legal:
                record = machine.transition(target, actor="tester", reason="exhaustive")
                assert machine.state == target
                assert record.from_state == state.value and record.to_state == target.value
                assert machine.history == (*before, record)
            else:
                with pytest.raises(InvalidTransitionError) as info:
                    machine.transition(target, actor="tester")
                assert info.value.code == "invalid_transition"
                assert info.value.details["from"] == state.value
                assert info.value.details["to"] == target.value
                assert machine.state == state and machine.history == before
            checked += 1
    assert checked == len(configs) * len(spec.states)


@pytest.mark.parametrize("spec,primary,terminal,recovery", CASES)
def test_pure_table_product(spec, primary, terminal, recovery) -> None:
    """``is_legal`` agrees with the expected table for every (from, to) pair."""
    degraded = spec.state_type("degraded")
    for source in spec.states:
        resumes = (
            sorted(set(spec.states) - {terminal} - spec.exception_states)
            if source == degraded
            else [None]
        )
        for resume in resumes:
            legal = expected_targets(spec, primary, terminal, recovery, source, resume)
            for target in spec.states:
                assert spec.is_legal(source, target, resume) == (target in legal)


@pytest.mark.parametrize("spec,primary,terminal,recovery", CASES)
def test_terminal_has_no_exits(spec, primary, terminal, recovery) -> None:
    assert spec.terminal == frozenset({terminal})
    assert spec.targets(terminal) == frozenset()


def test_degraded_returns_only_to_where_it_came_from() -> None:
    m = range_state_machine(FixedClock(), subject_id="rng-1")
    for s in [R.VALIDATING, R.WAITING_FOR_APPROVAL, R.SCHEDULED, R.PROVISIONING]:
        m.transition(s, actor="op")
    m.transition(R.DEGRADED, actor="monitor", reason="adapter timeout")
    assert m.resume_state == R.PROVISIONING
    assert m.allowed_targets() == {R.PROVISIONING, R.TEARDOWN, R.INVALID, R.STOPPED}
    with pytest.raises(InvalidTransitionError):
        m.transition(R.ACTIVE, actor="op")
    m.transition(R.PROVISIONING, actor="op", reason="recovered")
    assert m.resume_state is None


def test_halted_states_cannot_return_to_degraded_or_primary() -> None:
    m = run_state_machine(FixedClock(), subject_id="run_1")
    for s in [U.APPROVED, U.PLANNED, U.PROVISIONING, U.READY, U.EXECUTING]:
        m.transition(s, actor="ctl")
    m.transition(U.DEGRADED, actor="monitor")
    m.transition(U.INVALID, actor="monitor", reason="telemetry loss")
    assert m.allowed_targets() == {U.CLEANING, U.STOPPED}
    for bad in [U.DEGRADED, U.EXECUTING, U.CLOSED]:
        with pytest.raises(InvalidTransitionError):
            m.transition(bad, actor="ctl")
    m.transition(U.STOPPED, actor="operator", reason="emergency stop")
    m.transition(U.CLEANING, actor="ctl")
    m.transition(U.CLOSED, actor="ctl")
    assert m.is_terminal and m.allowed_targets() == frozenset()


def test_unknown_state_is_rejected() -> None:
    m = run_state_machine(FixedClock(), subject_id="run_1")
    with pytest.raises(InvalidTransitionError) as info:
        m.transition("bogus", actor="x")
    assert info.value.code == "unknown_state"
    assert not m.can_transition("bogus")
    m.transition("approved", actor="x")  # string values are accepted
    assert m.state is U.APPROVED


def test_history_records_time_actor_and_sequence() -> None:
    clock = FixedClock()
    m = run_state_machine(clock, subject_id="run_7")
    first = m.transition(U.APPROVED, actor="olga", reason="approved by test owner")
    clock.advance(60)
    second = m.transition(U.PLANNED, actor="resolver")
    assert [r.sequence for r in m.history] == [1, 2]
    assert first.at == clock.now().replace(minute=0) and second.at == clock.now()
    assert first.lifecycle == "run" and first.subject_id == "run_7" and first.actor == "olga"
    with pytest.raises(Exception):  # noqa: B017 - frozen record
        first.actor = "mallory"  # type: ignore[misc]


def test_restore_replays_history() -> None:
    clock = FixedClock()
    m = range_state_machine(clock, subject_id="rng-1")
    for s in [R.VALIDATING, R.WAITING_FOR_APPROVAL, R.SCHEDULED, R.PROVISIONING, R.DEGRADED]:
        m.transition(s, actor="op")
    stored = [TransitionRecord.from_json(r.to_json()) for r in m.history]
    restored = StateMachine.restore(RANGE_LIFECYCLE, clock, subject_id="rng-1", history=stored)
    assert restored.state == R.DEGRADED and restored.resume_state == R.PROVISIONING
    assert restored.history == m.history
    restored.transition(R.PROVISIONING, actor="op")


@pytest.mark.parametrize(
    "tamper", ["skip", "reorder", "subject", "illegal", "lifecycle", "timestamp"]
)
def test_restore_rejects_corrupt_history(tamper: str) -> None:
    clock = FixedClock()
    m = range_state_machine(clock, subject_id="rng-1")
    for s in [R.VALIDATING, R.WAITING_FOR_APPROVAL, R.SCHEDULED]:
        clock.advance(10)
        m.transition(s, actor="op")
    history = list(m.history)
    if tamper == "skip":
        history.pop(1)
    elif tamper == "reorder":
        history[0], history[1] = history[1], history[0]
    elif tamper == "subject":
        history[2] = history[2].evolve(subject_id="rng-2")
    elif tamper == "lifecycle":
        history[2] = history[2].evolve(lifecycle="run")
    elif tamper == "timestamp":
        history[2] = history[2].evolve(at=history[1].at - timedelta(seconds=1))
    else:
        history[2] = history[2].evolve(to_state=R.ACTIVE.value)
    with pytest.raises(InvariantViolationError) as info:
        StateMachine.restore(RANGE_LIFECYCLE, clock, subject_id="rng-1", history=history)
    assert info.value.code == "corrupt_history"


def test_spec_rejects_exception_states_in_primary_table() -> None:
    with pytest.raises(InvariantViolationError):
        LifecycleSpec(
            name="bad",
            state_type=RunState,
            initial=U.DRAFT,
            primary={U.DRAFT: frozenset({U.STOPPED})},
            terminal=frozenset({U.CLOSED}),
            degraded=U.DEGRADED,
            halted=frozenset({U.INVALID, U.STOPPED}),
            recovery=U.CLEANING,
        )


# ---- T39 (D14): suspend/resume, reset, extension, emergency stop


def _to_active() -> StateMachine[RangeState]:
    m = range_state_machine(FixedClock(), subject_id="rng-1")
    for s in [
        R.VALIDATING,
        R.WAITING_FOR_APPROVAL,
        R.SCHEDULED,
        R.PROVISIONING,
        R.CONFIGURING,
        R.READINESS_VERIFICATION,
        R.ACTIVE,
    ]:
        m.transition(s, actor="op")
    return m


def test_suspend_and_resume_round_trip() -> None:
    m = _to_active()
    m.transition(R.SUSPENDED, actor="op", reason="pause overnight")
    assert m.allowed_targets() == {R.ACTIVE, R.DEGRADED, R.INVALID, R.STOPPED}
    m.transition(R.ACTIVE, actor="op", reason="resume")
    assert m.state is R.ACTIVE


def test_reset_goes_through_resetting_then_readiness_verification() -> None:
    m = _to_active()
    m.transition(R.RESETTING, actor="op")
    assert m.allowed_targets() == {R.READINESS_VERIFICATION, R.DEGRADED, R.INVALID, R.STOPPED}
    for bad in (R.ACTIVE, R.CONFIGURING, R.SUSPENDED, R.TEARDOWN):
        with pytest.raises(InvalidTransitionError):
            m.transition(bad, actor="op")
    m.transition(R.READINESS_VERIFICATION, actor="op")
    m.transition(R.ACTIVE, actor="op")


def test_extension_while_expiring_returns_to_active() -> None:
    m = _to_active()
    m.transition(R.EXPIRING, actor="clock")
    m.transition(R.ACTIVE, actor="op", reason="extended")
    assert m.state is R.ACTIVE


@pytest.mark.parametrize("state", [R.VALIDATING, R.WAITING_FOR_APPROVAL])
def test_rework_returns_to_draft(state: RangeState) -> None:
    m = range_state_machine(FixedClock(), subject_id="rng-1")
    m.transition(R.VALIDATING, actor="op")
    if state is R.WAITING_FOR_APPROVAL:
        m.transition(R.WAITING_FOR_APPROVAL, actor="op")
    m.transition(R.DRAFT, actor="op")
    assert m.state is R.DRAFT


def test_degraded_can_resume_suspended_and_resetting() -> None:
    for via in (R.SUSPENDED, R.RESETTING):
        m = _to_active()
        m.transition(via, actor="op")
        m.transition(R.DEGRADED, actor="monitor")
        assert m.resume_state is via
        m.transition(via, actor="op")


def test_stopped_has_no_path_back_to_active() -> None:
    """Emergency stop is final: from Stopped no sequence of transitions reaches Active
    (or any non-exception primary state other than the recovery chain)."""
    seen = {R.STOPPED}
    queue = [R.STOPPED]
    while queue:
        state = queue.pop()
        for nxt in RANGE_LIFECYCLE.targets(state):  # no resume state: Stopped never degrades
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    assert R.ACTIVE not in seen
    assert seen == {R.STOPPED, R.INVALID, R.TEARDOWN, R.ARCHIVED, R.DEGRADED}  # via Teardown
