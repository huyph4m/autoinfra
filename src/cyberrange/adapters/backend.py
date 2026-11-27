"""Provider-inventory protocols, so callers stop depending on ``MockProvider`` concretely.

Three narrow views of "what exists at a site", each a structural :class:`~typing.Protocol`:

* :class:`ProviderInventory` - read-only provider truth (the run controller's workload check,
  the range probe, the snapshot-exists check).
* :class:`RangeNodeStore` - adds ``add`` / ``replace`` / ``remove`` for the *simulated* rows
  a run plants (range-owned target nodes) and the stimulus engines.
* :class:`SimulatedBackend` - adds the fault, health and call-log hooks the simulated
  adapters (mock and stimulus) use. :class:`~cyberrange.adapters.mock.MockProvider`
  implements all three.

Two further implementations live here:

* :class:`OverlayBackend` - a site whose compute/network objects live in a real (or fake)
  infrastructure API, with the platform's *simulated* rows (stimulus engines, planted range
  nodes) held in an in-memory overlay. Reads merge both; writes touch the overlay **only**,
  and replacing or removing a row the overlay does not hold is refused (invariant 3: the
  stimulus layer never mutates infrastructure it did not create). The ESXi site composition
  builds one per site over ``VSphereClient.inventory``.
* :class:`SiteRoutedBackend` - several sites behind one :class:`RangeNodeStore`. Reads merge
  every site; a write goes to the site named by the row (``site``) or, for a new row, by the
  site of its reservation. A row that names no known site is refused (fail closed).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from cyberrange.adapters.model import HealthStatus, ProviderResource
from cyberrange.domain import DomainValidationError, NotFoundError

if TYPE_CHECKING:  # the mock package imports this module; avoid the cycle at runtime
    from cyberrange.adapters.mock.provider import FaultInjector, MockProvider, ProviderCall


@runtime_checkable
class ProviderInventory(Protocol):
    """Read-only provider truth."""

    def inventory(
        self,
        reservation_id: str | None = None,
        *,
        kinds: Iterable[str] | None = None,
        owned_only: bool = False,
    ) -> tuple[ProviderResource, ...]:
        """Rows sorted by ID; optionally one reservation's, some kinds, owned ones only."""
        ...

    def find(self, resource_id: str) -> ProviderResource | None: ...

    def by_name(
        self, reservation_id: str, name: str, kinds: Iterable[str]
    ) -> ProviderResource | None: ...


@runtime_checkable
class RangeNodeStore(ProviderInventory, Protocol):
    """Provider truth plus the simulated rows a run may plant and remove."""

    def add(self, **fields: object) -> ProviderResource: ...

    def replace(self, resource: ProviderResource) -> ProviderResource: ...

    def remove(self, resource_id: str) -> ProviderResource: ...


@runtime_checkable
class SimulatedBackend(RangeNodeStore, Protocol):
    """What the simulated (mock and stimulus) adapters need of their backend."""

    site: str
    faults: FaultInjector

    def by_key(
        self, reservation_id: str, key: str, kinds: Iterable[str]
    ) -> ProviderResource | None: ...

    def children(self, parent_id: str) -> tuple[ProviderResource, ...]: ...

    def referencing(self, resource_id: str) -> tuple[ProviderResource, ...]: ...

    def health_of(self, check: str) -> HealthStatus: ...

    def record_call(self, call: ProviderCall) -> None: ...


def _merge(*groups: Iterable[ProviderResource]) -> tuple[ProviderResource, ...]:
    merged: dict[str, ProviderResource] = {}
    for group in groups:
        for row in group:
            merged.setdefault(row.id, row)
    return tuple(r for _, r in sorted(merged.items()))


def _select(
    rows: Iterable[ProviderResource],
    reservation_id: str | None,
    kinds: Iterable[str] | None,
    owned_only: bool,
) -> tuple[ProviderResource, ...]:
    wanted = None if kinds is None else set(kinds)
    return tuple(
        r
        for r in rows
        if (reservation_id is None or r.reservation_id == reservation_id)
        and (wanted is None or r.kind in wanted)
        and (not owned_only or r.reservation_id is not None)
    )


