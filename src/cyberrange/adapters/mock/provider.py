"""In-memory mock provider: the provider-truth inventory plus fault injection.

One :class:`MockProvider` models one site's infrastructure. The mock adapters
(compute, network, physical lab, telemetry) share it, so a port binding can name a VM
and a reconciliation test sees one inventory. Everything is deterministic: resource IDs
come from the injected ``IdFactory``, iteration is sorted by ID.

Fault injection (:class:`FaultMode`), each producing a structured error receipt while
the inventory keeps showing what really exists:

* ``fail`` - the Nth matching call fails before touching anything (``provider_error``,
  retryable);
* ``timeout`` - the Nth matching call does its work, then the answer is lost
  (``provider_timeout``, receipt ``timed_out`` listing what was created);
* ``partial_create`` - the Nth matching *creating* call creates its primary resource,
  then fails attaching it (``partial_create``; the resource stays in state ``partial``
  and a retry with the same idempotency key completes it, it is never duplicated);
* ``fail_on_cleanup`` - the Nth matching *destroying* call (cleanup or delete) removes
  the first resource and then fails (``cleanup_failed``) with the rest still present;
  with a single resource it fails before removing it.
"""

from __future__ import annotations

import fnmatch
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from cyberrange.adapters.contract import check_site
from cyberrange.adapters.model import Effect, HealthStatus, ProviderResource
from cyberrange.domain import (
    DomainValidationError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    NotFoundError,
)


class FaultMode(StrEnum):
    FAIL = "fail"
    TIMEOUT = "timeout"
    PARTIAL_CREATE = "partial_create"
    FAIL_ON_CLEANUP = "fail_on_cleanup"


@dataclass
class FaultRule:
    """Fire ``mode`` on the ``nth`` matching call (1-based), ``times`` times in a row.

    ``operation`` is an exact operation name or a glob (``compute.*``); ``None`` matches
    every operation. ``reservation_id`` narrows the rule to one reservation. A rule only
    counts calls it can apply to: creating calls for ``partial_create``, destroying calls
    for ``fail_on_cleanup``.
    """

    mode: FaultMode
    operation: str | None = None
    nth: int = 1
    times: int = 1
    reservation_id: str | None = None
    seen: int = 0
    fired: int = 0

    def __post_init__(self) -> None:
        if self.nth < 1 or self.times < 1:
            raise DomainValidationError("nth and times must be >= 1", code="invalid_fault_rule")

    def applies(self, operation: str, effect: Effect, reservation_id: str) -> bool:
        if self.operation is not None and not fnmatch.fnmatchcase(operation, self.operation):
            return False
        if self.reservation_id is not None and reservation_id != self.reservation_id:
            return False
        if self.mode is FaultMode.PARTIAL_CREATE:
            return effect is Effect.CREATE
        if self.mode is FaultMode.FAIL_ON_CLEANUP:
            return effect is Effect.DESTROY
        return True

    @property
    def exhausted(self) -> bool:
        return self.fired >= self.times


class FaultInjector:
    def __init__(self) -> None:
        self._rules: list[FaultRule] = []
        self._lock = threading.Lock()

    def inject(
        self,
        mode: FaultMode | str,
        *,
        operation: str | None = None,
        nth: int = 1,
        times: int = 1,
        reservation_id: str | None = None,
    ) -> FaultRule:
        rule = FaultRule(
            mode=FaultMode(mode),
            operation=operation,
            nth=nth,
            times=times,
            reservation_id=reservation_id,
        )
        with self._lock:
            self._rules.append(rule)
        return rule

    def clear(self) -> None:
        with self._lock:
            self._rules.clear()

    @property
    def rules(self) -> tuple[FaultRule, ...]:
        with self._lock:
            return tuple(self._rules)

    def next_fault(self, operation: str, effect: Effect, reservation_id: str) -> FaultMode | None:
        """Count this call against every applicable rule; return the first that fires."""
        chosen: FaultMode | None = None
        with self._lock:
            for rule in self._rules:
                if rule.exhausted or not rule.applies(operation, effect, reservation_id):
                    continue
                rule.seen += 1
                if chosen is None and rule.seen >= rule.nth:
                    rule.fired += 1
                    chosen = rule.mode
        return chosen


@dataclass(frozen=True)
class ProviderCall:
    """One call that reached the mock provider (after validation, not a replay)."""

    adapter: str
    operation: str
    reservation_id: str
    idempotency_key: str
    fault: FaultMode | None


