"""The composition root: every service the API calls, wired once (task T16; plan §3).

:func:`build_services` assembles the platform from :class:`~.settings.Settings`:

* **Stores** - in memory by default; with ``storage="sqlite"`` the control-plane state (audit
  chain, topology revisions, inventory/reservations, workflows and ranges, runs, approvals,
  access grants, adapter receipts, API jobs/plans/idempotency) lives in ``data_dir`` and
  survives a restart. Evidence artifacts then go to a filesystem store under ``data_dir``.
* **Infrastructure (T30)** - one composition per inventory site (:mod:`.sites`): a mock site
  gets the in-process *mock* provider; an ``esxi`` site gets the ESXi compute/network/telemetry
  adapters over a vSphere client that is the in-memory fake unless the site's settings opt in
  to the real ``PyVmomiClient`` (never a silent fallback; misconfiguration is refused at
  startup). Every site also gets the four simulated stimulus adapters (TRex / Ostinato /
  Atomic Red Team / Caldera drivers). Mixed inventories compose. The mock provider's
  infrastructure is always in memory, so after a restart durable range records describe
  resources the provider no longer has; teardown then reports
  ``already_absent``/``unverified_steps`` truthfully.
* **POC (T29)** - one POC store (in memory or sqlite ``poc.db``), the charter service and the
  T15 session, vendor, closeout and bake-off services. A :class:`PocReservationGuard` is
  handed to the run controller and the range lifecycle, which then refuse a charter-bound
  reservation unless the call comes through the POC session service or provisioner. The
  compiler reads site-to-site route matrices from the approved charter only.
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

import logging
import os
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from cyberrange.access import (
    AccessService,
    GatewaySettings,
    InMemoryAccessStore,
    ReservationAccessRevoker,
    SqliteAccessStore,
    VpnSessionService,
)
from cyberrange.access.keys import KeyProvider
from cyberrange.access.testing import FakeKeyProvider
from cyberrange.access_gateway import (
    GatewayClient,
    GatewayGrantPeers,
    SessionBridge,
    WireGuardGatewayAdapter,
    build_vpn_gateway,
    gateway_factory,
    gateway_manifest,
)
from cyberrange.adapters import (
    AdapterRegistry,
    CapabilityManifest,
    InMemoryReceiptStore,
    SqliteReceiptStore,
)
from cyberrange.adapters.backend import SiteRoutedBackend
from cyberrange.adapters.mock import MockProvider
from cyberrange.api.jobs import InlineExecutor, JobRunner
from cyberrange.api.roles import RoleSource
from cyberrange.api.secrets import env_secret_resolver
from cyberrange.api.settings import EsxiSiteSettings, Settings
from cyberrange.api.sites import (
    DEFAULT_CONNECT_TIMEOUT_SECONDS,
    ClientFactory,
    MergedReceipts,
    SiteInfra,
    approved_template_names,
    build_site,
    default_client_factory,
    load_inventory_checked,
    validate_site_settings,
)
from cyberrange.api.store import ApiStore, InMemoryApiStore, SqliteApiStore
from cyberrange.audit import AuditStore, InMemoryAuditStore, SqliteAuditStore
from cyberrange.catalog import (
    ChainedApprovalLookup,
    ComponentCatalog,
    DefinitionRegistry,
    DefinitionStore,
    InMemoryDefinitionStore,
    RolePermissions,
    SqliteDefinitionStore,
    TemplateCatalog,
    install_starters,
)
from cyberrange.catalog.vsphere_starters import install_vsphere_starters
from cyberrange.compiler import AccessAddressSpace, TopologyCompiler
from cyberrange.connections import (
    CatalogConnectionPermissions,
    ConnectionService,
    build_connection_service,
)
from cyberrange.dashboard import (
    DashboardHealthSink,
    DashboardService,
    DashboardStore,
    InMemoryDashboardStore,
    ObservedAuditStore,
    SqliteDashboardStore,
)
from cyberrange.domain import (
    AdapterFamily,
    ApprovalRecord,
    AuditSink,
    Clock,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    Principal,
    RandomIdFactory,
    Role,
    RunState,
    SystemClock,
)
from cyberrange.evidence import ArtifactStore, FilesystemArtifactStore, InMemoryArtifactStore
from cyberrange.iac import EngineRules, FilesystemStateStore
from cyberrange.identity import (
    IdentityService,
    InMemorySessionStore,
    InMemoryUserStore,
    SqliteSessionStore,
    SqliteUserStore,
    UserStatus,
)
from cyberrange.instances import (
    EventRecorder,
    ExpirySweeper,
    InMemoryInstanceStore,
    InMemoryPlanStore,
    InstanceService,
    InstanceStore,
    LaunchGate,
    ObservedWorkflowStore,
    SqliteInstanceStore,
    SqlitePlanStore,
)
from cyberrange.integrations import (
    IntegrationHealthService,
    build_integration_health,
    platform_checks,
)
from cyberrange.inventory import (
    AllocationService,
    DynamicQuotaLimits,
    InMemoryInventoryStore,
    Inventory,
    ReservationService,
    SqliteInventoryStore,
    sample_inventory,
)
from cyberrange.ipam import InMemoryIpamStore, IpamService, IpamStore, SqliteIpamStore
from cyberrange.knowledge import (
    FilesystemBlobStore,
    InMemoryKnowledgeStore,
    KnowledgeService,
    KnowledgeStore,
    Limits,
    SqliteKnowledgeStore,
)
from cyberrange.os_customization import (
    InMemoryOsCustomizationExecutionStore,
    OsCustomizationExecutionStore,
    OsCustomizationPackageRule,
    OsCustomizationRunner,
    SqliteOsCustomizationExecutionStore,
    summarize_record_customization,
)
from cyberrange.platform_settings import (
    CatalogSettingsPermissions,
    InMemorySettingsStore,
    PlatformSettingsService,
    SettingsStore,
    SqliteSettingsStore,
    resolve_effective_settings,
)
from cyberrange.poc import (
    BakeOffService,
    CharterRouteMatrixSource,
    CharterService,
    CloseoutService,
    InMemoryPocStore,
    PocProvisioner,
    PocSessionService,
    PocStore,
    SqlitePocStore,
    VendorAccessService,
)
from cyberrange.poc.session import PocReservationGuard
from cyberrange.policy import (
    ApprovalService,
    InMemoryApprovalStore,
    PolicyEngine,
    RoleResolver,
    SqliteApprovalStore,
)
from cyberrange.providers.esxi import LIVE_MONITOR_OPT_IN, build_esxi_adapters
from cyberrange.providers.esxi.compose import VcenterIac, compose_vcenter_iac
from cyberrange.rbac import (
    InMemoryRbacStore,
    RbacRoleSource,
    RbacService,
    SqliteRbacStore,
    apply_bootstrap_assignments,
)
from cyberrange.runs import (
    HmacSigner,
    InMemoryRunIdentityService,
    InMemoryRunStore,
    RangeProbe,
    RecordingSourceIsolator,
    RunController,
    Signer,
    SimulatedRangeProbe,
    SqliteRunStore,
    TickHook,
)
from cyberrange.scenarios import InMemoryScenarioStore, ScenarioService, SqliteScenarioStore
from cyberrange.testcases import StimulusResolver, TestCaseCatalog, load_default_catalog
from cyberrange.topology import InMemoryRevisionStore, RevisionService, SqliteRevisionStore
from cyberrange.virtualization import (
    CatalogVirtualizationPermissions,
    InMemoryPlatformSnapshotStore,
    InMemoryVirtualizationPlatformStore,
    MonitorReaderRegistry,
    PlatformSnapshotStore,
    ReaderMode,
    SiteMonitorBinding,
    SqlitePlatformSnapshotStore,
    SqliteVirtualizationPlatformStore,
    VirtualizationCollector,
    VirtualizationPlatformStore,
    VirtualizationService,
)
from cyberrange.workflow import (
    InMemoryWorkflowStore,
    RangeLifecycleService,
    SqliteWorkflowStore,
    WorkflowEngine,
    WorkflowKind,
    WorkflowStore,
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
    definitions: DefinitionRegistry
    """Node definition registry (T43), with the built-in starters installed. Topology
    validation, approval and compilation resolve pinned definitions through it (T44)."""
    templates: TemplateCatalog
    revisions: RevisionService
    scenarios: ScenarioService
    """Scenarios (T47): named, versioned designs over the revision history; instances of a
    scenario are not known until the instance service (T53) replaces the stub lookup."""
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
    probe: RangeProbe
    """The range probe the run controller samples (the simulated one unless overridden)."""
    artifacts: ArtifactStore
    """The evidence artifact store the run controller writes to."""
    access: AccessService
    access_space: AccessAddressSpace
    provider: SiteRoutedBackend
    sites: dict[str, SiteInfra]
    compute_receipts: Any
    package_root: Path
    api_store: ApiStore
    jobs: JobRunner
    poc_store: PocStore
    poc_guard: PocReservationGuard
    charters: CharterService
    poc_sessions: PocSessionService
    poc_provisioner: PocProvisioner
    poc_vendor: VendorAccessService
    poc_closeout: CloseoutService
    poc_bakeoff: BakeOffService
    identity: IdentityService
    """Local users and sessions (task T40); the identity provider of every request."""
    role_source: RoleSource
    """Where a signed-in user's roles come from (default: the platform-administrator flag)."""
    connections: ConnectionService
    """Saved connections to external systems (task T46); rights through the permission
    catalog with the role source as the custom-role resolver; probing through the mock."""
    integration_health: IntegrationHealthService
    """Health of integrations (task T50); checks run when a scheduler ticks or on demand."""
    instances: InstanceService
    """Instances of scenarios (task T53): launch, day-two operations, status and expiry."""
    instance_sweeper: ExpirySweeper
    """One expiry pass per ``tick``; a deployment runs ``serve`` on a thread."""
    vpn_gateway: GatewayClient
    """The WireGuard gateway the session list reads and revocation acts on: the in-memory
    simulated gateway unless the owner opted in to a live one (T56, decision D16)."""
    vpn_sessions: VpnSessionService
    """VPN sessions across a tenant's instances: tenant-scoped, revocable singly (T56)."""
    knowledge: KnowledgeService
    """The knowledge center (task T55): published scenarios with demo scripts, videos and
    attachments; also the scenario service's library hook."""
    dashboard: DashboardService
    """Live operations dashboard summary and change stream (task T59)."""
    platform_settings: PlatformSettingsService
    """Platform settings catalog, persisted overrides and D19 status (task T70)."""
    virtualization: VirtualizationService
    """Read-only virtualization platform registry, setup operations and A4.4 queries (task T75)."""
    virtualization_collector: VirtualizationCollector
    """Periodic read-only virtualization snapshot collector (task T75)."""
    ipam: IpamService
    """Virtualization Core IPAM, network asset inventory, conflict detection, and user IP ranges."""
    os_customizations: OsCustomizationRunner
    """Custom node in-OS customization runner (Option 1: Pre-Script, Option 2: AI Agent)."""
    _closers: list[Callable[[], None]] = field(default_factory=list)

    def close(self) -> None:
        """Stop the job executor, then close stores and remove temporary directories."""
        self.jobs.shutdown()
        for closer in reversed(self._closers):
            closer()
        self._closers.clear()


