"""T28 item 1: on the mock adapters a ``resource_id`` of a kind an operation does not act on
is rejected (``invalid_parameters``) by the shared ``find`` helper, for ``power_off`` and
``delete`` alike."""

from __future__ import annotations

import pytest

from cyberrange.adapters import ErrorCode, ReceiptStatus
from cyberrange.adapters.testing import Env


@pytest.mark.parametrize("operation", ["compute.workload.power_off", "compute.workload.delete"])
def test_a_non_workload_resource_id_is_rejected(env: Env, operation: str) -> None:
    assert env.site.compute.clone_vm(env.ctx_a, "c", "web", template="t").ok
    assert env.site.compute.snapshot(env.ctx_a, "s", "web", snapshot="ready").ok
    snap = env.provider.by_name(env.ctx_a.reservation_id, "web@ready", ("snapshot",))
    assert snap is not None
    before = env.provider.inventory(env.ctx_a.reservation_id)

    receipt = env.site.compute.call(env.ctx_a, operation, "bad", resource_id=snap.id)
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == ErrorCode.INVALID_PARAMETERS
    assert env.provider.inventory(env.ctx_a.reservation_id) == before