class MockProvider:
    """One site's in-memory infrastructure."""

    name = "mock"

    def __init__(self, *, site: str, ids: IdFactory) -> None:
        self.site = check_site(site)
        self._ids = ids
        self._resources: dict[str, ProviderResource] = {}
        self._calls: list[ProviderCall] = []
        self._cabling: dict[tuple[str, str], str] = {}
        self._health: dict[str, HealthStatus] = {}
        self.faults = FaultInjector()
        self._lock = threading.RLock()

    # -- inventory ------------------------------------------------------------------

    def inventory(
        self,
        reservation_id: str | None = None,
        *,
        kinds: Iterable[str] | None = None,
        owned_only: bool = False,
    ) -> tuple[ProviderResource, ...]:
        """Provider truth, sorted by ID; optionally one reservation's and some kinds."""
        wanted = None if kinds is None else set(kinds)
        with self._lock:
            return tuple(
                r
                for _, r in sorted(self._resources.items())
                if (reservation_id is None or r.reservation_id == reservation_id)
                and (wanted is None or r.kind in wanted)
                and (not owned_only or r.reservation_id is not None)
            )

    def get(self, resource_id: str) -> ProviderResource:
        with self._lock:
            found = self._resources.get(resource_id)
        if found is None:
            raise NotFoundError("no such mock resource", code="resource_not_found")
        return found

    def find(self, resource_id: str) -> ProviderResource | None:
        with self._lock:
            return self._resources.get(resource_id)

    def snapshot(self) -> dict[str, ProviderResource]:
        """A copy of the whole inventory (for before/after comparisons)."""
        with self._lock:
            return dict(sorted(self._resources.items()))

    def add(self, **fields: object) -> ProviderResource:
        """Create a resource with a fresh ``rsc_`` ID at this site."""
        data = {"id": self._ids.new_id(IdPrefix.RESOURCE), "provider": self.name, "site": self.site}
        data.update(fields)
        resource = ProviderResource.parse(data)
        with self._lock:
            self._resources[resource.id] = resource
        return resource

    def plant(self, resource: ProviderResource) -> ProviderResource:
        """Insert an arbitrary resource (site infrastructure, orphans) for tests."""
        with self._lock:
            if resource.id in self._resources:
                raise InvariantViolationError("resource id already used", code="duplicate_resource")
            self._resources[resource.id] = resource
        return resource

    def replace(self, resource: ProviderResource) -> ProviderResource:
        with self._lock:
            if resource.id not in self._resources:
                raise NotFoundError("no such mock resource", code="resource_not_found")
            self._resources[resource.id] = resource
        return resource

    def remove(self, resource_id: str) -> ProviderResource:
        with self._lock:
            found = self._resources.pop(resource_id, None)
        if found is None:
            raise NotFoundError("no such mock resource", code="resource_not_found")
        return found

    def by_key(
        self, reservation_id: str, key: str, kinds: Iterable[str]
    ) -> ProviderResource | None:
        """The resource created by the call with idempotency key ``key``, if any."""
        found = [r for r in self.inventory(reservation_id, kinds=kinds) if r.idempotency_key == key]
        return found[0] if found else None

    def by_name(
        self, reservation_id: str, name: str, kinds: Iterable[str]
    ) -> ProviderResource | None:
        found = [r for r in self.inventory(reservation_id, kinds=kinds) if r.name == name]
        return found[0] if found else None

    def children(self, parent_id: str) -> tuple[ProviderResource, ...]:
        return tuple(r for r in self.inventory() if r.parent_id == parent_id)

    def referencing(self, resource_id: str) -> tuple[ProviderResource, ...]:
        """Resources whose attributes name ``resource_id`` (bindings, mirrors, maps)."""
        return tuple(
            r for r in self.inventory() if resource_id in r.attributes.get("references", ())
        )

    # -- physical lab seed data -------------------------------------------------------

    def add_device(
        self, name: str, *, interfaces: Iterable[str], cabling: dict[str, str] | None = None
    ) -> ProviderResource:
        """Seed a physical device (site infrastructure, owned by no reservation)."""
        device = self.add(
            kind="device",
            name=name,
            attributes={"interfaces": sorted(interfaces)},
        )
        with self._lock:
            for interface, peer in (cabling or {}).items():
                self._cabling[(name, interface)] = peer
        return device

    def cabling(self, device: str, interface: str) -> str | None:
        with self._lock:
            return self._cabling.get((device, interface))

    # -- health and call log ----------------------------------------------------------

    def set_health(self, check: str, status: HealthStatus) -> None:
        with self._lock:
            self._health[check] = status

    def health_of(self, check: str) -> HealthStatus:
        with self._lock:
            return self._health.get(check, HealthStatus.HEALTHY)

    def record_call(self, call: ProviderCall) -> None:
        with self._lock:
            self._calls.append(call)

    @property
    def calls(self) -> tuple[ProviderCall, ...]:
        with self._lock:
            return tuple(self._calls)