class _LateInstances:
    """The scenario service is built before the instance service (which needs it): this is
    the ``InstanceLookup`` it holds until :meth:`bind`. Unbound, no scenario has instances."""

    def __init__(self) -> None:
        self._service: InstanceService | None = None

    def bind(self, service: InstanceService) -> None:
        self._service = service

    def unarchived(self, scenario_id: str, *, tenant: str) -> Any:
        if self._service is None:
            return ()
        return self._service.unarchived(scenario_id, tenant=tenant)


class _LateLibrary:
    """The scenario service is built before the knowledge service (which needs it): this is
    the ``LibraryLookup`` it holds until :meth:`bind`. Unbound, there is no library (fail
    closed: every entry is unknown)."""

    def __init__(self) -> None:
        self._service: KnowledgeService | None = None

    def bind(self, service: KnowledgeService) -> None:
        self._service = service

    def snapshot(self, entry_id: str, *, principal: Principal) -> Any:
        if self._service is None:
            raise NotFoundError("library entry not found", details={})
        return self._service.snapshot(entry_id, principal=principal)


class _ControllerRuns:
    """``RunGuard`` over the run controller: runs of a reservation that are not closed."""

    def __init__(self, controller: RunController) -> None:
        self._controller = controller

    def open_runs(self, tenant: str, reservation_id: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                r.id
                for r in self._controller.list_runs(tenant)
                if r.reservation_id == reservation_id and r.state is not RunState.CLOSED
            )
        )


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
        inventory = load_inventory_checked(Path(settings.inventory_file).read_text("utf-8"))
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
    validate_site_settings(inventory, settings)
    return inventory


