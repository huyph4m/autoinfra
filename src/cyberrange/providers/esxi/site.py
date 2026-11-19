"""Assemble the ESXi compute and network adapters over one :class:`VSphereClient`.

A site runs one compute and one network adapter sharing a single client (one vCenter).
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
from cyberrange.providers.esxi.manifests import esxi_compute_manifest, esxi_network_manifest
from cyberrange.providers.esxi.network import EsxiNetworkAdapter


@dataclass(frozen=True)
class EsxiSite:
    """The ESXi adapters bound to one vCenter client."""

    client: VSphereClient
    compute: EsxiComputeAdapter
    network: EsxiNetworkAdapter

    @property
    def adapters(self) -> tuple[Adapter, ...]:
        return (self.compute, self.network)


def build_esxi_adapters(
    client: VSphereClient,
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    approve: Callable[[CapabilityManifest], CapabilityManifest] | None = None,
    receipts: Callable[[], ReceiptStore] | None = None,
) -> EsxiSite:
    """Both ESXi adapters on one client. ``approve`` turns each sealed manifest into an
    approved one (registration requires it); ``receipts`` makes each adapter's receipt
    store (default: in-memory)."""

    def build(cls: type, manifest: CapabilityManifest) -> Adapter:
        if approve is not None:
            manifest = approve(manifest)
        return cls(
            client=client,
            manifest=manifest,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts() if receipts is not None else None,
        )

    compute = build(EsxiComputeAdapter, esxi_compute_manifest())
    network = build(EsxiNetworkAdapter, esxi_network_manifest())
    assert isinstance(compute, EsxiComputeAdapter)
    assert isinstance(network, EsxiNetworkAdapter)
    return EsxiSite(client=client, compute=compute, network=network)
