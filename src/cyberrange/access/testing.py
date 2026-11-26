"""Test doubles and builders: an obviously fake key provider and a ready scope."""

from __future__ import annotations

from datetime import datetime, timedelta

from cyberrange.access.keys import KeyMaterial
from cyberrange.access.models import ReservationAccessScope, TargetRoute
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AccessGrantSpec,
    AccessKind,
    InvariantViolationError,
    Role,
    TimeWindow,
    VpnProtocol,
)


class FakeKeyProvider:
    """Deterministic fake: no real key exists, only ``FAKE-`` strings and secret refs."""

    def __init__(self, log: list[str] | None = None) -> None:
        self.calls: list[str] = log if log is not None else []
        self._live: dict[str, bool] = {}  # key_id -> revoked
        self._n = 0
        self._fail: dict[str, int] = {}

    def fail(self, operation: str, times: int = 1) -> None:
        self._fail[operation] = times

    def _enter(self, op: str, key_id: str = "") -> None:
        self.calls.append(f"keys.{op}{':' + key_id if key_id else ''}")
        if self._fail.get(op, 0) > 0:
            self._fail[op] -= 1
            raise InvariantViolationError(
                "injected key provider failure", code="injected_key_failure"
            )

    def issue(
        self,
        *,
        purpose: str,
        owner: str,
        reservation_id: str,
        protocol: VpnProtocol,
        expires_at: datetime,
    ) -> KeyMaterial:
        self._enter("issue")
        self._n += 1
        key_id = f"fake-key-{self._n:04d}"
        self._live[key_id] = False
        base = f"secret://fake/{purpose}/{key_id}"
        return KeyMaterial(
            key_id=key_id,
            private_key_ref=f"{base}/private",
            public_key=f"FAKE-PUBLIC-KEY-{self._n:04d}",
            psk_ref=f"{base}/psk" if protocol is VpnProtocol.WIREGUARD else None,
            cert_ref=f"{base}/cert" if protocol is VpnProtocol.OPENVPN else None,
        )

    def revoke(self, key_id: str) -> None:
        self._enter("revoke", key_id)
        if key_id in self._live:
            self._live[key_id] = True

    def destroy(self, key_id: str) -> None:
        self._enter("destroy", key_id)
        self._live.pop(key_id, None)

    def exists(self, key_id: str) -> bool:
        return key_id in self._live

    def is_revoked(self, key_id: str) -> bool:
        return self._live.get(key_id, True)


def sample_scope(
    reservation_id: str = "res_000001",
    *,
    tenant: str = "tenant-a",
    identities: tuple[str, ...] = ("alice", "bob"),
    protocol: VpnProtocol = VpnProtocol.WIREGUARD,
) -> ReservationAccessScope:
    """An approved 4-hour reservation with a jump host and a lab segment."""
    specs = tuple(
        AccessGrantSpec(
            principal=i,
            role=Role.TRAINEE,
            kind=AccessKind.USER_VPN,
            protocol=protocol,
            targets=("jump1", "lab-net"),
        )
        for i in identities
    )
    return ReservationAccessScope(
        reservation_id=reservation_id,
        tenant=tenant,
        correlation_id="cor_000001",
        window=TimeWindow(start=DEFAULT_EPOCH, end=DEFAULT_EPOCH + timedelta(hours=4)),
        approved=True,
        requested_grants=specs,
        targets={
            "jump1": (TargetRoute(node="jump1", prefix="10.20.1.10/32"),),
            "lab-net": (TargetRoute(node="lab-net", prefix="10.20.2.0/24"),),
            "mgmt-gw": (TargetRoute(node="mgmt-gw", prefix="10.99.0.5/32"),),
        },
        client_pool="10.250.0.0/28",
        dns=("10.20.1.53",),
        management_prefixes=("10.99.0.0/24",),
        tenant_prefixes={"tenant-a": ("10.20.0.0/16",), "tenant-b": ("10.30.0.0/16",)},
        range_prefixes=("10.20.0.0/16",),
    )
