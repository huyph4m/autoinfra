"""Reconciliation of a gateway's peers against the grants that account for them.

Reports three things and acts on at most one:

* ``foreign`` - peers the platform did not create (not ``managed``, or labelled for another
  installation). Reported, never removed or changed.
* ``orphaned`` - peers the platform created for this installation that no grant accounts for.
  Reported; removed only when the caller passes ``remove_orphans=True``, and then only after
  :func:`~cyberrange.access_gateway.client.remove_platform_peer` re-checks that the peer is
  platform-created.
* ``missing`` - peers a live grant expects but the gateway does not hold. Reported only (the
  grant's own retry or revoke path fixes them).
"""

from __future__ import annotations

from collections.abc import Mapping

from cyberrange.access.keys import PublicKeyText
from cyberrange.access_gateway.client import GatewayClient, remove_platform_peer
from cyberrange.access_gateway.models import LABEL_PREFIX
from cyberrange.domain import DomainModel


class ReconciliationReport(DomainModel):
    foreign: tuple[PublicKeyText, ...] = ()
    orphaned: tuple[PublicKeyText, ...] = ()
    removed: tuple[PublicKeyText, ...] = ()
    missing: tuple[PublicKeyText, ...] = ()
    accounted: int = 0
    """Peers on the gateway that a grant accounts for."""

    @property
    def clean(self) -> bool:
        return not (self.foreign or self.orphaned or self.missing)


def reconcile_peers(
    gateway: GatewayClient,
    *,
    accounted: Mapping[str, bool],
    label_prefix: str = LABEL_PREFIX,
    remove_orphans: bool = False,
) -> ReconciliationReport:
    """Compare the gateway with ``accounted`` (public key -> whether the peer should exist
    now; a stopped grant is accounted but expects no peer)."""
    peers = {p.public_key: p for p in gateway.list_peers()}
    foreign: list[str] = []
    orphaned: list[str] = []
    present = 0
    for key, peer in sorted(peers.items()):
        if key in accounted:
            present += 1
        elif peer.created_by_platform and peer.label.startswith(label_prefix):
            orphaned.append(key)
        else:
            foreign.append(key)
    missing = sorted(k for k, expected in accounted.items() if expected and k not in peers)
    removed: list[str] = []
    if remove_orphans:
        for key in orphaned:
            if remove_platform_peer(gateway, key, label_prefix=label_prefix):
                removed.append(key)
    return ReconciliationReport(
        foreign=tuple(foreign),
        orphaned=tuple(k for k in orphaned if k not in removed),
        removed=tuple(removed),
        missing=tuple(missing),
        accounted=present,
    )
