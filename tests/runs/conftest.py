"""Shared world for the run-controller tests (T14).

Everything is simulated: the T11 stimulus adapters on the mock provider, the in-memory
approval, audit and evidence stores, a fixed clock and sequential IDs. The controller is
wired exactly as production wires it, apart from the simulated backends.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.adapters.mock import MockProvider
from cyberrange.adapters.testing import SITE, approve
from cyberrange.audit import InMemoryAuditStore
from cyberrange.domain import (
    DEFAULT_EPOCH,
    ControlClass,
    FixedClock,
    Principal,
    Role,
    SequentialIdFactory,
)
from cyberrange.evidence import InMemoryArtifactStore
from cyberrange.policy import ApprovalService, InMemoryApprovalStore, PolicyEngine
from cyberrange.runs import (
    HmacSigner,
    InMemoryRunIdentityService,
    InMemoryRunStore,
    RecordingSourceIsolator,
    RunController,
    RunRecord,
    RunRequest,
    RunStore,
    SafetyThresholds,
    SimulatedRangeProbe,
    load_run_catalog,
)
from cyberrange.stimulus import StimulusSite, build_stimulus_adapters
from cyberrange.testcases import ResolveRequest, StimulusPlan, StimulusResolver

from . import _fixtures as fx

RESERVATION = "res_000001"
TENANT = fx.TENANT
REQUESTER = Principal(id="trainer-1", tenant=TENANT, roles=(Role.TRAINER,))
OPERATOR = Principal(id="operator-1", tenant=TENANT, roles=(Role.RANGE_OPERATOR,))
OUTSIDER = Principal(id="trainee-1", tenant=TENANT, roles=(Role.TRAINEE,))


def approver(role: Role) -> Principal:
    return Principal(id=f"approver-{role.value}", tenant=TENANT, roles=(role,))


@dataclass
class World:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: InMemoryAuditStore
    provider: MockProvider
    site: StimulusSite
    registry: AdapterRegistry
    policy: PolicyEngine
    approvals: ApprovalService
    resolver: StimulusResolver
    catalog: object
    """The run catalog the resolver was built from (public ``get``; no private access)."""
    topology: object
    """The default (inline IPS) range; ``topology_for`` picks the range for another case."""
    revisions: dict
    """Approved range revisions by control class value (same node ids, different control)."""
    artifacts: InMemoryArtifactStore
    store: RunStore
    probe: SimulatedRangeProbe
    identities: InMemoryRunIdentityService
    isolator: RecordingSourceIsolator
    signer: HmacSigner
    controller: RunController
    package_root: Path
    hooks: list

    def on_tick(self, hook: Callable[[str, object, int], None]) -> None:
        """Run ``hook(run_id, phase, seconds_in_phase)`` at every monitor tick."""
        self.hooks.append(hook)

    def planted(self, reservation_id: str = RESERVATION) -> list:
        """The ``range_node`` rows at the provider for a reservation."""
        return list(self.provider.inventory(reservation_id, kinds=["range_node"]))

    def package_json(self, record: RunRecord, name: str) -> dict:
        """A JSON artifact of the run's exported evidence package."""
        assert record.result is not None and record.result.package_dir is not None
        path = Path(record.result.package_dir) / "artifacts" / name
        return json.loads(path.read_text("utf-8"))

    def receipts(self, record: RunRecord, operation: str | None = None) -> list:
        """Every stimulus-adapter receipt of the run's reservation (optionally one operation)."""
        return [
            r
            for adapter in self.site.adapters
            for r in adapter.receipt_store.receipts(reservation_id=record.reservation_id)
            if operation is None or r.operation == operation
        ]

    def topology_for(self, test_case_id: str) -> object:
        """The approved range whose control node matches the test case's control class."""
        case = self.catalog.get(test_case_id).test_case
        return self.revisions[case.control_class.value]

    def plan(self, test_case_id: str, variant_id: str | None = None) -> StimulusPlan:
        resolution = self.resolver.resolve(
            ResolveRequest(
                test_case_id=test_case_id,
                topology_revision=self.topology_for(test_case_id),
                site=SITE,
                variant_id=variant_id,
            )
        )
        return resolution.require_plan()

    def revision_of(self, plan: StimulusPlan) -> object:
        """The stored revision the plan was resolved against; raises when none matches (a
        wrong-range request must fail loudly, never fall back to the default range)."""
        wanted = plan.topology_revision.content_hash
        for revision in self.revisions.values():
            if revision.content_hash == wanted:  # type: ignore[attr-defined]
                return revision
        raise LookupError(f"no stored topology revision has content hash {wanted}")

    def request(self, plan: StimulusPlan, key: str = "key-1", **overrides) -> RunRequest:
        data = {
            "idempotency_key": key,
            "requested_by": REQUESTER,
            "plan": plan,
            "topology_revision": (
                overrides["topology_revision"]
                if "topology_revision" in overrides
                else self.revision_of(plan)
            ),
            "reservation_id": RESERVATION,
            "site": SITE,
            "seed": 7,
            "starts_at": self.clock.now(),
        }
        data.update(overrides)
        return RunRequest(**data)

    def approve(self, run_id: str) -> RunRecord:
        """Every required approver approves exactly this manifest hash; then refresh."""
        record = self.controller.get(run_id)
        decision = self.controller.approval_decision(run_id)
        assert decision is not None
        for role in decision.required_approver_roles:
            self.approvals.approve(
                record.approval_request_id,
                approver=approver(role),
                role=role,
                subject_hash=record.manifest.compute_hash(),
            )
        return self.controller.refresh_approvals(run_id)

    def approved_run(self, test_case_id: str, key: str = "key-1", **overrides) -> RunRecord:
        record = self.controller.request_run(
            self.request(self.plan(test_case_id), key, **overrides)
        )
        return self.approve(record.id)

    def run(self, test_case_id: str, key: str = "key-1", **overrides) -> RunRecord:
        record = self.approved_run(test_case_id, key, **overrides)
        return self.controller.start(record.id)


