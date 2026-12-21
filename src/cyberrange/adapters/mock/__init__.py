"""Mock provider: deterministic in-memory compute, network, physical-lab and telemetry
adapters sharing one :class:`MockProvider` inventory, with fault injection.

    provider = MockProvider(site="lab-1", ids=ids)
    site = build_mock_adapters(provider, clock=clock, ids=ids, audit=audit,
                               approve=lambda m: m.approved_by(record_for(m)))
    site.compute.clone_vm(ctx, key, "web", template="ubuntu-22.04")
    provider.faults.inject(FaultMode.PARTIAL_CREATE, operation="compute.vm.*")
    provider.inventory(ctx.reservation_id)   # provider truth for reconciliation
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from cyberrange.adapters.contract import Adapter
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.adapters.mock.base import MockAdapter
from cyberrange.adapters.mock.compute import MockComputeAdapter
from cyberrange.adapters.mock.manifests import MOCK_FAMILIES, MOCK_VERSION, mock_manifest
from cyberrange.adapters.mock.network import MockNetworkAdapter
from cyberrange.adapters.mock.physical import MockPhysicalLabAdapter
from cyberrange.adapters.mock.provider import (
    FaultInjector,
    FaultMode,
    FaultRule,
    MockProvider,
    ProviderCall,
)
from cyberrange.adapters.mock.telemetry import MockTelemetryAdapter
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import AdapterFamily, AuditSink, Clock, IdFactory


@dataclass(frozen=True)
class MockSite:
    provider: MockProvider
    compute: MockComputeAdapter
    network: MockNetworkAdapter
    physical: MockPhysicalLabAdapter
    telemetry: MockTelemetryAdapter

    @property
    def adapters(self) -> tuple[Adapter, ...]:
        return (self.compute, self.network, self.physical, self.telemetry)


def build_mock_adapters(
    provider: MockProvider,
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    approve: Callable[[CapabilityManifest], CapabilityManifest] | None = None,
    receipts: Callable[[], ReceiptStore] | None = None,
    os_customizer: object | None = None,
) -> MockSite:
    """All four mock adapters on one provider. ``approve`` turns each sealed manifest
    into an approved one (registration requires it); ``receipts`` makes each adapter's
    receipt store (default: in-memory)."""

    def make[T: MockAdapter](cls: type[T], family: AdapterFamily, **extra: object) -> T:
        manifest = mock_manifest(family)
        if approve is not None:
            manifest = approve(manifest)
        return cls(
            provider=provider,
            manifest=manifest,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts() if receipts is not None else None,
            **extra,
        )

    return MockSite(
        provider=provider,
        compute=make(MockComputeAdapter, AdapterFamily.COMPUTE, os_customizer=os_customizer),
        network=make(MockNetworkAdapter, AdapterFamily.NETWORK),
        physical=make(MockPhysicalLabAdapter, AdapterFamily.PHYSICAL_LAB),
        telemetry=make(MockTelemetryAdapter, AdapterFamily.TELEMETRY),
    )


__all__ = [
    "MOCK_FAMILIES",
    "MOCK_VERSION",
    "FaultInjector",
    "FaultMode",
    "FaultRule",
    "MockAdapter",
    "MockComputeAdapter",
    "MockNetworkAdapter",
    "MockPhysicalLabAdapter",
    "MockProvider",
    "MockSite",
    "MockTelemetryAdapter",
    "ProviderCall",
    "build_mock_adapters",
    "mock_manifest",
]