class OverlayBackend:
    """Real-or-fake infrastructure rows (read-only) plus an in-memory simulated overlay."""

    def __init__(
        self,
        *,
        base: Callable[[str | None], Iterable[ProviderResource]],
        overlay: MockProvider,
    ) -> None:
        self._base = base
        self._overlay = overlay
        self.site = overlay.site
        self.faults = overlay.faults

    # -- reads: infrastructure first, overlay rows added ------------------------------

    def inventory(
        self,
        reservation_id: str | None = None,
        *,
        kinds: Iterable[str] | None = None,
        owned_only: bool = False,
    ) -> tuple[ProviderResource, ...]:
        rows = _merge(
            self._base(reservation_id),
            self._overlay.inventory(reservation_id),
        )
        return _select(rows, reservation_id, kinds, owned_only)

    def find(self, resource_id: str) -> ProviderResource | None:
        found = self._overlay.find(resource_id)
        if found is not None:
            return found
        return next((r for r in self._base(None) if r.id == resource_id), None)

    def by_name(
        self, reservation_id: str, name: str, kinds: Iterable[str]
    ) -> ProviderResource | None:
        found = [r for r in self.inventory(reservation_id, kinds=kinds) if r.name == name]
        return found[0] if found else None

    def by_key(
        self, reservation_id: str, key: str, kinds: Iterable[str]
    ) -> ProviderResource | None:
        found = [r for r in self.inventory(reservation_id, kinds=kinds) if r.idempotency_key == key]
        return found[0] if found else None

    def children(self, parent_id: str) -> tuple[ProviderResource, ...]:
        return tuple(r for r in self.inventory() if r.parent_id == parent_id)

    def referencing(self, resource_id: str) -> tuple[ProviderResource, ...]:
        return tuple(
            r for r in self.inventory() if resource_id in r.attributes.get("references", ())
        )

    # -- writes: the overlay only -----------------------------------------------------

    def add(self, **fields: object) -> ProviderResource:
        data: dict[str, Any] = dict(fields)
        data.setdefault("provider", "simulated")
        return self._overlay.add(**data)

    def replace(self, resource: ProviderResource) -> ProviderResource:
        self._require_overlay(resource.id, "replace")
        return self._overlay.replace(resource)

    def remove(self, resource_id: str) -> ProviderResource:
        self._require_overlay(resource_id, "remove")
        return self._overlay.remove(resource_id)

    def _require_overlay(self, resource_id: str, action: str) -> None:
        if self._overlay.find(resource_id) is None:
            raise DomainValidationError(
                f"refusing to {action} an infrastructure object through the simulated "
                "overlay: only platform-simulated rows can be changed here",
                code="infrastructure_object_read_only",
                details={"resource_id": resource_id},
            )

    # -- hooks the simulated adapters use ---------------------------------------------

    def health_of(self, check: str) -> HealthStatus:
        return self._overlay.health_of(check)

    def record_call(self, call: ProviderCall) -> None:
        self._overlay.record_call(call)


class SiteRoutedBackend:
    """Several sites' :class:`RangeNodeStore` behind one view (reads merge, writes route)."""

    def __init__(
        self,
        backends: Mapping[str, RangeNodeStore],
        *,
        site_of_reservation: Callable[[str], str],
    ) -> None:
        if not backends:
            raise DomainValidationError("no site backends", code="invalid_site_routing")
        self._backends = dict(sorted(backends.items()))
        self._site_of = site_of_reservation

    @property
    def sites(self) -> tuple[str, ...]:
        return tuple(self._backends)

    def for_site(self, site: str) -> RangeNodeStore:
        try:
            return self._backends[site]
        except KeyError:
            raise NotFoundError(
                "no backend for this site", code="unknown_site", details={"site": site}
            ) from None

    def inventory(
        self,
        reservation_id: str | None = None,
        *,
        kinds: Iterable[str] | None = None,
        owned_only: bool = False,
    ) -> tuple[ProviderResource, ...]:
        return _merge(
            *(
                b.inventory(reservation_id, kinds=kinds, owned_only=owned_only)
                for b in self._backends.values()
            )
        )

    def find(self, resource_id: str) -> ProviderResource | None:
        for backend in self._backends.values():
            found = backend.find(resource_id)
            if found is not None:
                return found
        return None

    def by_name(
        self, reservation_id: str, name: str, kinds: Iterable[str]
    ) -> ProviderResource | None:
        wanted = tuple(kinds)
        for backend in self._backends.values():
            found = backend.by_name(reservation_id, name, wanted)
            if found is not None:
                return found
        return None

    def add(self, **fields: object) -> ProviderResource:
        site = fields.get("site")
        reservation_id = fields.get("reservation_id")
        if site is None:
            if not isinstance(reservation_id, str):
                raise DomainValidationError(
                    "a new row needs a site or a reservation to route it",
                    code="unroutable_resource",
                )
            site = self._site_of(reservation_id)
        elif isinstance(reservation_id, str) and self._site_of(reservation_id) != site:
            # a caller-supplied site never overrides the reservation's own site
            raise DomainValidationError(
                "the row's site is not its reservation's site",
                code="unroutable_resource",
            )
        return self.for_site(str(site)).add(**fields)

    def replace(self, resource: ProviderResource) -> ProviderResource:
        return self.for_site(resource.site).replace(resource)

    def remove(self, resource_id: str) -> ProviderResource:
        for backend in self._backends.values():
            row = backend.find(resource_id)
            if row is not None:
                return backend.remove(resource_id)
        raise NotFoundError("no such resource", code="resource_not_found")


__all__ = [
    "OverlayBackend",
    "ProviderInventory",
    "RangeNodeStore",
    "SimulatedBackend",
    "SiteRoutedBackend",
]
