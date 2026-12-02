"""Assemble the ESXi compute and network adapters over one :class:`VSphereClient`.

A site runs one compute, one network and one telemetry adapter sharing a single client
(one vCenter).
:func:`build_esxi_adapters` constructs them from an already-built client; it never creates
the client, so the caller decides whether that is the real :class:`PyVmomiClient` or the
in-memory :class:`~cyberrange.providers.esxi.client.FakeVSphereClient`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from cyberrange.adapters import Adapter, CapabilityManifest
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import AuditSink, Clock, IdFactory
from cyberrange.providers.esxi.client import VSphereClient
from cyberrange.providers.esxi.compute import EsxiComputeAdapter
from cyberrange.providers.esxi.manifests import (
    esxi_compute_manifest,
    esxi_network_manifest,
    esxi_telemetry_manifest,
)
from cyberrange.providers.esxi.network import EsxiNetworkAdapter
from cyberrange.providers.esxi.telemetry import CollectionStore, EsxiTelemetryAdapter


@dataclass(frozen=True)
class EsxiSite:
    """The ESXi adapters bound to one vCenter client."""

    client: VSphereClient
    compute: EsxiComputeAdapter
    network: EsxiNetworkAdapter
    telemetry: EsxiTelemetryAdapter

    @property
    def adapters(self) -> tuple[Adapter, ...]:
        return (self.compute, self.network, self.telemetry)


def build_esxi_adapters(
    client: VSphereClient,
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    approve: Callable[[CapabilityManifest], CapabilityManifest] | None = None,
    receipts: Callable[[], ReceiptStore] | None = None,
    collection_store: CollectionStore | None = None,
) -> EsxiSite:
    """The ESXi compute, network and telemetry adapters on one client. ``approve`` turns each
    sealed manifest into an approved one (registration requires it); ``receipts`` makes each
    adapter's receipt store (default: in-memory); ``collection_store`` holds the telemetry
    adapter's simulated collection state (default: in-memory)."""

    def build(cls: type, manifest: CapabilityManifest, **extra: object) -> Adapter:
        if approve is not None:
            manifest = approve(manifest)
        return cls(
            client=client,
            manifest=manifest,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts() if receipts is not None else None,
            **extra,
        )

    compute = build(EsxiComputeAdapter, esxi_compute_manifest())
    network = build(EsxiNetworkAdapter, esxi_network_manifest())
    telemetry = build(EsxiTelemetryAdapter, esxi_telemetry_manifest(), store=collection_store)
    assert isinstance(telemetry, EsxiTelemetryAdapter)
    assert isinstance(compute, EsxiComputeAdapter)
    assert isinstance(network, EsxiNetworkAdapter)
    return EsxiSite(client=client, compute=compute, network=network, telemetry=telemetry)
