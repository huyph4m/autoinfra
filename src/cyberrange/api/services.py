"""The composition root: every service the API calls, wired once (task T16; plan §3).

:func:`build_services` assembles the platform from :class:`~.settings.Settings`:

* **Stores** - in memory by default; with ``storage="sqlite"`` the control-plane state (audit
  chain, topology revisions, inventory/reservations, workflows and ranges, runs, approvals,
  access grants, adapter receipts, API jobs/plans/idempotency) lives in ``data_dir`` and
  survives a restart. Evidence artifacts then go to a filesystem store under ``data_dir``.
* **Infrastructure** - the in-process *mock* provider with the four platform adapters and the
  four stimulus adapters (simulated TRex / Ostinato / Atomic Red Team / Caldera drivers).
  Nothing here touches real infrastructure; an inventory with a non-mock site is refused. The
  ESXi provider is not wired by this root (follow-up). The mock provider's infrastructure is
  always in memory, so after a restart durable range records describe resources the provider
  no longer has; teardown then reports ``already_absent``/``unverified_steps`` truthfully.
* **Bootstrap approvals** - registering an adapter needs an approved capability manifest. This
  root approves the shipped simulated manifests as ``bootstrap-security-approver``; a real
  deployment approves manifests through the T06 workflow instead.
* **Identity of simulated backends** - the VPN key provider is the in-repo fake and the run
  manifest signer derives its key from the secret *reference* (``HmacSigner.for_testing``);
  both are replaceable through the ``keys`` / ``signer`` arguments and neither is suitable for
  production.

Time and IDs are injected (``clock``, ``ids``): production uses ``SystemClock`` and
``RandomIdFactory``; tests pass ``FixedClock`` and ``SequentialIdFactory``.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cyberrange.access import (
    AccessService,
    GatewaySettings,
    InMemoryAccessStore,
    ReservationAccessRevoker,
    SqliteAccessStore,
)
from cyberrange.access.keys import KeyProvider
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.adapters import (
    AdapterRegistry,
    CapabilityManifest,
    InMemoryReceiptStore,
    SqliteReceiptStore,
)
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.api.jobs import InlineExecutor, JobRunner
from cyberrange.api.settings import Settings
from cyberrange.api.store import ApiStore, InMemoryApiStore, SqliteApiStore
from cyberrange.audit import AuditStore, InMemoryAuditStore, SqliteAuditStore
from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.compiler import AccessAddressSpace, TopologyCompiler
from cyberrange.domain import (
    ApprovalRecord,
    Clock,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    QuotaRequest,
    RandomIdFactory,
    Role,
    SystemClock,
)
from cyberrange.evidence import FilesystemArtifactStore, InMemoryArtifactStore
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    Inventory,
    ProviderKind,
    ReservationService,
    SqliteInventoryStore,
    StaticQuotaLimits,
    load_inventory,
    sample_inventory,
)
from cyberrange.policy import (
    ApprovalService,
    InMemoryApprovalStore,
    PolicyEngine,
    SqliteApprovalStore,
)
from cyberrange.runs import (
    HmacSigner,
    InMemoryRunIdentityService,
    InMemoryRunStore,
    RecordingSourceIsolator,
    RunController,
    Signer,
    SimulatedRangeProbe,
    SqliteRunStore,
    TickHook,
)
from cyberrange.stimulus import build_stimulus_adapters
from cyberrange.testcases import StimulusResolver, TestCaseCatalog, load_default_catalog
from cyberrange.topology import InMemoryRevisionStore, RevisionService, SqliteRevisionStore
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    SqliteWorkflowStore,
    WorkflowEngine,
)

BOOTSTRAP_APPROVER = "bootstrap-security-approver"


@dataclass
class Services:
    """Everything the routes use. Built by :func:`build_services`; closed with ``close``."""

    settings: Settings
    clock: Clock
    ids: IdFactory
    audit: AuditStore
    policy: PolicyEngine
    components: ComponentCatalog
    templates: TemplateCatalog
    revisions: RevisionService
    inventory: Inventory
    reservations: ReservationService
    allocations: AllocationService
    compiler: TopologyCompiler
    lifecycle: RangeLifecycleService
    workflow_store: Any
    test_cases: TestCaseCatalog
    resolver: StimulusResolver
    approvals: ApprovalService
    controller: RunController
    access: AccessService
    access_space: AccessAddressSpace
    provider: MockProvider
    compute_receipts: Any
    package_root: Path
    api_store: ApiStore
    jobs: JobRunner
    _closers: list[Callable[[], None]] = field(default_factory=list)

    def close(self) -> None:
        """Stop the job executor, then close stores and remove temporary directories."""
        self.jobs.shutdown()
        for closer in reversed(self._closers):
            closer()
        self._closers.clear()


def _bootstrap_approve(clock: Clock, ids: IdFactory) -> Callable[[CapabilityManifest], Any]:
    def approve(manifest: CapabilityManifest) -> CapabilityManifest:
        record = ApprovalRecord(
            approval_id=ids.new_id(IdPrefix.APPROVAL),
            approver=BOOTSTRAP_APPROVER,
            approver_role=Role.SECURITY_APPROVER,
            decided_at=clock.now(),
            subject_hash=manifest.content_hash(),
        )
        return manifest.approved_by(record)

    return approve


def _inventory(settings: Settings) -> Inventory:
    if settings.inventory_file is not None:
        inventory = load_inventory(settings.inventory_file)
    else:
        data = sample_inventory("mock").to_data()
        # The sandbox templates attach access links; give the sample site an access pool.
        data["sites"][0]["network"]["ip_pools"].append(
            {
                "name": "access",
                "prefix": "10.82.0.0/16",
                "plane": "access",
                "shared": True,
                "min_prefix_length": 24,
                "max_prefix_length": 29,
            }
        )
        inventory = Inventory.parse(data)
    unsupported = [s.name for s in inventory.sites if s.provider is not ProviderKind.MOCK]
    if unsupported:
        raise DomainValidationError(
            "this build wires only mock sites; the ESXi provider is not composed by the API",
            code="unsupported_site_provider",
            details={"sites": unsupported},
        )
    return inventory


def build_services(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    ids: IdFactory | None = None,
    signer: Signer | None = None,
    keys: KeyProvider | None = None,
    tick_hook: TickHook | None = None,
) -> Services:
    """Wire the platform. See the module docstring for what is real and what is simulated."""
    settings = settings or Settings()
    clock = clock or SystemClock()
    ids = ids or RandomIdFactory()
    closers: list[Callable[[], None]] = []

    if settings.data_dir is not None:
        root = Path(settings.data_dir)
        root.mkdir(parents=True, exist_ok=True)
    else:
        scratch = tempfile.TemporaryDirectory(prefix="cyberrange-api-")
        closers.append(scratch.cleanup)
        root = Path(scratch.name)
    sqlite = settings.storage == "sqlite"

    def track[T](store: T) -> T:
        close = getattr(store, "close", None)
        if close is not None:
            closers.append(close)
        return store

    audit: AuditStore = (
        track(SqliteAuditStore(root / "audit.db")) if sqlite else InMemoryAuditStore()
    )
    policy = PolicyEngine.default()
    components = ComponentCatalog.load_default()
    templates = TemplateCatalog.load_default(components)
    revisions = RevisionService(
        store=track(SqliteRevisionStore(root / "revisions.db"))
        if sqlite
        else InMemoryRevisionStore(),
        approvals=components,
        clock=clock,
        ids=ids,
        audit=audit,
    )

    inventory = _inventory(settings)
    inventory_store = (
        track(SqliteInventoryStore(root / "inventory.db")) if sqlite else InMemoryInventoryStore()
    )
    quotas = (
        StaticQuotaLimits(
            {t: QuotaRequest.parse(dict(q)) for t, q in settings.tenant_quotas.items()}
        )
        if settings.tenant_quotas
        else policy.quota_limits()
    )
    reservations = ReservationService(
        inventory=inventory,
        store=inventory_store,
        clock=clock,
        ids=ids,
        audit=audit,
        quotas=quotas,
        approvals=policy.reservation_approval_gate(),
    )
    allocations = AllocationService(
        inventory=inventory, store=inventory_store, clock=clock, ids=ids, audit=audit
    )

    # One mock provider per site; the API composes the sample/mock sites only.
    approve = _bootstrap_approve(clock, ids)
    receipts_path = root / "receipts.db"

    def make_receipts() -> Any:
        return track(SqliteReceiptStore(str(receipts_path))) if sqlite else InMemoryReceiptStore()

    site_names = [s.name for s in inventory.sites]
    if len(site_names) != 1:
        raise DomainValidationError(
            "this build composes exactly one mock site", code="unsupported_inventory"
        )
    site = site_names[0]
    provider = MockProvider(site=site, ids=ids)
    wf_registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    mock_site = build_mock_adapters(
        provider, clock=clock, ids=ids, audit=audit, approve=approve, receipts=make_receipts
    )
    for adapter in mock_site.adapters:
        wf_registry.register(adapter.manifest, adapter, site=site)
    stimulus = build_stimulus_adapters(
        provider, clock=clock, ids=ids, audit=audit, approve=approve, receipts=make_receipts
    )
    st_registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in stimulus.adapters:
        st_registry.register(adapter.manifest, adapter, site=site)

    access_store = track(SqliteAccessStore(root / "access.db")) if sqlite else InMemoryAccessStore()
    access = AccessService(
        store=access_store,
        keys=keys or FakeKeyProvider(),
        gateway=GatewaySettings(
            endpoint=settings.access_gateway_endpoint,
            server_public_key=settings.access_gateway_public_key,
        ),
        clock=clock,
        ids=ids,
        audit=audit,
    )
    access_space = AccessAddressSpace(
        inventory=inventory, allocations=allocations, reservations=reservations
    )

    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=wf_registry,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    workflow_store = (
        track(SqliteWorkflowStore(root / "workflow.db")) if sqlite else InMemoryWorkflowStore()
    )
    engine = WorkflowEngine(
        store=workflow_store, registry=wf_registry, clock=clock, ids=ids, audit=audit
    )
    lifecycle = RangeLifecycleService(
        store=workflow_store,
        engine=engine,
        registry=wf_registry,
        reservations=reservations,
        allocations=allocations,
        clock=clock,
        ids=ids,
        audit=audit,
        access_revoker=ReservationAccessRevoker(access),
        access_sweepers=(access,),
    )

    test_cases = load_default_catalog(clock=clock, ids=ids)
    resolver = StimulusResolver(
        catalog=test_cases,
        registry=st_registry,
        policy=policy,
        clock=clock,
        ids=ids,
        approvals=components,
        audit=audit,
    )
    approvals = ApprovalService(
        policy.bundle,
        track(SqliteApprovalStore(root / "approvals.db")) if sqlite else InMemoryApprovalStore(),
        clock=clock,
        ids=ids,
        audit=audit,
    )
    package_root = root / "packages"
    artifacts = (
        FilesystemArtifactStore(root / "artifacts", clock=clock, ids=ids, audit=audit)
        if sqlite
        else InMemoryArtifactStore(clock=clock, ids=ids, audit=audit)
    )
    controller = RunController(
        store=track(SqliteRunStore(root / "runs.db")) if sqlite else InMemoryRunStore(),
        adapters=stimulus.adapters,
        catalog=test_cases,
        policy=policy,
        approvals=approvals,
        signer=signer or HmacSigner.for_testing(settings.signing_key_ref),
        artifacts=artifacts,
        audit=audit,
        probe=SimulatedRangeProbe(clock=clock, provider=provider, seed=settings.probe_seed),
        identities=InMemoryRunIdentityService(),
        isolator=RecordingSourceIsolator(),
        provider=provider,
        clock=clock,
        ids=ids,
        package_root=package_root,
        workflow_store=workflow_store,
        snapshot_stores=(mock_site.compute.receipt_store,),
        snapshot_inventory=lambda reservation: provider.inventory(reservation),
        tick_hook=tick_hook,
    )

    api_store: ApiStore = track(SqliteApiStore(root / "api.db")) if sqlite else InMemoryApiStore()
    executor = None
    if settings.job_executor == "inline":
        executor = InlineExecutor()
    else:
        from concurrent.futures import ThreadPoolExecutor

        executor = ThreadPoolExecutor(
            max_workers=settings.job_workers, thread_name_prefix="cyberrange-job"
        )
    jobs = JobRunner(store=api_store, clock=clock, ids=ids, executor=executor)
    jobs.recover_interrupted()

    return Services(
        settings=settings,
        clock=clock,
        ids=ids,
        audit=audit,
        policy=policy,
        components=components,
        templates=templates,
        revisions=revisions,
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        compiler=compiler,
        lifecycle=lifecycle,
        workflow_store=workflow_store,
        test_cases=test_cases,
        resolver=resolver,
        approvals=approvals,
        controller=controller,
        access=access,
        access_space=access_space,
        provider=provider,
        compute_receipts=mock_site.compute.receipt_store,
        package_root=package_root,
        api_store=api_store,
        jobs=jobs,
        _closers=closers,
    )
