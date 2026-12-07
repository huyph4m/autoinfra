"""T57 acceptance criteria 3 and 4 end to end: the full path (launch, suspend, resume, reset,
teardown) on the fake vCenter with the simulated engine leaves nothing behind, and teardown
runs NICs, then port groups, then the VLAN release, asserted through recorded steps."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from cyberrange.api import Services, Settings, build_services
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.inventory import sample_inventory
from cyberrange.providers.esxi.compose import VcenterIac
from cyberrange.workflow import WorkflowKind

from .harness import BIG_QUOTA, TENANT
from .vcenter_iac import run_iac_path


@pytest.fixture
def services(tmp_path: Path) -> Iterator[Services]:
    inventory = tmp_path / "inventory.yaml"
    inventory.write_text(yaml.safe_dump(sample_inventory("esxi").to_data()), encoding="utf-8")
    settings = Settings(
        job_executor="inline", inventory_file=inventory, tenant_quotas={TENANT: BIG_QUOTA}
    )
    built = build_services(
        settings,
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
        vcenter_iac=VcenterIac(),
    )
    try:
        yield built
    finally:
        built.close()


def site_of(services: Services) -> str:
    return next(iter(services.sites))


def test_full_path_on_the_fake_vcenter_leaves_nothing_behind(services: Services) -> None:
    report = run_iac_path(services, site=site_of(services))
    assert report.steps == ["launched", "verified", "suspended_resumed_reset", "torn_down"]
    assert report.leftovers == ()
    assert services.provider.inventory(report.reservation_id, owned_only=True) == ()
    assert services.allocations.list() == ()
    assert services.audit.verify_chain().ok
    # the engine, not the adapter, created and destroyed the machine and the port group
    client = services.sites[site_of(services)].client
    ops = [op for op, _ in client.calls]
    assert "vm.provider_destroy" in ops and "portgroup.provider_destroy" in ops
    assert "vm.clone" not in ops


def test_teardown_order_nics_then_port_groups_then_the_vlan_release(services: Services) -> None:
    """Asserted through what is recorded: the teardown workflow's step order, the fake
    vCenter's call log, and what the allocation pool still held when each call was made."""
    client: Any = services.sites[site_of(services)].client
    held_at: dict[str, int] = {}
    original = client.provider_destroy

    def spy(moid: str, *, reservation_id: str) -> bool:
        held_at.setdefault(
            f"{client.get(moid).kind}.provider_destroy", len(services.allocations.list())
        )
        return original(moid, reservation_id=reservation_id)

    client.provider_destroy = spy
    report = run_iac_path(services, site=site_of(services))
    operations = _teardown_operations(services, report.reservation_id)
    # the NICs go with their machine (the machine's destroy removes what is attached to it),
    # so the recorded order is: machine and NICs, then port groups
    delete_vm = operations.index("compute.workload.delete")
    delete_segment = operations.index("network.segment.delete")
    assert delete_vm < delete_segment, operations
    calls = [op for op, _ in client.calls]
    assert calls.index("port_binding.destroy") < calls.index("portgroup.provider_destroy")
    # the VLAN was still allocated when the port group went, and released afterwards
    assert held_at["portgroup.provider_destroy"] > 0
    assert services.allocations.list(reservation_id=report.reservation_id) == ()


def _teardown_operations(services: Services, reservation_id: str) -> list[str]:
    workflow = services.workflow_store.find_workflow(
        reservation_id=reservation_id, kind=WorkflowKind.TEARDOWN
    )
    assert workflow is not None
    return [step.operation for step in services.workflow_store.steps(workflow.id)]


def test_a_failed_engine_destroy_is_compensated_by_receipt_through_the_whole_stack(
    services: Services,
) -> None:
    """Criterion 3: the engine's destroy fails once; teardown still ends archived, having
    deleted only what the receipts record, and a stray untagged machine is left alone."""
    client: Any = services.sites[site_of(services)].client
    stray = client.plant_foreign(kind="vm", name="stray")
    gate = None
    for built in services.sites.values():
        for adapter in built.platform_adapters:
            iac = getattr(adapter, "iac", None)
            if iac is not None:
                gate = iac.runner._engines["simulated"]
    assert gate is not None
    from cyberrange.iac.simulated import SimFaultMode

    gate.inject(SimFaultMode.FAIL, operation="destroy", node="box")
    report = run_iac_path(services, site=site_of(services))
    assert report.leftovers == ()
    assert client.foreign_objects() == (stray,)
    destroys = [run for run in gate._inner.runs if run[:2] == ("destroy", "box")]
    assert len(destroys) == 2 and destroys[0][2] != destroys[1][2]  # failed, then compensated