def _override[T](override: T | Callable[[T], T] | None, default: T, kind: type) -> T:
    """The test-only override for a composed part: nothing keeps the default; an object that
    implements the part's protocol (``kind``) is the replacement, even if it is also callable;
    any other callable maps the default to its replacement."""
    if override is None:
        return default
    if isinstance(override, kind):
        return override
    if callable(override):
        return override(default)
    raise TypeError(f"override must implement {kind.__name__} or be a callable returning one")


def _register_gateway_adapters(
    *,
    inventory: Inventory,
    registry: AdapterRegistry,
    connections: Any,
    access_space: AccessAddressSpace,
    gateway: GatewayClient,
    keys: KeyProvider,
    environ: Mapping[str, str],
    approve: Callable[[CapabilityManifest], Any],
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
) -> None:
    """The WireGuard gateway adapter (task T57, carried from T56): registered in the workflow
    registry at every site that declares the access family and has no access adapter (never a
    second one beside an existing adapter, which the compiler would refuse as ambiguous), and
    once, outside the registry, as the probe of ``vpn_gateway`` connections."""
    clients = gateway_factory(gateway=gateway, environ=environ)

    def targets(ref: Any, tenant: str, new_launch: bool) -> Any:
        return connections.target_for(ref, tenant=tenant, new_launch=new_launch)

    def build(site: str, *, in_inventory: bool = True) -> WireGuardGatewayAdapter:
        return WireGuardGatewayAdapter(
            provider=MockProvider(site=site, ids=ids),
            manifest=approve(gateway_manifest()),
            clock=clock,
            ids=ids,
            audit=audit,
            keys=keys,
            matrix_context=access_space.matrix_context,
            targets=targets,
            clients=clients,
            health_gateway=gateway,
            management_prefixes=access_space.pool_management_prefixes(site) if in_inventory else (),
            tenant_prefixes=access_space.pool_tenant_prefixes(site) if in_inventory else {},
        )

    for site in inventory.sites:
        if AdapterFamily.ACCESS not in site.adapter_families:
            continue
        if registry.find(family=AdapterFamily.ACCESS, site=site.name):
            continue
        adapter = build(site.name)
        registry.register(adapter.manifest, adapter, site=site.name)
    connections.register_probe("vpn_gateway", build("gateway-probe", in_inventory=False))


