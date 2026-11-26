"""Verification of the Atomic Red Team snapshot-before receipt (plan §10.3 safeguards).

T11 only checks that a technique which needs a snapshot was given an ``rct_`` receipt id
(its format). The run controller proves the receipt is real, against the T13 reset
checkpoint of the range the run executes on:

* it exists in a receipt store, for this reservation and tenant;
* it is a *succeeded* ``compute.workload.snapshot`` receipt;
* it is for the target node the technique runs on, and that node is one of the
  checkpoint's workloads;
* it created exactly the checkpoint's snapshot (``<node>@<snapshot name>``);
* it is not stale (not older than ``max_age_seconds``) and not dated in the future;
* when an inventory is supplied, that snapshot still exists at the provider.

Anything else is a :class:`RunPreconditionError`; nothing is repaired or substituted.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta

from cyberrange.adapters import ExecutionReceipt, ReceiptStatus
from cyberrange.adapters.model import ProviderResource
from cyberrange.adapters.store import ReceiptStore
from cyberrange.domain import ensure_utc
from cyberrange.runs.errors import RunPreconditionError
from cyberrange.workflow import Checkpoint

SNAPSHOT_OPERATION = "compute.workload.snapshot"
DEFAULT_MAX_AGE_SECONDS = 24 * 3600

Inventory = Callable[[str], Iterable[ProviderResource]]


def _refuse(code: str, message: str, node: str, receipt_id: str) -> RunPreconditionError:
    return RunPreconditionError(
        message,
        code=code,
        details={"node": node, "receipt_id": receipt_id},
    )


def verify_snapshot_receipt(
    *,
    receipt_id: str,
    node: str,
    reservation_id: str,
    tenant: str,
    checkpoint: Checkpoint,
    stores: Sequence[ReceiptStore],
    now: datetime,
    inventory: Inventory | None = None,
    max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
) -> ExecutionReceipt:
    """Return the verified snapshot receipt or raise :class:`RunPreconditionError`."""
    moment = ensure_utc(now)
    found: ExecutionReceipt | None = None
    for store in stores:
        for receipt in store.receipts(reservation_id=reservation_id):
            if receipt.id == receipt_id:
                found = receipt
                break
        if found is not None:
            break
    if found is None:
        raise _refuse(
            "snapshot_receipt_unknown",
            "the snapshot receipt does not exist for this reservation",
            node,
            receipt_id,
        )
    if found.reservation_id != reservation_id or found.tenant != tenant:
        raise _refuse(
            "snapshot_receipt_foreign",
            "the snapshot receipt belongs to another reservation or tenant",
            node,
            receipt_id,
        )
    if found.operation != SNAPSHOT_OPERATION or found.status is not ReceiptStatus.SUCCEEDED:
        raise _refuse(
            "snapshot_receipt_not_a_snapshot",
            "the receipt is not a succeeded snapshot operation",
            node,
            receipt_id,
        )
    if found.target != node or node not in checkpoint.workloads:
        raise _refuse(
            "snapshot_receipt_wrong_target",
            "the receipt is not a snapshot of this target, or the target is not in the "
            "range's reset checkpoint",
            node,
            receipt_id,
        )
    wanted = f"{node}@{checkpoint.snapshot}"
    if not any(r.kind == "snapshot" and r.name == wanted for r in found.resources_created):
        raise _refuse(
            "snapshot_receipt_wrong_snapshot",
            "the receipt did not create the reset checkpoint's snapshot",
            node,
            receipt_id,
        )
    if found.finished_at > moment or moment - found.finished_at > timedelta(
        seconds=max_age_seconds
    ):
        raise _refuse(
            "snapshot_receipt_stale",
            "the snapshot receipt is stale or dated in the future",
            node,
            receipt_id,
        )
    if inventory is not None and not any(
        r.kind == "snapshot" and r.name == wanted for r in inventory(reservation_id)
    ):
        raise _refuse(
            "snapshot_missing",
            "the snapshot no longer exists at the provider",
            node,
            receipt_id,
        )
    return found
