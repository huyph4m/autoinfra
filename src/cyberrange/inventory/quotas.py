"""Quota limits and the approval gate, as plain inputs (T03 policy plugs in later).

* :class:`QuotaLimits` - the per-tenant (optionally per-project) limit on concurrent
  usage. A tenant without a limit is denied (fail closed), never unlimited.
* :class:`DynamicQuotaLimits` - reads concurrent-usage limits live through an injected
  provider (task T71), falling back to the policy bundle when no settings override is set.
* :class:`ApprovalGate` - decides whether a reservation needs an explicit approval. The
  default :class:`RequireApproval` requires it for every request.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol, runtime_checkable

from cyberrange.domain import FrozenDict, QuotaRequest
from cyberrange.inventory.records import ReservationRequest


@runtime_checkable
class QuotaLimits(Protocol):
    """Source of concurrent-usage limits."""

    def tenant_limit(self, tenant: str) -> QuotaRequest | None:
        """The tenant's limit, or ``None`` when none is defined (requests are then denied)."""
        ...

    def project_limit(self, tenant: str, project: str) -> QuotaRequest | None:
        """An additional, project-level limit, or ``None`` (only the tenant limit applies)."""
        ...


class StaticQuotaLimits:
    """Fixed limits by tenant, with optional additional ``(tenant, project)`` limits."""

    def __init__(
        self,
        tenants: Mapping[str, QuotaRequest],
        projects: Mapping[tuple[str, str], QuotaRequest] | None = None,
    ) -> None:
        self._tenants = FrozenDict(dict(tenants))
        self._projects = FrozenDict(dict(projects or {}))

    def tenant_limit(self, tenant: str) -> QuotaRequest | None:
        return self._tenants.get(tenant)

    def project_limit(self, tenant: str, project: str) -> QuotaRequest | None:
        return self._projects.get((tenant, project))


class DynamicQuotaLimits:
    """Live concurrent-usage limits backed by an injected provider (task T71).

    When ``provider()`` returns a non-empty tenant mapping (configured ``tenant_quotas``),
    that mapping governs and any tenant absent from it returns ``None`` (fail closed,
    invariant 1). When ``provider()`` returns an empty mapping, ``fallback`` (the policy
    bundle's limits) applies, and any tenant without an entry there is likewise denied.
    """

    def __init__(
        self,
        provider: Callable[[], Mapping[str, QuotaRequest]],
        *,
        fallback: QuotaLimits | None = None,
    ) -> None:
        self._provider = provider
        self._fallback = fallback

    def tenant_limit(self, tenant: str) -> QuotaRequest | None:
        configured = self._provider()
        if configured:
            return configured.get(tenant)
        if self._fallback is not None:
            return self._fallback.tenant_limit(tenant)
        return None

    def project_limit(self, tenant: str, project: str) -> QuotaRequest | None:
        configured = self._provider()
        if configured:
            return None
        if self._fallback is not None:
            return self._fallback.project_limit(tenant, project)
        return None


@runtime_checkable
class ApprovalGate(Protocol):
    """Whether a reservation request must wait for an explicit approval."""

    def requires_approval(self, request: ReservationRequest) -> bool: ...


class RequireApproval:
    """Every reservation starts ``pending`` and needs :meth:`ReservationService.approve`."""

    def requires_approval(self, request: ReservationRequest) -> bool:
        return True


class NoApprovalRequired:
    """Reservations are approved on creation (development and tests only)."""

    def requires_approval(self, request: ReservationRequest) -> bool:
        return False
