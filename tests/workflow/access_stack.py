"""A real T08 access stack (user grants, site-to-site tunnels, the reservation revoker) wired
to a workflow :class:`~world.World`'s clock, IDs and audit trail.

Used by the lifecycle-ordering tests: the revoker is the real
:class:`~cyberrange.access.ReservationAccessRevoker`, wrapped only to record *when* it is
called relative to the mock provider's operations."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from cyberrange.access import (
    AccessService,
    GatewaySettings,
    InMemoryAccessStore,
    InMemoryTunnelBackend,
    ReservationAccessRevoker,
    ReservationAccessScope,
    SiteToSiteService,
)
from cyberrange.access.testing import FakeKeyProvider, sample_scope
from cyberrange.adapters.mock import ProviderCall
from cyberrange.domain import FixedClock, RecordingAuditSink, SequentialIdFactory
from cyberrange.workflow.lifecycle import AccessRevoker

from .world import BASE, World, window

GATEWAY = GatewaySettings(
    endpoint="vpn.lab.example:51820",
    server_public_key="FAKE-SERVER-PUBLIC-KEY",
    ca_ref="secret://fake/ca",
    tls_crypt_ref="secret://fake/tls-crypt",
)

REMOVAL_SUFFIXES = (".delete", ".release", ".detach", ".power_off", ".stop", ".unbind")
"""Provider operations that take something away from the range."""


def is_removal(operation: str) -> bool:
    return operation.endswith(REMOVAL_SUFFIXES)


@dataclass
class RecordingRevoker:
    """Delegates to the real revoker and notes what the provider had seen so far."""

    inner: AccessRevoker
    provider_calls: Callable[[], tuple[ProviderCall, ...]] = lambda: ()
    seen: list[int] = field(default_factory=list)
    """``len(provider.calls)`` at each ``revoke`` invocation."""

    def revoke(self, *, reservation_id: str, correlation_id: str, actor: str) -> Sequence[str]:
        self.seen.append(len(self.provider_calls()))
        return self.inner.revoke(
            reservation_id=reservation_id, correlation_id=correlation_id, actor=actor
        )


@dataclass
class AccessStack:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    keys: FakeKeyProvider
    backend: InMemoryTunnelBackend
    access: AccessService
    s2s: SiteToSiteService
    revoker: RecordingRevoker

    def lifecycle_kwargs(self) -> dict[str, Any]:
        return {
            "clock": self.clock,
            "ids": self.ids,
            "audit": self.audit,
            "access_revoker": self.revoker,
            "access_sweepers": (self.access, self.s2s),
        }

    def bind(self, world: World, site: str = "lab-1") -> None:
        self.revoker.provider_calls = lambda: world.provider(site).calls

    def scope(self, plan: Any) -> ReservationAccessScope:
        """The access scope of the plan's reservation (window = the reservation window)."""
        w = window()
        return sample_scope(plan.reservation_id).model_copy(
            update={"window": w, "correlation_id": plan.correlation_id}
        )

    def seed(self, plan: Any, *, ttl_seconds: int | None = None) -> tuple[str, str]:
        """Issue one user grant and bring one site-to-site tunnel to ACTIVE; returns their
        IDs. Moves the clock 15 minutes into the reservation window."""
        from .matrices import matrix_for_window

        self.clock.set(BASE + timedelta(minutes=15))
        scope = self.scope(plan)
        grant = self.access.issue_grant(
            scope, scope.requested_grants[0], actor="operator", ttl_seconds=ttl_seconds
        )
        tunnel = self.s2s.create_tunnel(scope, matrix_for_window(), actor="poc-owner")
        assert self.s2s.validate_tunnel(tunnel.id, actor="poc-owner").activated
        return grant.id, tunnel.id


def build_stack(
    clock: FixedClock, ids: SequentialIdFactory, audit: RecordingAuditSink
) -> AccessStack:
    log: list[str] = []
    keys = FakeKeyProvider(log)
    backend = InMemoryTunnelBackend(log)
    store = InMemoryAccessStore()
    access = AccessService(
        store=store, keys=keys, gateway=GATEWAY, clock=clock, ids=ids, audit=audit
    )
    s2s = SiteToSiteService(
        store=store, keys=keys, backend=backend, clock=clock, ids=ids, audit=audit
    )
    revoker = RecordingRevoker(ReservationAccessRevoker(access, s2s))
    return AccessStack(clock, ids, audit, keys, backend, access, s2s, revoker)


def new_stack() -> AccessStack:
    return build_stack(FixedClock(), SequentialIdFactory(), RecordingAuditSink())
