"""AC7: non-vCenter endpoints, a missing VDS, and an out-of-range VLAN fail closed."""

from __future__ import annotations

import pytest

from cyberrange.adapters import ErrorCode
from cyberrange.providers.esxi import FakeVSphereClient, VSphereConnectionError
from cyberrange.providers.esxi.manifests import VLAN_OUT_OF_RANGE
from cyberrange.providers.esxi.testing import esxi_config, make_esxi_env


def test_connecting_to_a_standalone_esxi_host_fails_closed() -> None:
    client = FakeVSphereClient(esxi_config(), site="lab-east", ids=_ids(), is_vcenter=False)
    with pytest.raises(VSphereConnectionError) as exc:
        client.connect()
    assert exc.value.code == "not_vcenter"


def test_connecting_with_a_missing_vds_fails_closed() -> None:
    client = FakeVSphereClient(esxi_config(), site="lab-east", ids=_ids(), present_vds=False)
    with pytest.raises(VSphereConnectionError) as exc:
        client.connect()
    assert exc.value.code == "vds_not_found"


def test_a_vlan_outside_the_allocated_range_is_refused() -> None:
    env = make_esxi_env()
    receipt = env.site.network.call(
        env.ctx_a, "network.segment.create", "s", target="lan", vlan=5000
    )
    assert receipt.status.value == "rejected"
    assert receipt.error_code == VLAN_OUT_OF_RANGE
    assert env.client.inventory(env.ctx_a.reservation_id) == ()


def test_a_segment_without_a_vlan_is_refused() -> None:
    env = make_esxi_env()
    receipt = env.site.network.call(env.ctx_a, "network.segment.create", "s", target="lan")
    assert receipt.status.value == "rejected"
    assert receipt.error_code == ErrorCode.INVALID_PARAMETERS


def _ids():
    from cyberrange.domain import SequentialIdFactory

    return SequentialIdFactory()
