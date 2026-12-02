"""A range whose provision failed on an injected clone fault can still be torn down (T27;
plan 4.3 step 6, section 9; invariant 3).

The teardown plan powers every workload off before deleting it. A workload the failed
provision never created (or left partial) used to make ``compute.workload.power_off`` raise,
stalling the teardown workflow with the reservation held. Both providers are covered: the
mock provider and the ESXi fake, each behind the same adapter contract.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import FaultMode, MockProvider, build_mock_adapters
from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.compiler import TopologyCompiler
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    QuotaRequest,
    RangeState,
    RecordingAuditSink,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    NoApprovalRequired,
    ReservationService,
    ReservationState,
    StaticQuotaLimits,
    sample_inventory,
)
from cyberrange.providers.esxi.testing import make_esxi_env
from cyberrange.topology import InMemoryRevisionStore, RevisionService
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    WorkflowEngine,
    WorkflowStatus,
)

from .poc_guard_stub import AllowAllPocGuardForTests

TENANT = "tenant-a"


def _build(backend: str) -> dict[str, Any]:
    if backend == "esxi":
        esxi = make_esxi_env()
        clock, ids, sink = esxi.clock, esxi.ids, esxi.audit
        inventory = sample_inventory("esxi")
        adapters, faults, provider = esxi.site.adapters, esxi.client.faults, esxi.client
    else:
        clock, ids, sink = FixedClock(DEFAULT_EPOCH), SequentialIdFactory(), RecordingAuditSink()
        provider = MockProvider(site=sample_inventory("mock").sites[0].name, ids=ids)
        mock_site = build_mock_adapters(
            provider,
            clock=clock,
            ids=ids,
            audit=sink,
            approve=lambda m: approve_manifest(m, clock, ids),
        )
        inventory = sample_inventory("mock")
        adapters, faults = mock_site.adapters, provider.faults
    site = inventory.sites[0].name
    registry = AdapterRegistry(clock=clock, ids=ids, audit=sink)
    for adapter in adapters:
        registry.register(adapter.manifest, adapter, site=site)
    components = ComponentCatalog.load_default()
    store = InMemoryInventoryStore()
    quotas = StaticQuotaLimits(
        {
            TENANT: QuotaRequest(
                vcpu=1000,
                memory_mb=10_000_000,
                storage_gb=1_000_000,
                physical_duts=20,
                generator_ports=20,
                licenses=20,
                access_grants=20,
            )
        }
    )
    reservations = ReservationService(
        inventory=inventory,
        store=store,
        clock=clock,
        ids=ids,
        audit=sink,
        quotas=quotas,
        approvals=NoApprovalRequired(),
    )
    allocations = AllocationService(
        inventory=inventory, store=store, clock=clock, ids=ids, audit=sink
    )
    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=registry,
        clock=clock,
        ids=ids,
        audit=sink,
    )
    workflow_store = InMemoryWorkflowStore()
    engine = WorkflowEngine(
        store=workflow_store, registry=registry, clock=clock, ids=ids, audit=sink
    )
    lifecycle = RangeLifecycleService(
        poc_guard=AllowAllPocGuardForTests(),
        store=workflow_store,
        engine=engine,
        registry=registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=sink,
    )
    revisions = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=components,
        clock=clock,
        ids=ids,
        audit=sink,
    )
    return {
        "templates": TemplateCatalog.load_default(components),
        "revisions": revisions,
        "compiler": compiler,
        "lifecycle": lifecycle,
        "reservations": reservations,
        "allocations": allocations,
        "provider": provider,
        "faults": faults,
        "clock": clock,
    }


@pytest.mark.parametrize("backend", ["mock", "esxi"])
@pytest.mark.parametrize("nth", [1, 2])
def test_teardown_after_a_clone_fault_during_provision_succeeds(backend: str, nth: int) -> None:
    """Acceptance 1: provision with an injected clone fault, then tear down."""
    env = _build(backend)
    topology, _ = env["templates"].instantiate_validated("inline-dut", {}, tenant=TENANT)
    draft = env["revisions"].submit(topology, actor="author")
    revision = env["revisions"].approve(draft.id, actor="approver")
    start = DEFAULT_EPOCH + timedelta(days=1)
    compiled = env["compiler"].compile(
        revision, window=TimeWindow(start=start, end=start + timedelta(hours=4)), actor="operator"
    )
    reservation_id = compiled.plan.reservation_id
    env["faults"].inject(
        FaultMode.FAIL,
        operation="compute.vm.clone",
        nth=nth,
        times=50,
        reservation_id=reservation_id,
    )

    provisioned = env["lifecycle"].provision(compiled.plan, actor="operator")
    assert provisioned.workflow.status is not WorkflowStatus.SUCCEEDED, "the fault must bite"
    env["faults"].clear()

    torn = env["lifecycle"].teardown(provisioned.range.id, actor="operator")
    assert torn.state is RangeState.ARCHIVED
    assert torn.workflow.status is WorkflowStatus.SUCCEEDED
    # Provisioning's own rollback already released the reservation; the teardown result
    # still reports it as not held (T28 item 2), the same value a repeat request replays.
    assert torn.reservation_released is True
    assert env["provider"].inventory(reservation_id) == ()
    assert env["allocations"].list(reservation_id=reservation_id) == ()
    assert env["reservations"].get(reservation_id).state is ReservationState.RELEASED
    replay = env["lifecycle"].teardown(provisioned.range.id, actor="operator")
    assert replay.reservation_released is True
    assert replay.already_absent == torn.already_absent
    assert replay.empty_evidence_exports == torn.empty_evidence_exports
    # T28 item 5: nothing was collected for a range that never finished provisioning, and the
    # teardown says so instead of looking like a clean export.
    assert torn.already_absent, "the workloads the failed provision never created are absent"
    assert torn.empty_evidence_exports, "an empty evidence export must be surfaced"
    assert {
        n.target for n in torn.already_absent if n.operation == "telemetry.artifacts.export"
    } == set(torn.empty_evidence_exports)
    assert torn.unverified_steps == ()
