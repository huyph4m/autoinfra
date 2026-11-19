"""Reconciliation of provider truth against recorded resources (task T13; plan §12
"no unresolved resource after successful teardown; daily reconciliation alert on any
orphan", §4.3 step 6 "reconcile provider state").

A :class:`Reconciler` compares what the provider actually holds (the adapters'
``provider_inventory``) against what the control plane recorded it created (the resource
IDs in a workflow's cleanup receipts - the "manifest"). It reports:

* **orphans** - resources present at the provider that no manifest accounts for: tagged
  with a reservation the control plane no longer tracks, or owned by a known reservation
  but absent from its receipts (a lost-receipt leftover);
* **missing** - resources a manifest recorded that are no longer present;
* **matched** - resources present and recorded.

Reconciliation is **report-only**. It never deletes, so a planted orphan is reported and
left in place (acceptance 6). Removing leftovers is teardown's job, and teardown acts only
on resources *owned by* its reservation: the compiled reverse plan removes the recorded
ones, and the final per-family ``lifecycle.cleanup`` sweep additionally removes any
reservation-owned leftover the receipts did not record (a lost-receipt resource), which is
what plan §12 wants ("no unresolved resource after successful teardown"). The adapter
refuses anything outside the reservation, so neither teardown nor reconciliation can touch
another reservation's resource (safety invariant 3).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from cyberrange.adapters import Adapter, ProviderResource
from cyberrange.domain import AdapterFamily, DomainModel, Name, Text


class ReconcileFinding(DomainModel):
    """One reconciled resource and how provider truth and the manifest compare."""

    resource_id: Text
    kind: Name
    name: Text
    reservation_id: Text | None = None
    status: Name  # "orphan" | "missing" | "matched"


class ReconciliationReport(DomainModel):
    """The result of a reconciliation pass over one site."""

    site: Name
    orphans: tuple[ReconcileFinding, ...] = ()
    missing: tuple[ReconcileFinding, ...] = ()
    matched: tuple[ReconcileFinding, ...] = ()

    @property
    def clean(self) -> bool:
        """True when nothing is orphaned or missing (a successful teardown is clean)."""
        return not self.orphans and not self.missing


class Reconciler:
    """Compares provider inventory with recorded resources. Read-only by construction."""

    def __init__(self, *, site: str, adapters: Mapping[AdapterFamily, Adapter]) -> None:
        self._site = site
        self._adapters = dict(adapters)

    def _inventory(self) -> tuple[ProviderResource, ...]:
        seen: dict[str, ProviderResource] = {}
        for family in sorted(self._adapters):
            for resource in self._adapters[family].provider_inventory():
                seen[resource.id] = resource
        return tuple(seen[rid] for rid in sorted(seen))

    def reconcile_reservation(
        self, reservation_id: str, recorded_resource_ids: Iterable[str]
    ) -> ReconciliationReport:
        """Reconcile one reservation: its present resources against its recorded receipts."""
        recorded = set(recorded_resource_ids)
        present = {r.id: r for r in self._inventory() if r.reservation_id == reservation_id}
        orphans = tuple(
            _finding(present[rid], "orphan") for rid in sorted(present) if rid not in recorded
        )
        missing = tuple(
            ReconcileFinding(
                resource_id=rid,
                kind="unknown",
                name=rid,
                reservation_id=reservation_id,
                status="missing",
            )
            for rid in sorted(recorded)
            if rid not in present
        )
        matched = tuple(
            _finding(present[rid], "matched") for rid in sorted(present) if rid in recorded
        )
        return ReconciliationReport(
            site=self._site, orphans=orphans, missing=missing, matched=matched
        )

    def reconcile_site(
        self,
        *,
        active_reservation_ids: Iterable[str],
        recorded_by_reservation: Mapping[str, Iterable[str]] | None = None,
    ) -> ReconciliationReport:
        """Reconcile the whole site: every owned resource whose reservation is unknown, or
        is known but unrecorded, is an orphan. Untagged site infrastructure is ignored."""
        active = set(active_reservation_ids)
        recorded = {k: set(v) for k, v in (recorded_by_reservation or {}).items()}
        orphans: list[ReconcileFinding] = []
        matched: list[ReconcileFinding] = []
        for resource in self._inventory():
            owner = resource.reservation_id
            if owner is None:
                continue  # site infrastructure, owned by no range
            if owner not in active or resource.id not in recorded.get(owner, set()):
                orphans.append(_finding(resource, "orphan"))
            else:
                matched.append(_finding(resource, "matched"))
        return ReconciliationReport(site=self._site, orphans=tuple(orphans), matched=tuple(matched))


def _finding(resource: ProviderResource, status: str) -> ReconcileFinding:
    return ReconcileFinding(
        resource_id=resource.id,
        kind=resource.kind,
        name=resource.name,
        reservation_id=resource.reservation_id,
        status=status,
    )


__all__ = ["ReconcileFinding", "Reconciler", "ReconciliationReport"]