def provision_workloads(
    provider: MockProvider, revision: object, reservation_id: str, *, skip: tuple[str, ...] = ()
) -> None:
    """What the range lifecycle leaves at the provider: one VM per software node, named by
    node id, owned by the reservation (the controller only targets provisioned nodes)."""
    for node in revision.topology.nodes:  # type: ignore[attr-defined]
        if node.type in ("network", "collector", "security_appliance") or node.id in skip:
            continue
        provider.add(
            kind="vm", name=node.id, reservation_id=reservation_id, tenant=TENANT, running=True
        )


class AllowAllPocGuardForTests:
    """Test-only guard: no reservation is POC-bound. Production code never has a default; a
    test that is not about the POC guard passes this one explicitly (task T32)."""

    def refuses(self, reservation_id: str) -> bool:
        return False


def build_world(
    tmp_path: Path,
    *,
    store: RunStore | None = None,
    tick_hook: Callable[[str, object, int], None] | None = None,
    unprovisioned: tuple[str, ...] = (),
    **controller_kwargs: object,
) -> World:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = InMemoryAuditStore()
    provider = MockProvider(site=SITE, ids=ids)
    site = build_stimulus_adapters(
        provider, clock=clock, ids=ids, audit=audit, approve=lambda m: approve(m, clock, ids)
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in site.adapters:
        registry.register(adapter.manifest, adapter, site=SITE)
    policy = PolicyEngine.default()
    approvals = ApprovalService(
        policy.bundle, InMemoryApprovalStore(), clock=clock, ids=ids, audit=audit
    )
    catalog = load_run_catalog(clock=clock, ids=ids)
    revisions = {c.value: fx.approved(fx.range_topology(c)) for c in ControlClass}
    topology = revisions[ControlClass.IPS.value]
    provision_workloads(provider, topology, RESERVATION, skip=unprovisioned)
    resolver = StimulusResolver(
        catalog=catalog,
        registry=registry,
        policy=policy,
        clock=clock,
        ids=ids,
        approvals=fx.lookup(),
        audit=audit,
    )
    artifacts = InMemoryArtifactStore(clock=clock, ids=ids, audit=audit)
    run_store = store if store is not None else InMemoryRunStore()
    probe = SimulatedRangeProbe(clock=clock, provider=provider, seed=11)
    identities = InMemoryRunIdentityService()
    isolator = RecordingSourceIsolator()
    signer = HmacSigner.for_testing()
    package_root = tmp_path / "packages"
    hooks: list = []

    def dispatch(run_id: str, phase: object, elapsed: int) -> None:
        if tick_hook is not None:
            tick_hook(run_id, phase, elapsed)
        for hook in list(hooks):
            hook(run_id, phase, elapsed)

    controller = RunController(
        store=run_store,
        adapters=site.adapters,
        catalog=catalog,
        policy=policy,
        approvals=approvals,
        signer=signer,
        artifacts=artifacts,
        audit=audit,
        probe=probe,
        identities=identities,
        isolator=isolator,
        provider=provider,
        clock=clock,
        ids=ids,
        package_root=package_root,
        tick_hook=dispatch,
        **{"poc_guard": AllowAllPocGuardForTests(), **controller_kwargs},
    )
    return World(
        clock=clock,
        ids=ids,
        audit=audit,
        provider=provider,
        site=site,
        registry=registry,
        policy=policy,
        approvals=approvals,
        resolver=resolver,
        catalog=catalog,
        topology=topology,
        revisions=revisions,
        artifacts=artifacts,
        store=run_store,
        probe=probe,
        identities=identities,
        isolator=isolator,
        signer=signer,
        controller=controller,
        package_root=package_root,
        hooks=hooks,
    )


@pytest.fixture
def world(tmp_path: Path) -> World:
    return build_world(tmp_path)


@pytest.fixture
def thresholds() -> SafetyThresholds:
    return SafetyThresholds()
