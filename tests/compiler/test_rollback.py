"""AC4 (second half): when allocation fails midway, everything allocated is released.

Also covers the robustness guarantee that *any* failure after the reservation is made -
including a non-domain exception or a failing rollback - leaves no silent unmanaged
resources (plan §10.1; safety invariants 3-4).
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cyberrange.compiler import CompilationError
from cyberrange.compiler import planner as planner_mod
from cyberrange.domain import AuditOutcome, ConflictError
from cyberrange.inventory import ReservationState

from .conftest import StoreFactory, inventory_of, make_env, mock_site, window
from .topologies import approved, inline_topology, two_segment_topology

# A site whose lab pool holds exactly one /24: the first segment allocates, the second
# cannot, so the whole compile must roll back.
TINY = mock_site(
    "lab-tiny",
    network={
        "ip_pools": [
            {
                "name": "lab",
                "prefix": "10.10.0.0/24",
                "plane": "lab_data",
                "shared": True,
                "min_prefix_length": 24,
                "max_prefix_length": 24,
            },
        ],
        "vrf_limit": 4,
        "dns_zone": "range.tiny.internal",
    },
)


def test_allocation_failure_releases_everything(store_factory: StoreFactory) -> None:
    env = make_env(store_factory(), inventory=inventory_of(TINY))
    before = env.reservations.availability("lab-tiny", window())

    with pytest.raises(CompilationError) as err:
        env.compiler.compile(approved(two_segment_topology()), window=window(), actor="alice")
    assert err.value.code == "allocation_failed"
    assert "cause" in err.value.details

    # The reservation was made (compute held) but is now released; no live allocation
    # survives, and the site is exactly as free as before (safety invariants 3, 4).
    held = env.reservations.list(state=ReservationState.HELD)
    assert held == ()
    assert all(not a.is_live for a in env.allocations.list(include_released=True))
    after = env.reservations.availability("lab-tiny", window())
    assert after.free_capacity == before.free_capacity


def test_rollback_leaves_a_released_reservation_record(store_factory: StoreFactory) -> None:
    env = make_env(store_factory(), inventory=inventory_of(TINY))
    with pytest.raises(CompilationError):
        env.compiler.compile(approved(two_segment_topology()), window=window(), actor="alice")
    records = env.reservations.list()
    assert len(records) == 1
    assert records[0].state is ReservationState.RELEASED


def test_non_domain_exception_during_assembly_is_rolled_back(
    store_factory: StoreFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))
    before = env.reservations.availability("lab-1", window())

    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("non-domain planner bug during assembly")

    monkeypatch.setattr(planner_mod, "build_program", boom)
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    assert err.value.code == "allocation_failed"
    assert err.value.details["cause"] == "RuntimeError"

    assert env.reservations.list(state=ReservationState.HELD) == ()
    assert all(not a.is_live for a in env.allocations.list(include_released=True))
    after = env.reservations.availability("lab-1", window())
    assert after.free_capacity == before.free_capacity
    failures = env.audit.find(action="compiler.compile", outcome=AuditOutcome.FAILURE)
    assert failures and failures[-1].details["error"] == "RuntimeError"


def test_model_validation_error_during_assembly_is_rolled_back(
    store_factory: StoreFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))

    def bad_assembly(*_a: object, **_k: object) -> None:
        # A planner bug that produces an invalid step raises a pydantic ValidationError
        # (not a domain error) out of the plan-model construction.
        from cyberrange.compiler.model import PlanStep

        PlanStep(id="not-a-valid-step-id")

    monkeypatch.setattr(planner_mod, "build_program", bad_assembly)
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    assert err.value.code == "allocation_failed"
    assert err.value.details["cause"] == ValidationError.__name__
    assert env.reservations.list(state=ReservationState.HELD) == ()
    assert all(not a.is_live for a in env.allocations.list(include_released=True))


def test_failed_rollback_fails_closed_and_names_the_reservation(
    store_factory: StoreFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))

    def boom(*_a: object, **_k: object) -> None:
        raise CompilationError("boom", code="uncovered_element")

    def bad_release(*_a: object, **_k: object) -> None:
        raise ConflictError("cannot release", code="store_locked")

    monkeypatch.setattr(planner_mod, "build_program", boom)
    monkeypatch.setattr(env.reservations, "release", bad_release)
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    assert err.value.code == "rollback_failed"
    rid = err.value.details["reservation_id"]
    assert rid and rid in str(err.value)
    assert err.value.details["release_error"] == "store_locked"
    assert "operator_action" in err.value.details
    # We could not release it, so it is still held - and we said so (no false "released").
    assert len(env.reservations.list(state=ReservationState.HELD)) == 1
    failures = env.audit.find(action="compiler.compile", outcome=AuditOutcome.FAILURE)
    assert failures and failures[-1].details["error"] == "rollback_failed"


def test_reusing_a_key_after_release_fails_closed(store_factory: StoreFactory) -> None:
    from .topologies import inline_topology

    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))
    result = env.compiler.compile(
        approved(inline_topology()), window=window(), actor="alice", idempotency_key="k1"
    )
    env.reservations.release(result.reservation.id, actor="alice")
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(
            approved(inline_topology()), window=window(), actor="alice", idempotency_key="k1"
        )
    assert err.value.code == "stale_idempotency_key"


def test_successful_compile_on_a_roomy_site_allocates_two_subnets(
    store_factory: StoreFactory,
) -> None:
    env = make_env(store_factory(), inventory=inventory_of(mock_site("lab-1")))
    result = env.compiler.compile(approved(two_segment_topology()), window=window(), actor="alice")
    subnets = [a for a in result.allocations if a.kind.value == "subnet"]
    assert len(subnets) == 2
    assert len({a.value for a in subnets}) == 2  # non-overlapping