def _bind_vcenter_iac(
    wiring: VcenterIac,
    *,
    infra: Mapping[str, SiteInfra],
    definitions: DefinitionStore,
    workflow_store: WorkflowStore,
    reservations: ReservationService,
    revisions: RevisionService,
    connections: Any,
    egress: Any,
    states: Any,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
) -> None:
    """Bind an IaC runner to every vCenter site (task T57). The bindings are the stored
    provisioning plan of the reservation; the approved egress is the approved revision's."""

    def plan_of(reservation_id: str) -> Any:
        found = workflow_store.find_workflow(
            reservation_id=reservation_id, kind=WorkflowKind.PROVISION
        )
        return None if found is None else workflow_store.load_plan(found.id)

    def approved_egress(reservation_id: str) -> tuple[Any, ...]:
        revision_id = reservations.get(reservation_id).reservation.topology_revision_id
        if revision_id is None:
            return ()
        return tuple(revisions.get(revision_id).topology.egress.allow)

    def targets(ref: Any, tenant: str, new_launch: bool) -> Any:
        return connections.target_for(ref, tenant=tenant, new_launch=new_launch)

    for built in infra.values():
        if built.client is None:
            continue
        compose_vcenter_iac(
            wiring,
            site_adapters=built.platform_adapters,
            client=built.client,
            definitions=definitions,
            plan_of=plan_of,
            approved_egress=approved_egress,
            egress_settings=egress,
            targets=targets,
            clock=clock,
            ids=ids,
            audit=audit,
            states=states,
        )


def build_services(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    ids: IdFactory | None = None,
    signer: Signer | None = None,
    keys: KeyProvider | None = None,
    tick_hook: TickHook | None = None,
    client_factory: ClientFactory | None = None,
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    probe: RangeProbe | Callable[[RangeProbe], RangeProbe] | None = None,
    artifacts: ArtifactStore | Callable[[ArtifactStore], ArtifactStore] | None = None,
    role_source: RoleSource | None = None,
    environ: Mapping[str, str] | None = None,
    vcenter_iac: VcenterIac | None = None,
    settings_store: SettingsStore | None = None,
) -> Services:
    """Wire the platform. See the module docstring for what is real and what is simulated.

    ``probe`` and ``artifacts`` are **test-only** overrides of the run controller's range
    probe and evidence store (T35); production passes neither and gets the defaults. Each is
    either a replacement instance or a callable that receives the default and returns the
    replacement (so a test can wrap the real store to inject a failure). ``role_source``
    replaces the default role source (task T48 supplies the assignment-backed one) and
    ``environ`` the environment the bootstrap administrator's ``secret://`` password
    reference is resolved from (default: the process environment).

    If composition fails part-way (a vCenter that does not answer, a missing VDS, a bad
    store), everything opened so far - already-connected vCenter clients, stores, the scratch
    directory - is closed before the error propagates (task T32).

    ``vcenter_iac`` (task T57) hands definition-backed nodes on vCenter sites to an IaC
    engine: it installs the vSphere implementation of the starter definitions (1.1.0) and
    binds an IaC runner, the plan-time network gate and the stored plan's bindings to the
    site's ESXi adapters. Without it, nothing changes."""
    closers: list[Callable[[], None]] = []
    try:
        return _build_services(
            settings,
            clock=clock,
            ids=ids,
            signer=signer,
            keys=keys,
            tick_hook=tick_hook,
            client_factory=client_factory,
            connect_timeout_seconds=connect_timeout_seconds,
            probe=probe,
            artifacts=artifacts,
            role_source=role_source,
            environ=environ,
            vcenter_iac=vcenter_iac,
            settings_store=settings_store,
            closers=closers,
        )
    except BaseException as exc:
        for closer in reversed(closers):
            try:
                closer()
            except Exception as close_error:  # the composition error is the one that propagates
                exc.add_note(f"cleanup failed: {type(close_error).__name__}: {close_error}")
        raise


