"""IPAM and ID allocators (AC4) and the allocation service."""

from __future__ import annotations

import ipaddress
import itertools
import random
from typing import Any

import pytest

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    IdempotencyConflictError,
    NotFoundError,
    PolicyDeniedError,
)
from cyberrange.inventory import (
    AllocationKind,
    AllocationRequest,
    first_free_subnet,
)

from .conftest import Env, request, window


def _req(**data: Any) -> AllocationRequest:
    return AllocationRequest.parse(data)


def _subnet(purpose: str, prefix_length: int, **extra: Any) -> AllocationRequest:
    return _req(
        kind="subnet", purpose=purpose, plane="lab_data", prefix_length=prefix_length, **extra
    )


def _held(env: Env, **overrides: Any) -> str:
    return env.reservations.reserve(request(**overrides), actor="a").record.id


# ------------------------------------------------------------------ pure algorithm


def test_first_free_subnet_is_lowest_aligned_gap() -> None:
    pool = ipaddress.ip_network("10.0.0.0/24")
    used = [ipaddress.ip_network("10.0.0.0/26"), ipaddress.ip_network("10.0.0.128/27")]
    assert str(first_free_subnet(pool, 26, used)) == "10.0.0.64/26"
    assert first_free_subnet(pool, 25, used) is None  # neither /25 half is free
    assert str(first_free_subnet(pool, 27, used)) == "10.0.0.64/27"
    assert str(first_free_subnet(pool, 28, [*used, ipaddress.ip_network("10.0.0.64/26")])) == (
        "10.0.0.160/28"
    )
    assert first_free_subnet(pool, 23, []) is None  # larger than the pool
    huge = ipaddress.ip_network("10.0.0.0/8")
    assert str(first_free_subnet(huge, 30, [ipaddress.ip_network("10.0.0.0/9")])) == "10.128.0.0/30"


def test_random_allocations_never_overlap() -> None:
    rng = random.Random(7)
    pool = ipaddress.ip_network("10.0.0.0/20")
    used: list[ipaddress.IPv4Network] = []
    for _ in range(400):
        if used and rng.random() < 0.3:
            used.pop(rng.randrange(len(used)))
            continue
        found = first_free_subnet(pool, rng.choice([24, 26, 28, 30]), used)
        if found is not None:
            assert found.subnet_of(pool)  # type: ignore[arg-type]
            used.append(found)  # type: ignore[arg-type]
        for a, b in itertools.combinations(used, 2):
            assert not a.overlaps(b)


# ------------------------------------------------------------------- AC4 via service


def test_service_never_hands_out_overlapping_subnets(env: Env) -> None:
    rid = _held(env)
    other = _held(env, tenant="tenant-b", window=window(0, 4))
    got = env.allocations.allocate(
        rid, [_subnet("a", 24), _subnet("b", 26), _subnet("c", 30)], actor="a"
    )
    got += env.allocations.allocate(other, [_subnet("a", 24), _subnet("b", 25)], actor="b")
    nets = [ipaddress.ip_network(a.value) for a in got]
    for a, b in itertools.combinations(nets, 2):
        assert not a.overlaps(b), (a, b)
    pool = ipaddress.ip_network("10.0.0.0/22")
    assert all(n.subnet_of(pool) for n in nets)  # type: ignore[arg-type]


def test_pool_exhaustion_is_a_clear_error_and_release_makes_reusable(env: Env) -> None:
    rid = _held(env)
    first = env.allocations.allocate(rid, [_subnet(f"s{i}", 24) for i in range(4)], actor="a")
    assert sorted(a.value for a in first) == [
        "10.0.0.0/24",
        "10.0.1.0/24",
        "10.0.2.0/24",
        "10.0.3.0/24",
    ]
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_subnet("s4", 24)], actor="a")
    assert err.value.code == "pool_exhausted"
    assert err.value.details["pools"] == ["lab"]
    assert "exhausted" in err.value.message
    freed = next(a for a in first if a.value == "10.0.2.0/24")
    released = env.allocations.release(freed.id, actor="a")
    assert released.released_at is not None
    (again,) = env.allocations.allocate(rid, [_subnet("s4", 24)], actor="a")
    assert again.value == "10.0.2.0/24"
    assert again.id != freed.id


