"""Assemble the four stimulus adapters on one simulated backend (cf. mock
``build_mock_adapters``).

The stimulus adapters share one :class:`MockProvider` so a reservation's engines, runs and
range-owned target nodes live in one provider-truth inventory for reconciliation. Targets
(topology nodes a run may act on) are planted with :func:`plant_range_node`; the run
controller (T14) plants them from the reserved topology.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cyberrange.adapters.backend import RangeNodeStore, SimulatedBackend
from cyberrange.adapters.contract import Adapter
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.adapters.model import ProviderResource
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import AuditSink, Clock, IdFactory
from cyberrange.stimulus.atomic import AtomicRedTeamAdapter, atomic_driver, atomic_manifest
from cyberrange.stimulus.base import StimulusAdapter
from cyberrange.stimulus.caldera import CalderaAdapter, caldera_driver, caldera_manifest
from cyberrange.stimulus.driver import StimulusDriver
from cyberrange.stimulus.ostinato import OstinatoAdapter, ostinato_driver, ostinato_manifest
from cyberrange.stimulus.safety import RANGE_NODE_KIND
from cyberrange.stimulus.trex import TRexAdapter, trex_driver, trex_manifest

_Approve = Callable[[CapabilityManifest], CapabilityManifest]
_MakeReceipts = Callable[[], ReceiptStore]


@dataclass(frozen=True)
class StimulusSite:
    provider: SimulatedBackend
    trex: TRexAdapter
    ostinato: OstinatoAdapter
    atomic: AtomicRedTeamAdapter
    caldera: CalderaAdapter

    @property
    def adapters(self) -> tuple[Adapter, ...]:
        return (self.trex, self.ostinato, self.atomic, self.caldera)


def plant_range_node(
    provider: RangeNodeStore,
    reservation_id: str,
    name: str,
    *,
    tenant: str,
    os: str | None = None,
    plane: str = "lab_data",
    range_owned: bool = True,
    external: bool = False,
    running: bool = True,
) -> ProviderResource:
    """Plant a topology node a stimulus run may target (range-owned endpoint/DUT).

    These rows are provider truth created by the compute/network adapters in a real run;
    the stimulus adapters never create or clean them up -- they only read them to prove
    target ownership (plan §10.3 safeguards). ``tenant`` is required: a node whose tenant
    differs from the calling context's is not a valid target."""
    attributes: dict[str, Any] = {"range_owned": range_owned, "plane": plane}
    if os is not None:
        attributes["os"] = os
    if external:
        attributes["external"] = True
    return provider.add(
        kind=RANGE_NODE_KIND,
        name=name,
        reservation_id=reservation_id,
        tenant=tenant,
        running=running,
        attributes=attributes,
    )


def build_stimulus_adapters(
    provider: SimulatedBackend,
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    approve: _Approve | None = None,
    receipts: _MakeReceipts | None = None,
) -> StimulusSite:
    """All four stimulus adapters on one provider. ``approve`` turns each sealed manifest
    into an approved one (registration requires it)."""

    def make[A: StimulusAdapter](
        cls: type[A], driver: StimulusDriver, manifest: CapabilityManifest
    ) -> A:
        sealed = approve(manifest) if approve is not None else manifest
        return cls(
            provider=provider,
            driver=driver,
            manifest=sealed,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts() if receipts is not None else None,
        )

    return StimulusSite(
        provider=provider,
        trex=make(TRexAdapter, trex_driver(), trex_manifest()),
        ostinato=make(OstinatoAdapter, ostinato_driver(), ostinato_manifest()),
        atomic=make(AtomicRedTeamAdapter, atomic_driver(), atomic_manifest()),
        caldera=make(CalderaAdapter, caldera_driver(), caldera_manifest()),
    )