def _build_services(
    settings: Settings | None,
    *,
    clock: Clock | None,
    ids: IdFactory | None,
    signer: Signer | None,
    keys: KeyProvider | None,
    tick_hook: TickHook | None,
    client_factory: ClientFactory | None,
    connect_timeout_seconds: float,
    probe: RangeProbe | Callable[[RangeProbe], RangeProbe] | None,
    artifacts: ArtifactStore | Callable[[ArtifactStore], ArtifactStore] | None,
    role_source: RoleSource | None,
    environ: Mapping[str, str] | None,
    vcenter_iac: VcenterIac | None,
    settings_store: SettingsStore | None,
    closers: list[Callable[[], None]],
) -> Services:
    base_settings = settings or Settings()
    clock = clock or SystemClock()
    ids = ids or RandomIdFactory()

    if base_settings.data_dir is not None:
        root = Path(base_settings.data_dir)
        root.mkdir(parents=True, exist_ok=True)
    else:
        scratch = tempfile.TemporaryDirectory(prefix="cyberrange-api-")
        closers.append(scratch.cleanup)
        root = Path(scratch.name)
    sqlite = base_settings.storage == "sqlite"

    def track[T](store: T) -> T:
        close = getattr(store, "close", None)
        if close is not None:
            closers.append(close)
        return store

    resolved_settings_store: SettingsStore = (
        settings_store
        if settings_store is not None
        else (
            track(SqliteSettingsStore(root / "settings.db")) if sqlite else InMemorySettingsStore()
        )
    )
    settings_resolution = resolve_effective_settings(
        base_settings,
        store=resolved_settings_store,
        data_dir=root,
        environ=environ,
    )
    settings = settings_resolution.effective_settings

    audit_inner: AuditStore = (
        track(SqliteAuditStore(root / "audit.db")) if sqlite else InMemoryAuditStore()
    )
    audit: AuditStore = ObservedAuditStore(audit_inner)
    # Roles come from stored assignments (task T48) unless a test supplies its own source;
    # a source that also resolves custom roles (``resolve``) feeds the policy engine too.
    role_source = role_source or RbacRoleSource(
        track(SqliteRbacStore(root / "rbac.db")) if sqlite else InMemoryRbacStore()
    )
    policy = PolicyEngine.default(
        roles=role_source if isinstance(role_source, RoleResolver) else None
    )
    approvals = ApprovalService(
        policy.bundle,
        track(SqliteApprovalStore(root / "approvals.db")) if sqlite else InMemoryApprovalStore(),
        clock=clock,
        ids=ids,
        audit=audit,
    )
    components = ComponentCatalog.load_default()
    definition_store: DefinitionStore
    if sqlite:
        definition_store = track(
            SqliteDefinitionStore(root / "definitions.db", root / "definition-blobs")
        )
    else:
        definition_store = InMemoryDefinitionStore()
    # A custom role holding ``definition.manage`` works in the registry as in the engine (T48).
    definitions = DefinitionRegistry(
        store=definition_store,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=RolePermissions(role_source if isinstance(role_source, RoleResolver) else None),
        rules=(EngineRules(), OsCustomizationPackageRule()),
    )
    os_cust_store: OsCustomizationExecutionStore = (
        track(SqliteOsCustomizationExecutionStore(root / "os_customizations.db"))
        if sqlite
        else InMemoryOsCustomizationExecutionStore()
    )
    os_customizations = OsCustomizationRunner(
        registry=definitions,
        clock=clock,
        ids=ids,
        audit=audit,
        store=os_cust_store,
    )
    install_starters(definitions)
    if vcenter_iac is not None:
        install_vsphere_starters(definitions, vcenter_iac.implementation)  # type: ignore[arg-type]
    # Evaluation templates plus the starter scenarios (T51), whose nodes pin the starters
    # above; pins are checked per tenant through the registry.
    templates = TemplateCatalog.load_default(
        components, starters=True, definitions=definitions.lookup
    )
    revisions = RevisionService(
        store=track(SqliteRevisionStore(root / "revisions.db"))
        if sqlite
        else InMemoryRevisionStore(),
        # The component catalog answers first; the registry only answers names the catalog
        # does not know, and only as seen by the topology's own tenant, so a tenant's private
        # approved definition passes and another tenant's cannot be seen. Pins are resolved
        # per tenant the same way.
        approvals=lambda *, tenant: ChainedApprovalLookup(
            components, definitions.lookup(tenant=tenant)
        ),
        definitions=definitions.lookup,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    late_instances = _LateInstances()
    late_library = _LateLibrary()
    scenarios = ScenarioService(
        store=track(SqliteScenarioStore(root / "scenarios.db"))
        if sqlite
        else InMemoryScenarioStore(),
        revisions=revisions,
        clock=clock,
        ids=ids,
        audit=audit,
        definitions=definitions.lookup,
        templates=templates,
        instances=late_instances,
        library=late_library,
    )

    inventory = _inventory(settings)
    platform_settings = PlatformSettingsService(
        resolution=settings_resolution,
        store=resolved_settings_store,
        data_dir=root,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=CatalogSettingsPermissions(
            role_source if isinstance(role_source, RoleResolver) else None
        ),
        environ=environ,
        inventory_sites_provider=lambda: inventory.sites,
    )
    live_settings = platform_settings.live

    inventory_store = (
        track(SqliteInventoryStore(root / "inventory.db")) if sqlite else InMemoryInventoryStore()
    )
    quotas = DynamicQuotaLimits(
        live_settings.tenant_quotas,
        fallback=policy.quota_limits(),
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

    # One composition per site: mock provider or ESXi adapters (T30).
    approve = _bootstrap_approve(clock, ids)
    receipts_path = root / "receipts.db"

    def make_receipts() -> Any:
        return track(SqliteReceiptStore(str(receipts_path))) if sqlite else InMemoryReceiptStore()

    factory = client_factory or default_client_factory(
        clock, ids, templates=approved_template_names(components)
    )
    wf_registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    st_registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    infra: dict[str, SiteInfra] = {}
    for inv_site in inventory.sites:
        built = build_site(
            inv_site,
            settings.esxi_sites.get(inv_site.name, EsxiSiteSettings()),
            client_factory=factory,
            clock=clock,
            ids=ids,
            audit=audit,
            approve=approve,
            receipts=make_receipts,
            connect_timeout_seconds=connect_timeout_seconds,
            os_customizer=os_customizations,
        )
        if built.client is not None:
            closers.append(built.client.disconnect)
            if vcenter_iac is not None:
                # the IaC path declares suspend and resume (T57); the default ESXi manifest
                # does not, so this site's adapters are composed again on the same client
                esxi = build_esxi_adapters(
                    built.client,
                    clock=clock,
                    ids=ids,
                    audit=audit,
                    approve=approve,
                    receipts=make_receipts,
                    suspend=True,
                    os_customizer=os_customizations,
                )
                built = replace(
                    built,
                    platform_adapters=esxi.adapters,
                    compute_receipts=esxi.compute.receipt_store,
                )
        infra[inv_site.name] = built
        for adapter in built.platform_adapters:
            wf_registry.register(adapter.manifest, adapter, site=inv_site.name)
        for adapter in built.stimulus_adapters:
            st_registry.register(adapter.manifest, adapter, site=inv_site.name)
    provider = SiteRoutedBackend(
        {name: i.backend for name, i in infra.items()},
        site_of_reservation=lambda rid: reservations.get(rid).site,
    )
    stimulus_adapters = tuple(a for i in infra.values() for a in i.stimulus_adapters)
    compute_receipts = MergedReceipts(tuple(i.compute_receipts for i in infra.values()))

    access_store = track(SqliteAccessStore(root / "access.db")) if sqlite else InMemoryAccessStore()
    key_provider: KeyProvider = keys or FakeKeyProvider()
    access = AccessService(
        store=access_store,
        keys=key_provider,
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

    # POC: charters, their reservation bindings and every POC service share one store. The
    # guard is handed to the lifecycle and the controller so a charter-bound reservation
    # cannot be provisioned or run except through the POC services (task T29); the compiler
    # reads site-to-site route matrices from the approved charter only.
    poc_store: PocStore = track(SqlitePocStore(root / "poc.db")) if sqlite else InMemoryPocStore()
    charters = CharterService(
        store=poc_store, policy=policy, approvals=approvals, clock=clock, ids=ids, audit=audit
    )
    poc_guard = PocReservationGuard(charters=charters, store=poc_store)

    ipam_store: IpamStore = (
        track(SqliteIpamStore(root / "ipam.db")) if sqlite else InMemoryIpamStore()
    )
    ipam = IpamService(
        store=ipam_store,
        clock=clock,
        ids=ids,
        audit=audit,
        allocations=allocations,
    )
    user_store_ref: list[Any] = []

    def _user_aliases(user_ref: str) -> tuple[str, ...]:
        if not user_store_ref:
            return ()
        u_store = user_store_ref[0]
        found = None
        try:
            found = u_store.get_user(user_ref)
        except NotFoundError:
            found = u_store.find_by_login(user_ref)
        if found is None:
            return ()
        return (found.id, found.login)

    def _customization_lookup(pin: Any, tenant: str) -> dict[str, Any] | None:
        candidates = [
            r
            for r in definitions._store.list()
            if r.definition_id == pin.id
            and r.version == pin.version
            and r.manifest.digest == pin.digest
            and (r.tenant is None or r.tenant == tenant)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda r: r.tenant is None)
        summary = summarize_record_customization(definitions, candidates[0])
        return summary.to_data() if summary.mode.value != "none" else None

    compiler = TopologyCompiler(
        inventory=inventory,
        reservations=reservations,
        allocations=allocations,
        registry=wf_registry,
        clock=clock,
        ids=ids,
        audit=audit,
        route_matrices=CharterRouteMatrixSource(charters),
        definitions=definitions.lookup,
        user_ip_ranges=ipam,
        user_alias_resolver=_user_aliases,
        customization_lookup=_customization_lookup,
    )
    # Every step and range transition is reported to the instance change stream (T53).
    workflow_store = ObservedWorkflowStore(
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
        poc_guard=poc_guard,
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
    package_root = root / "packages"
    default_artifacts: ArtifactStore = (
        FilesystemArtifactStore(root / "artifacts", clock=clock, ids=ids, audit=audit)
        if sqlite
        else InMemoryArtifactStore(clock=clock, ids=ids, audit=audit)
    )
    artifacts = _override(artifacts, default_artifacts, ArtifactStore)
    default_probe: RangeProbe = SimulatedRangeProbe(
        clock=clock, provider=provider, seed=settings.probe_seed
    )
    probe = _override(probe, default_probe, RangeProbe)
    controller = RunController(
        store=track(SqliteRunStore(root / "runs.db")) if sqlite else InMemoryRunStore(),
        adapters=stimulus_adapters,
        catalog=test_cases,
        policy=policy,
        approvals=approvals,
        signer=signer or HmacSigner.for_testing(settings.signing_key_ref),
        artifacts=artifacts,
        audit=audit,
        probe=probe,
        identities=InMemoryRunIdentityService(),
        isolator=RecordingSourceIsolator(),
        provider=provider,
        clock=clock,
        ids=ids,
        package_root=package_root,
        workflow_store=workflow_store,
        snapshot_stores=tuple(i.compute_receipts for i in infra.values()),
        snapshot_inventory=provider.inventory,
        tick_hook=tick_hook,
        poc_guard=poc_guard,
    )

    poc_sessions = PocSessionService(
        store=poc_store,
        charters=charters,
        approvals=approvals,
        policy=policy,
        runs=controller,
        guard=poc_guard,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    poc_provisioner = PocProvisioner(sessions=poc_sessions, lifecycle=lifecycle)
    poc_vendor = VendorAccessService(
        store=poc_store,
        charters=charters,
        sessions=poc_sessions,
        policy=policy,
        approvals=approvals,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    poc_closeout = CloseoutService(
        store=poc_store,
        charters=charters,
        sessions=poc_sessions,
        vendor=poc_vendor,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    poc_bakeoff = BakeOffService(
        store=poc_store,
        charters=charters,
        sessions=poc_sessions,
        resolver=resolver,
        clock=clock,
        ids=ids,
        audit=audit,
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

    user_store = track(SqliteUserStore(root / "users.db")) if sqlite else InMemoryUserStore()
    user_store_ref.append(user_store)
    identity = IdentityService(
        users=user_store,
        sessions=track(SqliteSessionStore(root / "sessions.db"))
        if sqlite
        else InMemorySessionStore(),
        clock=clock,
        ids=ids,
        audit=audit,
        config=settings.identity_config,
    )
    if settings.bootstrap_admin is not None:
        boot = settings.bootstrap_admin
        identity.bootstrap_platform_admin(
            login=boot.login,
            display_name=boot.display_name,
            tenant=boot.tenant,
            password_ref=boot.password_ref,
            resolver=env_secret_resolver(environ),
        )
    if settings.bootstrap_assignments:
        # configured initial assignments (task T48, decision D17); a bad entry stops start-up
        if not isinstance(role_source, RbacRoleSource):
            raise DomainValidationError(
                "bootstrap_assignments need the assignment-backed role source",
                code="invalid_settings",
            )
        apply_bootstrap_assignments(
            RbacService(
                source=role_source,
                identity=identity,
                bundle=policy.bundle,
                clock=clock,
                ids=ids,
                audit=audit,
            ),
            [(a.user, a.role, a.tenant) for a in settings.bootstrap_assignments],
            user_store.find_by_login,
        )

    connections = build_connection_service(
        clock=clock,
        ids=ids,
        audit=audit,
        data_dir=root if sqlite else None,
        environ=environ,
        resolver=role_source if isinstance(role_source, RoleResolver) else None,
    )
    closers.append(connections.store.close)
    health_events = DashboardHealthSink()
    integration_health = build_integration_health(
        connections=connections,
        clock=clock,
        ids=ids,
        audit=audit,
        data_dir=root if sqlite else None,
        events=health_events,
        checks=platform_checks(
            connections=connections, workflow_store=workflow_store, artifacts=artifacts
        ),
    )
    closers.append(integration_health.store.close)

    instance_store: InstanceStore = (
        track(SqliteInstanceStore(root / "instances.db")) if sqlite else InMemoryInstanceStore()
    )
    workflow_store.observe(EventRecorder(instance_store, clock))
    instances = InstanceService(
        store=instance_store,
        scenarios=scenarios,
        revisions=revisions,
        compiler=compiler,
        reservations=reservations,
        allocations=allocations,
        lifecycle=lifecycle,
        workflow=workflow_store,
        access=access,
        integrations=integration_health,
        gate=LaunchGate(policy, quotas),
        plans=track(SqlitePlanStore(root / "instance-plans.db")) if sqlite else InMemoryPlanStore(),
        clock=clock,
        ids=ids,
        audit=audit,
        runs=_ControllerRuns(controller),
    )
    late_instances.bind(instances)
    knowledge_store: KnowledgeStore = (
        track(SqliteKnowledgeStore(root / "knowledge.db")) if sqlite else InMemoryKnowledgeStore()
    )
    knowledge = KnowledgeService(
        store=knowledge_store,
        blobs=FilesystemBlobStore(settings.knowledge_dir or root / "knowledge"),
        scenarios=scenarios,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=RolePermissions(role_source if isinstance(role_source, RoleResolver) else None),
        limits=lambda: Limits(
            max_video_bytes=live_settings.knowledge_max_video_bytes(),
            max_attachment_bytes=live_settings.knowledge_max_attachment_bytes(),
            max_presentation_bytes=live_settings.knowledge_max_presentation_bytes(),
            max_document_bytes=live_settings.knowledge_max_document_bytes(),
            tenant_quota_bytes=live_settings.knowledge_tenant_quota_bytes(),
            upload_ttl_seconds=live_settings.knowledge_upload_ttl_seconds(),
            max_uploads_per_tenant=live_settings.knowledge_max_uploads_per_tenant(),
        ),
    )
    late_library.bind(knowledge)
    connections.usage.register(instances.connection_usages)  # type: ignore[attr-defined]
    vpn_gateway = build_vpn_gateway(
        clock=clock,
        environ=os.environ if environ is None else environ,
        target_for=connections.target_as_system,
    )
    # A grant is also a peer on the gateway (T57, carried from T56), so a session list says
    # truthfully whether its peer exists; the gateway adapter probes and, at sites that
    # declare the access family and have no access adapter, serves access.grant.* steps.
    access.attach_peers(GatewayGrantPeers(vpn_gateway))
    _register_gateway_adapters(
        inventory=inventory,
        registry=wf_registry,
        connections=connections,
        access_space=access_space,
        gateway=vpn_gateway,
        keys=key_provider,
        environ=os.environ if environ is None else environ,
        approve=approve,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    vpn_permissions = CatalogConnectionPermissions(
        role_source if isinstance(role_source, RoleResolver) else None
    )
    vpn_sessions = VpnSessionService(
        store=access_store,
        access=access,
        gateway=SessionBridge(vpn_gateway),
        permissions=vpn_permissions,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    env_map = os.environ if environ is None else environ
    virt_reader_mode: ReaderMode = (
        "real" if env_map.get(LIVE_MONITOR_OPT_IN) == "1" else "simulated"
    )
    virt_platform_store: VirtualizationPlatformStore = (
        track(SqliteVirtualizationPlatformStore(root / "virtualization.db"))
        if sqlite
        else InMemoryVirtualizationPlatformStore()
    )
    virt_snapshot_store: PlatformSnapshotStore = (
        track(SqlitePlatformSnapshotStore(root / "virtualization.db"))
        if sqlite
        else InMemoryPlatformSnapshotStore()
    )
    virt_site_bindings = {
        inv_site.name: SiteMonitorBinding(
            site=inv_site,
            provider_inventory=infra[inv_site.name].backend,
            vsphere_client=infra[inv_site.name].client,
        )
        for inv_site in inventory.sites
    }
    virt_readers = MonitorReaderRegistry(
        clock=clock,
        connections=connections,
        site_bindings=virt_site_bindings,
        default_mode=virt_reader_mode,
    )
    closers.append(virt_readers.close)
    virtualization = VirtualizationService(
        store=virt_platform_store,
        snapshots=virt_snapshot_store,
        readers=virt_readers,
        connections=connections,
        inventory=inventory,
        reservations=reservations,
        instances=instances,
        scenarios=scenarios,
        policy=policy,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=CatalogVirtualizationPermissions(
            role_source if isinstance(role_source, RoleResolver) else None
        ),
        live_settings=live_settings,
    )
    connections.usage.register(virtualization.connection_usages)  # type: ignore[attr-defined]
    ipam.attach_virtualization(virtualization)
    virtualization.subscribe_polls(
        lambda ev: (
            ipam.scan_virtualization(actor="system.virtualization", platform_id=ev.platform.id)
            if ev.succeeded
            else None
        )
    )
    virtualization_collector = VirtualizationCollector(virtualization)

    dashboard_store: DashboardStore = (
        track(SqliteDashboardStore(root / "dashboard.db")) if sqlite else InMemoryDashboardStore()
    )
    dashboard = DashboardService(
        store=dashboard_store,
        scenarios=scenarios,
        instances=instances,
        vpn_sessions=vpn_sessions,
        identity=identity,
        integrations=integration_health,
        inventory=inventory,
        reservations=reservations,
        quotas=quotas,
        policy=policy,
        audit=audit,
        clock=clock,
        ids=ids,
        virtualization=virtualization,
        permissions=vpn_permissions,
        known_tenants=tuple(settings.tenant_quotas.keys()),
    )
    closers.append(dashboard.close_subscriptions)

    platform_settings.bind_status_providers(
        has_platform_admin=lambda: any(
            u.platform_admin and u.status is UserStatus.ACTIVE for u in user_store.list_users()
        ),
        connections_provider=connections.store.list_all,
    )
    platform_settings.log_startup_overrides_once(logging.getLogger("cyberrange.api"))

    if vcenter_iac is not None:
        _bind_vcenter_iac(
            vcenter_iac,
            infra=infra,
            definitions=definition_store,
            workflow_store=workflow_store,
            reservations=reservations,
            revisions=revisions,
            connections=connections,
            egress=policy.bundle.egress,
            states=track(FilesystemStateStore(root / "iac-state")) if sqlite else None,
            clock=clock,
            ids=ids,
            audit=audit,
        )

    return Services(
        settings=settings,
        clock=clock,
        ids=ids,
        audit=audit,
        policy=policy,
        components=components,
        definitions=definitions,
        templates=templates,
        revisions=revisions,
        scenarios=scenarios,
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
        probe=probe,
        artifacts=artifacts,
        access=access,
        access_space=access_space,
        provider=provider,
        sites=infra,
        compute_receipts=compute_receipts,
        package_root=package_root,
        api_store=api_store,
        jobs=jobs,
        poc_store=poc_store,
        poc_guard=poc_guard,
        charters=charters,
        poc_sessions=poc_sessions,
        poc_provisioner=poc_provisioner,
        poc_vendor=poc_vendor,
        poc_closeout=poc_closeout,
        poc_bakeoff=poc_bakeoff,
        identity=identity,
        role_source=role_source,
        connections=connections,
        integration_health=integration_health,
        instances=instances,
        instance_sweeper=ExpirySweeper(instances),
        vpn_gateway=vpn_gateway,
        vpn_sessions=vpn_sessions,
        knowledge=knowledge,
        dashboard=dashboard,
        platform_settings=platform_settings,
        virtualization=virtualization,
        virtualization_collector=virtualization_collector,
        ipam=ipam,
        os_customizations=os_customizations,
        _closers=closers,
    )