def test_double_release_is_an_error(env: Env) -> None:
    rid = _held(env)
    (alloc,) = env.allocations.allocate(rid, [_subnet("a", 24)], actor="a")
    env.allocations.release(alloc.id, actor="a")
    with pytest.raises(ConflictError) as err:
        env.allocations.release(alloc.id, actor="a")
    assert err.value.code == "allocation_released"
    with pytest.raises(NotFoundError):
        env.allocations.release("alc_missing", actor="a")


def test_specific_subnet_requests(env: Env) -> None:
    rid = _held(env)
    (alloc,) = env.allocations.allocate(
        rid, [_subnet("fixed", 24, subnet="10.0.2.0/24")], actor="a"
    )
    assert alloc.value == "10.0.2.0/24" and alloc.pool == "lab"
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_subnet("clash", 25, subnet="10.0.2.128/25")], actor="a")
    assert err.value.code == "subnet_in_use"
    with pytest.raises(PolicyDeniedError) as err:
        env.allocations.allocate(rid, [_subnet("out", 24, subnet="192.168.0.0/24")], actor="a")
    assert err.value.code == "subnet_outside_pools"
    # the next automatic /24 skips the fixed one
    (auto,) = env.allocations.allocate(rid, [_subnet("auto", 23)], actor="a")
    assert auto.value == "10.0.0.0/23"


def test_pools_are_per_plane_and_per_tenant(env: Env) -> None:
    a = _held(env)
    b = _held(env, tenant="tenant-b", window=window(0, 4))
    mgmt = _req(kind="subnet", purpose="mgmt", plane="management", prefix_length=26)
    (alloc,) = env.allocations.allocate(a, [mgmt], actor="a")
    assert alloc.value == "10.9.0.0/26" and alloc.pool == "mgmt-a"
    with pytest.raises(PolicyDeniedError) as err:
        env.allocations.allocate(b, [mgmt], actor="b")
    assert err.value.code == "no_eligible_pool"
    evidence = _req(kind="subnet", purpose="ev", plane="evidence", prefix_length=24)
    with pytest.raises(PolicyDeniedError):
        env.allocations.allocate(a, [evidence], actor="a")
    # pool bounds: the lab pool allows /23 to /30 only
    with pytest.raises(DomainValidationError) as err:
        env.allocations.allocate(a, [_subnet("big", 22)], actor="a")
    assert err.value.code == "prefix_length_not_allowed"


def test_vlan_vxlan_vrf_dns_allocation_and_exhaustion(env: Env) -> None:
    rid = _held(env)
    vlans = env.allocations.allocate(
        rid, [_req(kind="vlan", purpose=f"v{i}") for i in range(3)], actor="a"
    )
    assert sorted(a.number for a in vlans) == [100, 101, 102]
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_req(kind="vlan", purpose="x", vlan=101)], actor="a")
    assert err.value.code == "vlan_in_use"
    with pytest.raises(PolicyDeniedError) as err:
        env.allocations.allocate(rid, [_req(kind="vlan", purpose="x", vlan=200)], actor="a")
    assert err.value.code == "vlan_outside_range"
    env.allocations.allocate(rid, [_req(kind="vlan", purpose="v3")], actor="a")
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_req(kind="vlan", purpose="v4")], actor="a")
    assert err.value.code == "vlan_pool_exhausted"
    env.allocations.release(vlans[1].id, actor="a")
    (reused,) = env.allocations.allocate(rid, [_req(kind="vlan", purpose="v4")], actor="a")
    assert reused.number == vlans[1].number

    vnis = env.allocations.allocate(
        rid, [_req(kind="vxlan", purpose="o1"), _req(kind="vxlan", purpose="o2")], actor="a"
    )
    assert [a.number for a in vnis] == [5000, 5001]
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_req(kind="vxlan", purpose="o3")], actor="a")
    assert err.value.code == "vni_pool_exhausted"

    vrfs = env.allocations.allocate(
        rid, [_req(kind="vrf", purpose=p) for p in ("a", "b", "c")], actor="a"
    )
    assert vrfs[0].value == f"cr-{rid.replace('_', '-')}-a"
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_req(kind="vrf", purpose="d")], actor="a")
    assert err.value.code == "vrf_pool_exhausted"

    (dns,) = env.allocations.allocate(
        rid, [_req(kind="dns_name", purpose="web", label="web")], actor="a"
    )
    assert dns.value == f"web.{rid.replace('_', '-')}.range.test.internal"


