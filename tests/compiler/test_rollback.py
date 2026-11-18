"""AC4 (second half): when allocation fails midway, everything allocated is released."""

from __future__ import annotations

import pytest

from cyberrange.compiler import CompilationError
from cyberrange.inventory import ReservationState

from .conftest import StoreFactory, inventory_of, make_env, mock_site, window
from .topologies import approved, two_segment_topology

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
