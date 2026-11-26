"""Run identity and source isolation (plan §9 generator / traffic-path violation, §10.3).

Two seams the run controller drives when a stimulus must be contained:

* :class:`RunIdentityService` issues the short-lived *runner identity* a run's adapter
  calls use (a name plus ``secret://`` references; never a credential value) and revokes it
  at cleanup or on a violation.
* :class:`SourceIsolator` isolates the source segment of a violating stimulus.

Both ship with deterministic in-memory implementations (:class:`InMemoryRunIdentityService`,
:class:`RecordingSourceIsolator`); a site binds real ones behind the same protocols.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from cyberrange.domain import (
    DomainModel,
    FrozenMap,
    Name,
    ReservationId,
    SecretRef,
    Text,
)

ENGINE_CONTROL = "engine_control"
"""The credential name every stimulus ``WorkloadContext`` must carry (T11)."""


class RunIdentity(DomainModel):
    """The runner identity of one run: a service name and credential *references*."""

    name: Name
    run_id: str
    credentials: FrozenMap[Name, SecretRef]


@runtime_checkable
class RunIdentityService(Protocol):
    def issue(self, *, run_id: str, tenant: str, reservation_id: str) -> RunIdentity:
        """The runner identity for ``run_id`` (idempotent: the same run gets the same one)."""
        ...

    def revoke(self, name: str, *, reason: str) -> None:
        """Revoke the identity. Idempotent."""
        ...

    def is_revoked(self, name: str) -> bool: ...


class InMemoryRunIdentityService:
    def __init__(self) -> None:
        self._issued: dict[str, RunIdentity] = {}
        self._revoked: dict[str, str] = {}
        self._lock = threading.Lock()

    def issue(self, *, run_id: str, tenant: str, reservation_id: str) -> RunIdentity:
        name = f"runner-{run_id}"
        with self._lock:
            existing = self._issued.get(name)
            if existing is not None:
                return existing
            identity = RunIdentity(
                name=name,
                run_id=run_id,
                credentials={
                    ENGINE_CONTROL: SecretRef(ref=f"secret://runs/{run_id}/engine-control")
                },
            )
            self._issued[name] = identity
            return identity

    def revoke(self, name: str, *, reason: str) -> None:
        with self._lock:
            self._revoked.setdefault(name, reason)

    def is_revoked(self, name: str) -> bool:
        with self._lock:
            return name in self._revoked

    @property
    def revoked(self) -> dict[str, str]:
        with self._lock:
            return dict(self._revoked)


class IsolationReceipt(DomainModel):
    reservation_id: ReservationId
    nodes: tuple[Name, ...]
    reason: Text


@runtime_checkable
class SourceIsolator(Protocol):
    def isolate(
        self,
        *,
        reservation_id: str,
        tenant: str,
        nodes: Sequence[str],
        correlation_id: str,
        reason: str,
    ) -> IsolationReceipt:
        """Cut the given source nodes off from the lab-data plane. Idempotent."""
        ...


class RecordingSourceIsolator:
    """Records isolations (the simulated backend)."""

    def __init__(self) -> None:
        self.receipts: list[IsolationReceipt] = []
        self._lock = threading.Lock()

    def isolate(
        self,
        *,
        reservation_id: str,
        tenant: str,
        nodes: Sequence[str],
        correlation_id: str,
        reason: str,
    ) -> IsolationReceipt:
        receipt = IsolationReceipt(
            reservation_id=reservation_id, nodes=tuple(sorted(set(nodes))), reason=reason
        )
        with self._lock:
            self.receipts.append(receipt)
        return receipt
