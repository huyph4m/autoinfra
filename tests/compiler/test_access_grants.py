"""T31 item 2: requested grantees (plan §10.2) are recorded on the reservation at compile time."""

from __future__ import annotations

import pytest

from cyberrange.compiler import CompilationError
from cyberrange.domain import AccessGrantSpec, AccessKind, CyberRangeError, Role, VpnProtocol

from .conftest import Env, window
from .topologies import approved, inline_topology


def _spec(principal: str, role: Role = Role.TRAINEE, *targets: str) -> AccessGrantSpec:
    return AccessGrantSpec(
        principal=principal,
        role=role,
        kind=AccessKind.USER_VPN,
        protocol=VpnProtocol.WIREGUARD,
        targets=targets or ("target",),
    )


def _node_ids(revision) -> set[str]:
    return {n.id for n in revision.topology.nodes}


def test_requested_grantees_are_recorded_on_the_reservation(env: Env) -> None:
    revision = approved(inline_topology())
    target = sorted(_node_ids(revision))[0]
    grants = [_spec("trainee-2", Role.TRAINEE, target), _spec("trainee-1", Role.TRAINEE, target)]
    result = env.compiler.compile(
        revision, window=window(), actor="alice", owner="trainer-1", access_grants=grants
    )
    recorded = env.reservations.get(result.reservation.id).reservation.access_grants
    assert [g.principal for g in recorded] == ["trainee-1", "trainee-2"]  # canonical order
    assert result.reservation.reservation.access_grants == recorded
    # the recorded grantees are reservation members, the owner stays one
    assert env.reservations.get(result.reservation.id).reservation.is_member("trainee-1")
    assert env.reservations.get(result.reservation.id).reservation.is_member("trainer-1")
    assert not env.reservations.get(result.reservation.id).reservation.is_member("stranger")


def test_without_grants_nothing_is_recorded(env: Env) -> None:
    result = env.compiler.compile(approved(inline_topology()), window=window(), actor="alice")
    assert result.reservation.reservation.access_grants == ()


def test_grants_count_against_the_access_grant_quota(env: Env) -> None:
    revision = approved(inline_topology())
    target = sorted(_node_ids(revision))[0]
    result = env.compiler.compile(
        revision, window=window(), actor="alice", access_grants=[_spec("t-1", Role.TRAINEE, target)]
    )
    assert result.reservation.reservation.quota.access_grants == 1


@pytest.mark.parametrize("problem", ["unknown_node", "duplicate"])
def test_invalid_grantees_are_rejected_before_any_side_effect(env: Env, problem: str) -> None:
    revision = approved(inline_topology())
    target = sorted(_node_ids(revision))[0]
    grants = (
        [_spec("t-1", Role.TRAINEE, "no-such-node")]
        if problem == "unknown_node"
        else [_spec("t-1", Role.TRAINEE, target), _spec("t-1", Role.TRAINER, target)]
    )
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(revision, window=window(), actor="alice", access_grants=grants)
    assert err.value.code == "access_grant_invalid"
    assert env.reservations.list() == ()
    assert env.allocations.list(include_released=True) == ()


def test_the_same_key_with_other_grantees_is_not_a_replay(env: Env) -> None:
    revision = approved(inline_topology())
    target = sorted(_node_ids(revision))[0]
    first = env.compiler.compile(
        revision,
        window=window(),
        actor="alice",
        idempotency_key="k-1",
        access_grants=[_spec("t-1", Role.TRAINEE, target)],
    )
    replay = env.compiler.compile(
        revision,
        window=window(),
        actor="alice",
        idempotency_key="k-1",
        access_grants=[_spec("t-1", Role.TRAINEE, target)],
    )
    assert replay.reservation.id == first.reservation.id and len(env.reservations.list()) == 1
    with pytest.raises(CyberRangeError) as err:
        env.compiler.compile(
            revision,
            window=window(),
            actor="alice",
            idempotency_key="k-1",
            access_grants=[_spec("t-2", Role.TRAINEE, target)],
        )
    assert err.value.code == "idempotency_conflict"
    assert len(env.reservations.list()) == 1
