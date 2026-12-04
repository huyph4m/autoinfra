"""Reservation, time windows, locks, quotas and principals."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    ApprovalStatus,
    DomainValidationError,
    Principal,
    QuotaRequest,
    Reservation,
    ResourceKind,
    ResourceLock,
    Role,
    TimeWindow,
)

T0 = DEFAULT_EPOCH


def window(start_h: float, end_h: float) -> TimeWindow:
    return TimeWindow(start=T0 + timedelta(hours=start_h), end=T0 + timedelta(hours=end_h))


@pytest.mark.parametrize(
    "a,b,overlap",
    [
        ((0, 2), (1, 3), True),
        ((0, 2), (0.5, 1), True),  # containment
        ((0, 2), (0, 2), True),  # identical
        ((0, 2), (2, 3), False),  # touching (half-open)
        ((0, 1), (2, 3), False),
    ],
)
def test_time_window_overlap_is_symmetric(a: Any, b: Any, overlap: bool) -> None:
    wa, wb = window(*a), window(*b)
    assert wa.overlaps(wb) is overlap and wb.overlaps(wa) is overlap


def test_time_window_rules() -> None:
    w = window(0, 2)
    assert w.duration == timedelta(hours=2)
    assert w.contains(T0) and not w.contains(T0 + timedelta(hours=2))
    assert w.covers(window(0.5, 1)) and not w.covers(window(1, 3))
    for bad in [(1, 1), (2, 1)]:
        with pytest.raises(DomainValidationError) as info:
            TimeWindow.parse(
                {"start": T0 + timedelta(hours=bad[0]), "end": T0 + timedelta(hours=bad[1])}
            )
        assert info.value.details["errors"][0]["type"] == "empty_time_window"
    with pytest.raises(DomainValidationError):
        TimeWindow.parse({"start": datetime(2026, 1, 1), "end": datetime(2026, 1, 2)})
    with pytest.raises(DomainValidationError):
        w.contains(datetime(2026, 1, 1))  # naive instants are ambiguous


def test_lock_conflicts() -> None:
    dut = ResourceLock(kind=ResourceKind.PHYSICAL_DUT, resource_id="ips-01", window=window(0, 2))
    later = dut.evolve(window=window(2, 4))
    overlapping = dut.evolve(window=window(1, 3))
    other = dut.evolve(resource_id="ips-02")
    shared = dut.evolve(exclusive=False)
    assert dut.conflicts_with(overlapping) and overlapping.conflicts_with(dut)
    assert not dut.conflicts_with(later) and not dut.conflicts_with(other)
    assert dut.conflicts_with(shared)  # one side exclusive is enough
    assert not shared.conflicts_with(shared.evolve(window=window(1, 3)))


def test_quota_arithmetic() -> None:
    req = QuotaRequest(vcpu=8, memory_mb=4096, physical_duts=1)
    limit = QuotaRequest(vcpu=4, memory_mb=8192, physical_duts=1)
    assert req.exceeding(limit) == ("vcpu",)
    assert req.plus(req).vcpu == 16 and req.plus(req).exceeding(limit) == (
        "physical_duts",
        "vcpu",
    )
    with pytest.raises(DomainValidationError):
        QuotaRequest.parse({"vcpu": -1})


def reservation_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "res_000001",
        "tenant": "tenant-a",
        "owner": "trainer-1",
        "window": {"start": T0, "end": T0 + timedelta(hours=4)},
        "quota": {"vcpu": 16, "memory_mb": 32768, "physical_duts": 1},
        "locks": [
            {
                "kind": "physical_dut",
                "resource_id": "ips-01",
                "window": {"start": T0, "end": T0 + timedelta(hours=4)},
            },
        ],
        "access_grants": [
            {
                "principal": "trainee-1",
                "role": "trainee",
                "kind": "user_vpn",
                "protocol": "wireguard",
                "targets": ["jump-1"],
            },
        ],
        "correlation_id": "cor_000001",
        "idempotency_key": "client-req-42",
        "created_at": T0,
    }
    data.update(overrides)
    return data


def test_reservation_happy_path() -> None:
    res = Reservation.parse(reservation_data())
    assert res.approval_status is ApprovalStatus.PENDING
    assert not res.is_active_at(T0)  # not approved yet
    approved = res.evolve(approval_status=ApprovalStatus.APPROVED)
    assert approved.is_active_at(T0 + timedelta(hours=1))
    assert not approved.is_active_at(T0 + timedelta(hours=4))
    assert approved.expires_at == T0 + timedelta(hours=4)
    assert approved.is_expired_at(T0 + timedelta(hours=4))
    assert res.is_member("trainer-1") and res.is_member("trainee-1")
    assert not res.is_member("trainee-2")
    assert Reservation.from_yaml(res.to_yaml()) == res


@pytest.mark.parametrize(
    "overrides,code",
    [
        ({"id": "run_000001"}, "value_error"),
        (
            {
                "locks": [
                    {
                        "kind": "physical_dut",
                        "resource_id": "ips-01",
                        "window": {"start": T0, "end": T0 + timedelta(hours=5)},
                    }
                ]
            },
            "lock_outside_window",
        ),
        (
            {
                "locks": [
                    {
                        "kind": "license",
                        "resource_id": "l1",
                        "window": {"start": T0, "end": T0 + timedelta(hours=1)},
                    }
                ]
                * 2
            },
            "duplicate_lock",
        ),
        (
            {
                "access_grants": [
                    {
                        "principal": "t1",
                        "role": "trainee",
                        "kind": "jump_host",
                        "targets": ["jump-1"],
                    }
                ]
                * 2
            },
            "duplicate_access_grant",
        ),
        (
            {
                "access_grants": [
                    {
                        "principal": "t1",
                        "role": "trainee",
                        "kind": "user_vpn",
                        "targets": ["jump-1"],
                    }
                ]
            },
            "vpn_protocol_required",
        ),
        (
            {
                "access_grants": [
                    {"principal": "t1", "role": "trainee", "kind": "jump_host", "targets": []}
                ]
            },
            "too_short",
        ),
        ({"window": {"start": T0, "end": T0}}, "empty_time_window"),
        ({"surprise": True}, "extra_forbidden"),
    ],
)
def test_reservation_rejections(overrides: dict[str, Any], code: str) -> None:
    with pytest.raises(DomainValidationError) as info:
        Reservation.parse(reservation_data(**overrides))
    assert code in {e["type"] for e in info.value.details["errors"]}


def test_principal_roles_normalised_and_required() -> None:
    p = Principal(id="alice", tenant="tenant-a", roles=(Role.TRAINER, Role.TRAINEE, Role.TRAINER))
    assert p.roles == (Role.TRAINEE, Role.TRAINER) and p.has_role(Role.TRAINER)
    assert not p.has_role(Role.AUDITOR)
    with pytest.raises(DomainValidationError):
        Principal.parse({"id": "bob", "tenant": "tenant-a", "roles": []})
    with pytest.raises(DomainValidationError):
        Principal.parse({"id": "bob", "tenant": "tenant-a", "roles": ["Super User"]})