def test_esxi_site_without_vxlan_or_dns_fails_closed(env: Env) -> None:
    rid = _held(env, site="site-b")
    with pytest.raises(PolicyDeniedError) as err:
        env.allocations.allocate(rid, [_req(kind="vxlan", purpose="o")], actor="a")
    assert err.value.code == "vni_unavailable"
    with pytest.raises(PolicyDeniedError) as err:
        env.allocations.allocate(rid, [_req(kind="dns_name", purpose="w", label="w")], actor="a")
    assert err.value.code == "dns_unavailable"
    # VLANs come from the distributed switch's range-allocated VLAN range
    (vlan,) = env.allocations.allocate(rid, [_req(kind="vlan", purpose="seg")], actor="a")
    assert vlan.number == 100 and vlan.site == "site-b"


def test_sites_have_independent_pools(env: Env) -> None:
    a = _held(env)
    b = _held(env, site="site-b")
    (x,) = env.allocations.allocate(a, [_subnet("s", 24)], actor="a")
    (y,) = env.allocations.allocate(b, [_req(kind="vlan", purpose="v")], actor="a")
    (z,) = env.allocations.allocate(b, [_subnet("s", 24)], actor="a")
    assert x.value == z.value == "10.0.0.0/24"
    assert y.number == 100


def test_allocation_idempotency(env: Env) -> None:
    rid = _held(env)
    first = env.allocations.allocate(
        rid, [_subnet("lan", 24), _req(kind="vlan", purpose="lan")], actor="a"
    )
    events = len(env.audit.events)
    again = env.allocations.allocate(
        rid, [_subnet("lan", 24), _req(kind="vlan", purpose="lan")], actor="a"
    )
    assert again == first
    assert len(env.allocations.list()) == 2
    assert len(env.audit.events) == events
    with pytest.raises(IdempotencyConflictError):
        env.allocations.allocate(rid, [_subnet("lan", 25)], actor="a")
    with pytest.raises(IdempotencyConflictError):
        env.allocations.allocate(rid, [_subnet("x", 24), _subnet("x", 24)], actor="a")


def test_batch_is_atomic(env: Env) -> None:
    rid = _held(env)
    with pytest.raises(ConflictError):
        env.allocations.allocate(
            rid,
            [_subnet("a", 24), _req(kind="vlan", purpose="v", vlan=100), _subnet("b", 23)]
            + [_subnet(f"z{i}", 23) for i in range(2)],
            actor="a",
        )
    assert env.allocations.list(include_released=True) == ()
    failures = [e for e in env.audit.events if e.action == "allocation.allocate"]
    assert failures and failures[-1].outcome.value == "failure"


def test_allocation_requires_held_reservation(env: Env) -> None:
    rid = _held(env)
    with pytest.raises(NotFoundError):
        env.allocations.allocate("res_nope", [_subnet("a", 24)], actor="a")
    env.reservations.release(rid, actor="a")
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(rid, [_subnet("a", 24)], actor="a")
    assert err.value.code == "reservation_not_held"
    live = _held(env, window=window(0, 1))
    env.clock.set(window(0, 1).end)
    with pytest.raises(ConflictError) as err:
        env.allocations.allocate(live, [_subnet("a", 24)], actor="a")
    assert err.value.code == "reservation_expired"


def test_allocation_request_validation() -> None:
    for bad in (
        {"kind": "subnet", "purpose": "a", "plane": "lab_data"},
        {"kind": "subnet", "purpose": "a", "prefix_length": 24},
        {"kind": "vlan", "purpose": "a", "prefix_length": 24},
        {"kind": "vlan", "purpose": "a", "vlan": 4095},
        {"kind": "dns_name", "purpose": "a"},
        {"kind": "dns_name", "purpose": "a", "label": "Bad_Label"},
        {
            "kind": "subnet",
            "purpose": "a",
            "plane": "lab_data",
            "prefix_length": 24,
            "subnet": "10.0.0.0/25",
        },
        {"kind": "subnet", "purpose": "a", "plane": "lab_data", "prefix_length": 24, "x": 1},
    ):
        with pytest.raises(DomainValidationError):
            AllocationRequest.parse(bad)
    assert AllocationRequest.parse({"kind": "vrf", "purpose": "a"}).kind is AllocationKind.VRF
