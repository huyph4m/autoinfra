"""T39 review round 2: a reservation that recorded a custom-role grant is refused cleanly
(``grant_not_requested``), never an AttributeError."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.api import schemas as m
from cyberrange.api.routes.access import _grant_spec
from cyberrange.domain import DEFAULT_EPOCH, PolicyDeniedError, Reservation, Role, TimeWindow


def _reservation(role: str) -> Reservation:
    return Reservation.parse(
        {
            "id": "res_1",
            "tenant": "tenant-a",
            "owner": "owner-1",
            "window": TimeWindow(
                start=DEFAULT_EPOCH + timedelta(hours=1), end=DEFAULT_EPOCH + timedelta(hours=9)
            ),
            "access_grants": [
                {
                    "principal": "user-1",
                    "role": role,
                    "kind": "user_vpn",
                    "protocol": "wireguard",
                    "targets": ["seg-1"],
                }
            ],
            "correlation_id": "cor_1",
            "created_at": DEFAULT_EPOCH,
        }
    )


def test_custom_role_recorded_grant_is_refused_with_grant_not_requested() -> None:
    body = m.AccessGrantRequest(protocol="wireguard", targets=["seg-1"], role=Role.TRAINEE)
    with pytest.raises(PolicyDeniedError) as err:
        _grant_spec("user-1", Role.TRAINEE, body, _reservation("acme.soc_lead"))
    assert err.value.code == "grant_not_requested"
    assert err.value.details["role"] == "acme.soc_lead"


def test_builtin_role_recorded_grant_still_matches() -> None:
    body = m.AccessGrantRequest(protocol="wireguard", targets=["seg-1"], role=Role.TRAINEE)
    spec = _grant_spec("user-1", Role.TRAINEE, body, _reservation("trainee"))
    assert spec.role is Role.TRAINEE and spec.targets == ("seg-1",)
