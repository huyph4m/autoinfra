"""Dashboard read-model service, brief cache with event invalidation, and stream (task T59).

Safety properties
    * **Public interfaces only**: every figure is computed through the owning services
      (:class:`ScenarioService`, :class:`InstanceService`, :class:`VpnSessionService`,
      :class:`IdentityService`, :class:`IntegrationHealthService`, :class:`Inventory` /
      :class:`ReservationService` / :class:`QuotaLimits`, and :class:`AuditStore`) — never by
      reading another package's sqlite tables.
    * **Strict tenant scoping (invariant 16)**: a tenant user sees only its own tenant's objects
      and only those it has rights to view; no figure counts an unseen tenant. Platform
      administrators see all tenants and may filter by ``tenant``. A non-administrator passing
      another ``tenant`` is refused and audited.
    * **Viewer-scoped recent activity**: callers lacking ``audit.view`` receive ``may_view=False``
      and zero audit entries; tenant callers with ``audit.view`` see only ``event.tenant ==
      principal.tenant`` (never platform ``tenant=None`` or foreign events).
    * **Bounded store-call budget**: summaries execute in O(1) store calls independent of
      instance count, and repeated reads within the brief TTL (clamped to the earliest expiry or
      activity window boundary) are served from an event-invalidated, bounded LRU cache.
"""

from __future__ import annotations

import threading
from collections import OrderedDict, deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from cyberrange.access import VpnSession, VpnSessionService
from cyberrange.audit import AuditRecord, AuditStore
from cyberrange.connections import CatalogConnectionPermissions
from cyberrange.dashboard.errors import DashboardPermissionError, DashboardScopeError
from cyberrange.dashboard.models import (
    FAILED_STATES,
    LAUNCHING_STATES,
    RUNNING_STATES,
    ActiveUserItem,
    ActiveUsersFigures,
    ActivityItem,
    CapacityQuotaRollup,
    DashboardConfig,
    DashboardEvent,
    DashboardHostCapacityItem,
    DashboardIntegrationItem,
    DashboardPlatformCapacityItem,
    DashboardProvisionedVmItem,
    DashboardScope,
    DashboardSummary,
    DashboardVpnSession,
    InstanceFigures,
    IntegrationHealthRollup,
    OrphanedResourceItem,
    OrphanedResourcesFigures,
    ProvisionedVmsFigures,
    QuotaDimensions,
    RecentActivityFigures,
    RecentScenarioItem,
    ReconciliationSnapshot,
    ScenarioFigures,
    SiteCapacitySummary,
    TenantCapacityQuota,
    VirtualizationCapacityFigures,
    VirtualizationWidgetStatus,
    VpnFigures,
)
from cyberrange.dashboard.observer import DashboardHealthSink, ObservedAuditStore
from cyberrange.dashboard.store import DashboardStore
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    Clock,
    CyberRangeError,
    HealthStatus,
    IdFactory,
    IdPrefix,
    PlatformRole,
    PolicyDeniedError,
    Principal,
    QuotaRequest,
    RangeState,
    TimeWindow,
)
from cyberrange.identity import IdentityService, User, UserStatus
from cyberrange.instances import ARCHIVED, InstanceService, InstanceSummary
from cyberrange.integrations import (
    HealthChange,
    IntegrationHealthService,
    IntegrationKind,
    IntegrationSummary,
)
from cyberrange.inventory import (
    Inventory,
    QuotaLimits,
    ReservationRecord,
    ReservationService,
    ReservationState,
    peak_usage,
)
from cyberrange.policy import Action, PolicyEngine, ResourceContext
from cyberrange.policy.catalog import DASHBOARD_VIEW
from cyberrange.scenarios import Caller, ScenarioEntry, ScenarioService, ScenarioStatus
from cyberrange.virtualization import (
    PlatformOverview,
    PlatformStatus,
    PollCompletedEvent,
    ProvisionedVmsQueryResult,
    VirtualizationPlatform,
    VirtualizationService,
)
from cyberrange.workflow import ReconciliationReport

_SYSTEM_VIRT_READER = Principal(
    id="system.dashboard",
    tenant="platform",
    roles=(PlatformRole.PLATFORM_ADMIN.value,),
)

_DEGRADED_PLATFORM_STATUSES: frozenset[PlatformStatus] = frozenset(
    {
        PlatformStatus.STALE,
        PlatformStatus.UNREACHABLE,
        PlatformStatus.AUTH_FAILED,
    }
)


class Permissions(Protocol):
    def holds(self, principal: Principal, permission: str) -> bool: ...


_SCENARIO_STREAM_ACTIONS: frozenset[str] = frozenset(
    {
        "scenario.create",
        "scenario.duplicate",
        "scenario.import",
        "scenario.update",
        "scenario.save_draft",
        "scenario.submit",
        "scenario.withdraw",
        "scenario.approve",
        "scenario.reject",
        "scenario.transfer",
        "scenario.share",
        "scenario.archive",
        "scenario.restore",
        "scenario.delete",
    }
)

_INSTANCE_STREAM_ACTIONS: frozenset[str] = frozenset(
    {
        "instance.launch",
        "instance.provision",
        "instance.suspend",
        "instance.resume",
        "instance.extend",
        "instance.reset",
        "instance.redeploy",
        "instance.teardown",
        "instance.force_cleanup",
        "instance.expire",
        "instance.expiry_warning",
        "instance.access_revoke",
        "instance.share",
    }
)

_VPN_STREAM_ACTIONS: frozenset[str] = frozenset(
    {
        "vpn.session.revoke",
        "access.grant.issue",
        "access.grant.revoke",
        "access.grant.expire",
        "access.emergency.disconnect",
    }
)

_USER_STREAM_ACTIONS: frozenset[str] = frozenset(
    {
        "identity.sign_in",
        "identity.session_revoke",
        "identity.user_invite",
        "identity.user_update",
        "identity.user_disable",
        "identity.user_enable",
        "identity.invitation_accept",
        "identity.reset_complete",
    }
)

_INTEGRATION_STREAM_ACTIONS: frozenset[str] = frozenset(
    {
        "integration.status_change",
        "integration.maintenance",
        "integration.check",
    }
)


def _stream_kind(action: str) -> str | None:
    if action in _INSTANCE_STREAM_ACTIONS:
        return "instance"
    if action in _SCENARIO_STREAM_ACTIONS:
        return "scenario"
    if action in _VPN_STREAM_ACTIONS:
        return "vpn"
    if action in _USER_STREAM_ACTIONS:
        return "user"
    if action in _INTEGRATION_STREAM_ACTIONS:
        return "integration"
    return None


CacheKey = tuple[str, str, tuple[str, ...], tuple[str, ...], str | None, bool]


@dataclass(frozen=True)
class _CacheEntry:
    expires_at: datetime
    generation: int
    summary: DashboardSummary


def _is_platform_admin(principal: Principal) -> bool:
    return PlatformRole.PLATFORM_ADMIN.value in principal.roles


def _coalesce_events(events: Sequence[DashboardEvent]) -> list[DashboardEvent]:
    """Collapse internal sub-events of one composite operation within an unread slice so each
    user-level operation (launch, suspend, teardown, VPN revoke) yields one stream update."""
    instance_correlations = {
        e.correlation_id for e in events if e.kind == "instance" and e.correlation_id is not None
    }
    instance_reservations = {
        e.reservation_id for e in events if e.kind == "instance" and e.reservation_id is not None
    }
    provisioned_instances = {e.subject_id for e in events if e.action == "instance.provision"}
    revoked_vpn_grants = {e.subject_id for e in events if e.action == "vpn.session.revoke"}
    latest_poll_seq_by_platform = {
        e.subject_id: e.seq for e in events if e.action == "virtualization.poll"
    }

    result: list[DashboardEvent] = []
    for event in events:
        if (
            event.action == "virtualization.poll"
            and latest_poll_seq_by_platform.get(event.subject_id) != event.seq
        ):
            continue
        # When both launch acceptance and provision completion of the same instance sit in the
        # unread slice, emit one update at completion; if read mid-flight, launch emits on its own.
        if event.action == "instance.launch" and event.subject_id in provisioned_instances:
            continue
        # Sub-events emitted on the same correlation ID or reservation during an instance launch,
        # access revoke, or teardown are covered by the owning instance event.
        if (
            event.kind == "vpn"
            and event.action in ("access.grant.issue", "access.grant.revoke")
            and (
                (event.correlation_id is not None and event.correlation_id in instance_correlations)
                or (
                    event.reservation_id is not None
                    and event.reservation_id in instance_reservations
                )
            )
        ):
            continue
        # VpnSessionService.revoke emits access.grant.revoke then vpn.session.revoke on the grant.
        if event.action == "access.grant.revoke" and event.subject_id in revoked_vpn_grants:
            continue
        result.append(event)
    return result


class DashboardService:
    """Aggregates live operational read models and stream updates across owning services."""

    def __init__(
        self,
        *,
        store: DashboardStore,
        scenarios: ScenarioService,
        instances: InstanceService,
        vpn_sessions: VpnSessionService,
        identity: IdentityService,
        integrations: IntegrationHealthService,
        inventory: Inventory,
        reservations: ReservationService,
        quotas: QuotaLimits,
        policy: PolicyEngine,
        audit: AuditStore,
        clock: Clock,
        ids: IdFactory,
        virtualization: VirtualizationService | None = None,
        permissions: Permissions | None = None,
        config: DashboardConfig | None = None,
        known_tenants: Iterable[str] = (),
        vpn_handshake_interval_seconds: int = 180,
    ) -> None:
        self._store = store
        self._scenarios = scenarios
        self._instances = instances
        self._vpn_sessions = vpn_sessions
        self._identity = identity
        self._integrations = integrations
        self._inventory = inventory
        self._reservations = reservations
        self._quotas = quotas
        self._policy = policy
        self._audit = audit
        self._clock = clock
        self._ids = ids
        self._virtualization = virtualization
        self._permissions: Permissions = permissions or CatalogConnectionPermissions()
        self._config = config or DashboardConfig()
        self._vpn_handshake_window = timedelta(seconds=vpn_handshake_interval_seconds)

        self._lock = threading.RLock()
        self._cache: OrderedDict[CacheKey, _CacheEntry] = OrderedDict()
        self._generation = 0
        self._audit_observed = False
        self._fully_seeded_audit = False
        self._synced_audit_seq = 0
        self._dashboard_audit_count = 0
        self._platform_relevant_audit_count = 0
        self._recent_platform_activity: deque[AuditRecord] = deque(
            maxlen=max(200, self._config.recent_activity_limit * 4)
        )
        self._recent_tenant_activity: dict[str, deque[AuditRecord]] = {}
        self._tenant_relevant_audit_count: dict[str, int] = {}
        self._platform_visibility: dict[str, VirtualizationPlatform] = {}
        self._unsubscribers: list[Any] = []
        self._known_tenants: set[str] = {t for t in known_tenants if t}
        for entry in policy.bundle.quotas.tenants:
            self._known_tenants.add(entry.tenant)

        if isinstance(audit, ObservedAuditStore):
            self._seed_from_existing_audit(audit)
            audit.observe(self)
            self._audit_observed = True
        if isinstance(integrations.events, DashboardHealthSink):
            integrations.events.observe(self)
        if virtualization is not None:
            self.bind_virtualization(virtualization)

    def bind_virtualization(self, virtualization: VirtualizationService) -> None:
        """Attach :class:`VirtualizationService` and subscribe to poll and delete notifications."""
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()
        self._virtualization = virtualization
        self._unsubscribers.append(virtualization.subscribe_polls(self.on_poll_completed))
        self._unsubscribers.append(virtualization.subscribe_delete(self.on_platform_deleted))
        self.invalidate()

    def close_subscriptions(self) -> None:
        """Unsubscribe from virtualization notifications on shutdown."""
        for unsub in self._unsubscribers:
            unsub()
        self._unsubscribers.clear()

    def _record_tenant_activity(self, record: AuditRecord) -> None:
        tenant = record.event.tenant
        if not tenant:
            return
        buf = self._recent_tenant_activity.get(tenant)
        if buf is None:
            buf = deque(maxlen=max(200, self._config.recent_activity_limit * 4))
            self._recent_tenant_activity[tenant] = buf
        buf.append(record)
        self._tenant_relevant_audit_count[tenant] = (
            self._tenant_relevant_audit_count.get(tenant, 0) + 1
        )

    def _seed_from_existing_audit(self, audit: AuditStore) -> None:
        """Seed known tenants, recent activity buffer, and reconcile state from a bounded tail of
        audit rows committed before wiring, without emitting startup rows onto the live stream."""
        total = audit.count()
        if total <= 0:
            self._fully_seeded_audit = True
            return
        self._synced_audit_seq = total
        existing_reconciles = {
            s.scope_key for s in self._store.list_reconciliations(include_unscoped=True)
        }
        start = max(1, total - self._config.max_stream_events + 1)
        self._fully_seeded_audit = start == 1
        for seq in range(start, total + 1):
            r = audit.get(seq)
            if r.event.tenant:
                self._known_tenants.add(r.event.tenant)
            if r.event.action.startswith("dashboard."):
                self._dashboard_audit_count += 1
            else:
                self._platform_relevant_audit_count += 1
                self._recent_platform_activity.append(r)
                self._record_tenant_activity(r)
            if (
                r.event.action == "range.reconcile"
                and f"range:{r.event.subject_id}" not in existing_reconciles
            ):
                self._capture_audit_reconciliation(r.event)

    @property
    def config(self) -> DashboardConfig:
        return self._config

    @property
    def store(self) -> DashboardStore:
        return self._store

    def invalidate(self) -> None:
        """Explicitly invalidate all cached dashboard summaries."""
        with self._lock:
            self._generation += 1
            self._cache.clear()

    # ================================================================ observers

    def on_audit_record(self, record: AuditRecord) -> None:
        """Process one committed audit record: update tenants, reconciliations, cache and stream."""
        event = record.event
        with self._lock:
            if record.sequence > self._synced_audit_seq:
                self._synced_audit_seq = record.sequence
            if event.tenant:
                self._known_tenants.add(event.tenant)
            if event.action.startswith("dashboard."):
                self._dashboard_audit_count += 1
                return
            self._platform_relevant_audit_count += 1
            self._recent_platform_activity.append(record)
            self._record_tenant_activity(record)
            self._generation += 1
            self._cache.clear()

            if event.action == "range.reconcile":
                self._capture_audit_reconciliation(event)
                return

            # Failed or denied attempts do not push stream updates, except transitions whose own
            # failure outcome represents a state change (failed provision, degraded/down health).
            if event.outcome is AuditOutcome.DENIED:
                return
            if event.outcome is AuditOutcome.FAILURE and event.action not in (
                "instance.provision",
                "integration.status_change",
                "integration.check",
            ):
                return

            kind = _stream_kind(event.action)
            if kind is not None:
                res_id: str | None = None
                raw_res = event.details.get("reservation_id")
                if isinstance(raw_res, str) and raw_res:
                    res_id = raw_res
                elif kind == "instance" and event.tenant:
                    try:
                        res_id = self._instances.record(
                            event.tenant, event.subject_id
                        ).reservation_id
                    except CyberRangeError:
                        res_id = None
                self._store.append_event(
                    at=event.timestamp,
                    kind=kind,
                    action=event.action,
                    subject_type=event.subject_type,
                    subject_id=event.subject_id,
                    tenant=event.tenant,
                    actor=event.actor,
                    correlation_id=event.correlation_id,
                    reservation_id=res_id,
                )

    def on_health_change(self, change: HealthChange) -> None:
        """Invalidate the summary cache when an integration changes health status."""
        with self._lock:
            if change.tenant:
                self._known_tenants.add(change.tenant)
            self._generation += 1
            self._cache.clear()

    def on_poll_completed(self, event: PollCompletedEvent) -> None:
        """Invalidate cached summaries and push one dashboard stream update on completed poll."""
        with self._lock:
            self._platform_visibility[event.platform.id] = event.platform
            for shared_tenant in event.platform.shared_with:
                self._known_tenants.add(shared_tenant)
            self._generation += 1
            self._cache.clear()
            self._store.append_event(
                at=event.polled_at,
                kind="virtualization",
                action="virtualization.poll",
                subject_type="virtualization_platform",
                subject_id=event.platform.id,
                tenant=None,
                actor="system.virtualization",
            )

    def on_platform_deleted(self, platform_id: str) -> None:
        """Invalidate cached summaries when a monitor-only virtualization platform is deleted."""
        with self._lock:
            self._platform_visibility.pop(platform_id, None)
            self._generation += 1
            self._cache.clear()

    def _sync_unobserved_audit(self) -> None:
        """When constructed over an unwrapped ``AuditStore`` (e.g. direct unit tests), catch up
        on a bounded tail of audit records appended since the last sync."""
        if self._audit_observed:
            return
        total = self._audit.count()
        with self._lock:
            start = self._synced_audit_seq
        if total <= start:
            return
        first_seq = max(start + 1, total - self._config.max_stream_events + 1)
        if first_seq > start + 1:
            with self._lock:
                self._synced_audit_seq = first_seq - 1
        for seq in range(first_seq, total + 1):
            self.on_audit_record(self._audit.get(seq))

    def _capture_audit_reconciliation(self, event: AuditEvent) -> None:
        details = dict(event.details)
        raw_orphans = details.get("orphans", ())
        orphans_list = raw_orphans if isinstance(raw_orphans, list | tuple) else ()
        reservation_id = (
            str(details["reservation_id"])
            if isinstance(details.get("reservation_id"), str) and details["reservation_id"]
            else None
        )
        site = (
            str(details["site"])
            if isinstance(details.get("site"), str) and details["site"]
            else self._default_site_name()
        )
        items = tuple(
            OrphanedResourceItem(
                site=site,
                resource_id=str(rid),
                kind="resource",
                name=str(rid),
                reservation_id=reservation_id,
                range_id=event.subject_id,
                tenant=event.tenant,
                reconciled_at=event.timestamp,
            )
            for rid in orphans_list
        )
        self._store.put_reconciliation(
            ReconciliationSnapshot(
                scope_key=f"range:{event.subject_id}",
                site=site,
                range_id=event.subject_id,
                reservation_id=reservation_id,
                tenant=event.tenant,
                reconciled_at=event.timestamp,
                orphans=items,
            )
        )

    def _default_site_name(self) -> str:
        return self._inventory.sites[0].name if self._inventory.sites else "default"

    def record_reconciliation(
        self,
        report: ReconciliationReport,
        *,
        range_id: str | None = None,
        tenant: str | None = None,
        actor: str = "system.reconcile",
    ) -> tuple[ReconciliationSnapshot, ...]:
        """Record the outcome of a range or site reconciliation pass and invalidate cache."""
        now = self._clock.now()
        reservations_by_id = {r.id: r for r in self._reservations.list()}
        if range_id is not None:
            resolved_tenant = tenant
            res_id: str | None = None
            for finding in (*report.orphans, *report.missing, *report.matched):
                if finding.reservation_id:
                    res_id = finding.reservation_id
                    if resolved_tenant is None and res_id in reservations_by_id:
                        resolved_tenant = reservations_by_id[res_id].tenant
                    break
            items = tuple(
                OrphanedResourceItem(
                    site=report.site,
                    resource_id=f.resource_id,
                    kind=f.kind,
                    name=f.name,
                    reservation_id=f.reservation_id or res_id,
                    range_id=range_id,
                    tenant=resolved_tenant,
                    reconciled_at=now,
                )
                for f in report.orphans
            )
            snap = ReconciliationSnapshot(
                scope_key=f"range:{range_id}",
                site=report.site,
                range_id=range_id,
                reservation_id=res_id,
                tenant=resolved_tenant,
                reconciled_at=now,
                orphans=items,
            )
            self._store.put_reconciliation(snap)
            self._on_manual_reconcile(now, report.site, range_id, resolved_tenant, actor)
            return (snap,)

        # Site-wide reconciliation: partition orphans by owning reservation's tenant so tenant
        # dashboards see only their own tenant's orphans and platform admins see all.
        by_tenant: dict[str | None, list[OrphanedResourceItem]] = {}
        existing = [
            s
            for s in self._store.list_reconciliations(include_unscoped=True)
            if s.scope_key.startswith(f"site:{report.site}:")
        ]
        for snap in existing:
            by_tenant.setdefault(snap.tenant, [])
        if tenant is not None:
            by_tenant.setdefault(tenant, [])
        by_tenant.setdefault(None, [])

        for finding in report.orphans:
            owner_tenant = tenant
            if owner_tenant is None and finding.reservation_id in reservations_by_id:
                owner_tenant = reservations_by_id[finding.reservation_id].tenant
            by_tenant.setdefault(owner_tenant, []).append(
                OrphanedResourceItem(
                    site=report.site,
                    resource_id=finding.resource_id,
                    kind=finding.kind,
                    name=finding.name,
                    reservation_id=finding.reservation_id,
                    range_id=None,
                    tenant=owner_tenant,
                    reconciled_at=now,
                )
            )

        written: list[ReconciliationSnapshot] = []
        for owner_tenant, items_list in sorted(by_tenant.items(), key=lambda kv: kv[0] or ""):
            suffix = owner_tenant if owner_tenant is not None else "_platform"
            snap = ReconciliationSnapshot(
                scope_key=f"site:{report.site}:{suffix}",
                site=report.site,
                range_id=None,
                reservation_id=None,
                tenant=owner_tenant,
                reconciled_at=now,
                orphans=tuple(items_list),
            )
            self._store.put_reconciliation(snap)
            written.append(snap)
        self._on_manual_reconcile(now, report.site, report.site, tenant, actor)
        return tuple(written)

    def _on_manual_reconcile(
        self, at: datetime, site: str, subject_id: str, tenant: str | None, actor: str
    ) -> None:
        with self._lock:
            if tenant:
                self._known_tenants.add(tenant)
            self._generation += 1
            self._cache.clear()
            self._store.append_event(
                at=at,
                kind="reconciliation",
                action="dashboard.reconcile",
                subject_type="site",
                subject_id=subject_id,
                tenant=tenant,
                actor=actor,
            )

    # ========================================================== authorization

    def _emit_denied(
        self, principal: Principal, *, reason: str, details: dict[str, Any] | None = None
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=principal.id,
                action="dashboard.access_denied",
                subject_type="dashboard",
                subject_id="-",
                tenant=principal.tenant,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                outcome=AuditOutcome.DENIED,
                details={"reason": reason, **(details or {})},
            )
        )

    def require_view(self, principal: Principal) -> None:
        """Require ``dashboard.view``; audit and raise 403 ``policy_denied`` otherwise."""
        if self._permissions.holds(principal, DASHBOARD_VIEW):
            return
        self._emit_denied(
            principal, reason="permission_required", details={"permission": DASHBOARD_VIEW}
        )
        raise DashboardPermissionError(
            f"the {DASHBOARD_VIEW} permission is required",
            details={"permission": DASHBOARD_VIEW, "rule_ids": [f"permission.{DASHBOARD_VIEW}"]},
        )

    def _resolve_scope(self, principal: Principal, tenant: str | None) -> tuple[bool, str | None]:
        """Return ``(is_platform_admin, scope_tenant)``.

        Non-platform-administrators are strictly confined to ``principal.tenant``; passing any
        other ``tenant`` raises 403 ``tenant_scope_violation`` (invariant 16)."""
        self.require_view(principal)
        is_admin = _is_platform_admin(principal)
        if not is_admin:
            if tenant is not None and tenant != principal.tenant:
                self._emit_denied(principal, reason="tenant_scope_violation")
                raise DashboardScopeError(
                    "only platform administrators may view another tenant's dashboard",
                    details={"rule_ids": [f"permission.{DASHBOARD_VIEW}"]},
                )
            return False, principal.tenant
        if tenant is not None:
            # Validate Name format via DomainModel without echoing raw input.
            DashboardScope.parse({"mode": "tenant", "tenant": tenant})
            return True, tenant
        return True, None

    # ================================================================ summary

    def summary(
        self,
        principal: Principal,
        *,
        tenant: str | None = None,
        include_inactive_vms: bool = True,
    ) -> DashboardSummary:
        """Compute (or serve from the brief event-invalidated cache) the dashboard summary."""
        is_admin, scope_tenant = self._resolve_scope(principal, tenant)
        self._sync_unobserved_audit()

        now = self._clock.now()
        key: CacheKey = (
            principal.id,
            principal.tenant,
            tuple(sorted(principal.roles)),
            tuple(sorted(principal.projects)),
            scope_tenant,
            bool(include_inactive_vms),
        )
        with self._lock:
            gen = self._generation
            cached = self._cache.get(key)
            if cached is not None and cached.generation == gen and now < cached.expires_at:
                self._cache.move_to_end(key)
                return cached.summary

        computed, deadline = self._build_summary(
            principal,
            is_admin=is_admin,
            scope_tenant=scope_tenant,
            include_inactive_vms=bool(include_inactive_vms),
            now=now,
        )
        ttl_end = now + timedelta(seconds=self._config.cache_ttl_seconds)
        expires_at = min(ttl_end, deadline) if deadline is not None else ttl_end

        if self._config.cache_ttl_seconds > 0:
            with self._lock:
                if self._generation == gen:
                    self._cache[key] = _CacheEntry(
                        expires_at=expires_at, generation=gen, summary=computed
                    )
                    self._cache.move_to_end(key)
                    while len(self._cache) > self._config.max_cache_entries:
                        self._cache.popitem(last=False)
        return computed

    def _build_summary(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        include_inactive_vms: bool,
        now: datetime,
    ) -> tuple[DashboardSummary, datetime | None]:
        deadlines: list[datetime] = []

        # 1. Instances (1 InstanceStore call + 1 ReservationService call + 1 WorkflowStore call)
        visible_instances = self._instances.list_visible(
            principal, self._policy, tenant=scope_tenant
        )
        res_to_instance = {s.instance.reservation_id: s.instance.id for s in visible_instances}

        # 2. Held reservations for capacity/quota (1 ReservationService call)
        held_reservations = self._reservations.list(
            tenant=scope_tenant, state=ReservationState.HELD
        )

        # 3. Recent activity (0 or 1 AuditStore call)
        recent_activity, audit_tenants = self._compute_recent_activity(
            principal, is_admin=is_admin, scope_tenant=scope_tenant, now=now
        )

        # 4. Active users (1 IdentityService call; also discovers all user tenants when unfiltered)
        active_users, user_tenants, all_users_listed, user_deadline = self._compute_active_users(
            principal, is_admin=is_admin, scope_tenant=scope_tenant, now=now
        )
        if user_deadline is not None:
            deadlines.append(user_deadline)

        # 5. Virtualization capacity (platform admin only) & provisioned VMs (T77; A4.5)
        virt_capacity, provisioned_vms, virt_tenants = self._compute_virtualization(
            principal,
            is_admin=is_admin,
            scope_tenant=scope_tenant,
            include_inactive_vms=include_inactive_vms,
        )

        # 6. Discover full tenant set ONLY for platform administrators
        if is_admin:
            all_tenants = self._discover_platform_tenants(
                principal,
                visible_instances=visible_instances,
                held_reservations=held_reservations,
                audit_tenants=audit_tenants,
                user_tenants=user_tenants,
                virt_tenants=virt_tenants,
                all_users_listed=all_users_listed,
            )
            effective_tenants = (scope_tenant,) if scope_tenant is not None else all_tenants
            scope = DashboardScope(
                mode="platform" if scope_tenant is None else "tenant",
                tenant=scope_tenant,
                available_tenants=all_tenants,
            )
        else:
            effective_tenants = (principal.tenant,)
            scope = DashboardScope(
                mode="tenant",
                tenant=principal.tenant,
                available_tenants=(principal.tenant,),
            )

        # 7. Scenarios
        scenarios, scenario_deadline = self._compute_scenarios(
            principal, is_admin=is_admin, effective_tenants=effective_tenants, now=now
        )
        if scenario_deadline is not None:
            deadlines.append(scenario_deadline)

        # 8. Instance figures
        instances_fig, instance_deadline = self._summarize_instances(visible_instances, now=now)
        if instance_deadline is not None:
            deadlines.append(instance_deadline)

        # 9. VPN sessions
        vpn_fig, vpn_deadline = self._compute_vpn(
            principal,
            is_admin=is_admin,
            effective_tenants=effective_tenants,
            res_to_instance=res_to_instance,
            now=now,
        )
        if vpn_deadline is not None:
            deadlines.append(vpn_deadline)

        # 10. Integration health roll-up
        integrations_fig = self._compute_integrations(
            principal,
            is_admin=is_admin,
            scope_tenant=scope_tenant,
            effective_tenants=effective_tenants,
        )

        # 11. Capacity & quota per tenant (+ site capacity for unfiltered platform view)
        capacity_quota = self._compute_capacity_and_quota(
            is_admin=is_admin,
            scope_tenant=scope_tenant,
            effective_tenants=effective_tenants,
            held_reservations=held_reservations,
            now=now,
        )

        # 12. Orphaned resources from last reconciliation
        orphans_fig = self._compute_orphans(
            principal,
            is_admin=is_admin,
            scope_tenant=scope_tenant,
            visible_instances=visible_instances,
            now=now,
        )

        future_deadlines = [d for d in deadlines if d > now]
        earliest = min(future_deadlines) if future_deadlines else None
        summary = DashboardSummary(
            generated_at=now,
            last_seq=self._store.last_seq(),
            scope=scope,
            scenarios=scenarios,
            instances=instances_fig,
            vpn=vpn_fig,
            active_users=active_users,
            integrations=integrations_fig,
            capacity_and_quota=capacity_quota,
            recent_activity=recent_activity,
            orphaned_resources=orphans_fig,
            virtualization_capacity=virt_capacity,
            provisioned_vms=provisioned_vms,
        )
        return summary, earliest

    def _discover_platform_tenants(
        self,
        principal: Principal,
        *,
        visible_instances: Sequence[InstanceSummary],
        held_reservations: Sequence[ReservationRecord],
        audit_tenants: Iterable[str],
        user_tenants: Iterable[str],
        virt_tenants: Iterable[str] = (),
        all_users_listed: bool = False,
    ) -> tuple[str, ...]:
        with self._lock:
            tenants = set(self._known_tenants)
        tenants.add(principal.tenant)
        tenants.update(s.instance.tenant for s in visible_instances)
        tenants.update(r.tenant for r in held_reservations)
        tenants.update(audit_tenants)
        tenants.update(user_tenants)
        tenants.update(virt_tenants)
        for subj in self._integrations.subjects():
            if subj.tenant:
                tenants.add(subj.tenant)
            tenants.update(subj.shared_with)
        if not all_users_listed:
            try:
                for user in self._identity.list_users(
                    actor=principal.id, scope=None, limit=100_000
                ):
                    tenants.update(user.tenants)
            except CyberRangeError:
                pass
        return tuple(sorted(tenants))

    # --------------------------------------------------------------- scenarios

    def _compute_scenarios(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        effective_tenants: Sequence[str],
        now: datetime,
    ) -> tuple[ScenarioFigures, datetime | None]:
        by_status: dict[str, int] = {s.value: 0 for s in ScenarioStatus}
        entries: list[ScenarioEntry] = []
        if is_admin:
            for t in effective_tenants:
                caller = Caller(id=principal.id, tenant=t, administrator=True)
                entries.extend(self._scenarios.list(caller, include_archived=True))
        else:
            ctx = ResourceContext(tenant=principal.tenant, resource_type="scenario")
            if self._policy.authorize(principal, Action.TOPOLOGY_VIEW, ctx, at=now).allowed:
                entries.extend(self._scenarios.list(Caller.of(principal), include_archived=True))

        recent_window = timedelta(hours=self._config.recently_changed_hours)
        recent_cutoff = now - recent_window
        recent_items: list[RecentScenarioItem] = []
        boundaries: list[datetime] = []

        for entry in entries:
            scn = entry.scenario
            by_status[scn.status.value] = by_status.get(scn.status.value, 0) + 1
            if scn.updated_at >= recent_cutoff:
                recent_items.append(
                    RecentScenarioItem(
                        id=scn.id,
                        tenant=scn.tenant,
                        title=scn.title,
                        status=scn.status.value,
                        owner=scn.owner,
                        updated_at=scn.updated_at,
                    )
                )
                boundaries.append(scn.updated_at + recent_window)

        recent_items.sort(key=lambda item: (-item.updated_at.timestamp(), item.id))
        earliest = min(boundaries) if boundaries else None
        return (
            ScenarioFigures(
                total=len(entries),
                by_status=dict(sorted(by_status.items())),
                recently_changed_count=len(recent_items),
                recently_changed=tuple(recent_items[: self._config.recent_scenarios_limit]),
            ),
            earliest,
        )

    # --------------------------------------------------------------- instances

    def _summarize_instances(
        self, visible: Sequence[InstanceSummary], *, now: datetime
    ) -> tuple[InstanceFigures, datetime | None]:
        by_state: dict[str, int] = {}
        by_owner: dict[str, int] = {}
        live_total = 0
        archived = 0
        running = 0
        launching = 0
        suspended = 0
        failed = 0
        expiring_24h = 0
        expiring_window = timedelta(hours=self._config.expiring_within_hours)
        boundaries: list[datetime] = []

        for row in visible:
            st = row.state
            by_state[st] = by_state.get(st, 0) + 1
            if st == ARCHIVED:
                archived += 1
                continue
            live_total += 1
            owner = row.instance.owner
            by_owner[owner] = by_owner.get(owner, 0) + 1
            if st in RUNNING_STATES:
                running += 1
            if st in LAUNCHING_STATES:
                launching += 1
            if st == RangeState.SUSPENDED.value:
                suspended += 1
            if st in FAILED_STATES:
                failed += 1
            if row.expires_at is not None:
                if row.expires_at - now <= expiring_window:
                    expiring_24h += 1
                else:
                    boundaries.append(row.expires_at - expiring_window)

        earliest = min(boundaries) if boundaries else None
        return (
            InstanceFigures(
                total=live_total,
                archived=archived,
                running=running,
                launching=launching,
                suspended=suspended,
                failed=failed,
                expiring_within_24h=expiring_24h,
                by_state=dict(sorted(by_state.items())),
                by_owner=dict(sorted(by_owner.items())),
            ),
            earliest,
        )

    # --------------------------------------------------------------------- vpn

    def _compute_vpn(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        effective_tenants: Sequence[str],
        res_to_instance: dict[str, str],
        now: datetime,
    ) -> tuple[VpnFigures, datetime | None]:
        raw: list[VpnSession] = []
        gateway_readable = True
        if is_admin:
            for t in effective_tenants:
                scoped = principal if principal.tenant == t else principal.evolve(tenant=t)
                rows = self._vpn_sessions.list_for(scoped)
                if any(not r.gateway_readable for r in rows):
                    gateway_readable = False
                raw.extend(rows)
        else:
            rows = self._vpn_sessions.list_for(principal)
            if any(not r.gateway_readable for r in rows):
                gateway_readable = False
            raw.extend(rows)

        boundaries: list[datetime] = []
        items: list[DashboardVpnSession] = []
        for s in raw:
            if s.expires_at > now:
                boundaries.append(s.expires_at)
            if s.connected and s.last_seen is not None:
                boundaries.append(s.last_seen + self._vpn_handshake_window)
            items.append(
                DashboardVpnSession(
                    id=s.id,
                    tenant=s.tenant,
                    user=s.user,
                    instance_id=res_to_instance.get(s.instance_id, s.instance_id),
                    reservation_id=s.instance_id,
                    connected=s.connected,
                    connected_since=s.connected_since,
                    last_seen=s.last_seen,
                    expires_at=s.expires_at,
                )
            )
        items.sort(key=lambda i: (i.tenant, i.user.lower(), i.id))
        connected = sum(1 for i in items if i.connected)
        earliest = min(boundaries) if boundaries else None
        return (
            VpnFigures(
                total=len(items),
                connected=connected,
                gateway_readable=gateway_readable,
                items=tuple(items[: self._config.vpn_items_limit]),
            ),
            earliest,
        )

    # ------------------------------------------------------------ active users

    def _compute_active_users(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        now: datetime,
    ) -> tuple[ActiveUsersFigures, set[str], bool, datetime | None]:
        window_seconds = self._config.active_users_window_seconds
        window_delta = timedelta(seconds=window_seconds)
        target_scope = scope_tenant if is_admin else principal.tenant
        seen_tenants: set[str] = set()
        all_users_listed = False
        raw_users: tuple[User, ...] = ()
        try:
            if is_admin and scope_tenant is None:
                all_users = self._identity.list_users(actor=principal.id, scope=None, limit=100_000)
                all_users_listed = True
                for u in all_users:
                    seen_tenants.update(u.tenants)
                cutoff = now - window_delta
                raw_users = tuple(
                    u
                    for u in all_users
                    if u.last_activity_at is not None and u.last_activity_at >= cutoff
                )
            else:
                raw_users = self._identity.active_users(
                    actor=principal.id, scope=target_scope, within_seconds=window_seconds
                )
        except PolicyDeniedError as exc:
            if exc.code not in ("scope_denied", "admin_required"):
                raise

        boundaries: list[datetime] = []
        items: list[ActiveUserItem] = []

        for user in raw_users:
            if user.status is not UserStatus.ACTIVE or user.last_activity_at is None:
                continue
            if not is_admin and user.platform_admin:
                continue
            if is_admin:
                seen_tenants.update(user.tenants)
            shown_tenants = (
                user.tenants
                if (is_admin and scope_tenant is None)
                else (target_scope or principal.tenant,)
            )
            boundaries.append(user.last_activity_at + window_delta)
            items.append(
                ActiveUserItem(
                    id=user.id,
                    login=user.login,
                    display_name=user.display_name,
                    tenants=shown_tenants,
                    last_activity_at=user.last_activity_at,
                    last_sign_in_at=user.last_sign_in_at,
                )
            )

        items.sort(key=lambda u: (-u.last_activity_at.timestamp(), u.login, u.id))
        earliest = min(boundaries) if boundaries else None
        return (
            ActiveUsersFigures(
                total=len(items),
                window_seconds=window_seconds,
                items=tuple(items[: self._config.active_users_limit]),
            ),
            seen_tenants,
            all_users_listed,
            earliest,
        )

    # ------------------------------------------------------------ integrations

    def _compute_integrations(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        effective_tenants: Sequence[str],
    ) -> IntegrationHealthRollup:
        by_id: dict[str, IntegrationSummary] = {}
        if is_admin:
            if scope_tenant is None:
                for row in self._integrations.list_for(principal):
                    by_id[row.subject.id] = row
                for t in effective_tenants:
                    if t == principal.tenant:
                        continue
                    scoped = principal.evolve(tenant=t)
                    for row in self._integrations.list_for(scoped):
                        by_id[row.subject.id] = row
            else:
                scoped = (
                    principal
                    if principal.tenant == scope_tenant
                    else principal.evolve(tenant=scope_tenant)
                )
                for row in self._integrations.list_for(scoped):
                    subj = row.subject
                    if subj.kind is IntegrationKind.CONNECTION and (
                        subj.tenant == scope_tenant or scope_tenant in subj.shared_with
                    ):
                        by_id[subj.id] = row
        else:
            for row in self._integrations.list_for(principal):
                by_id[row.subject.id] = row

        by_status: dict[str, int] = {s.value: 0 for s in HealthStatus}
        in_maintenance = 0
        items: list[DashboardIntegrationItem] = []

        for integration_id in sorted(by_id):
            row = by_id[integration_id]
            subj, health = row.subject, row.health
            by_status[health.status.value] = by_status.get(health.status.value, 0) + 1
            if health.maintenance:
                in_maintenance += 1
            shown_tenant = (
                subj.tenant
                if is_admin
                else (principal.tenant if subj.tenant == principal.tenant else None)
            )
            items.append(
                DashboardIntegrationItem(
                    id=subj.id,
                    kind=subj.kind.value,
                    name=subj.name,
                    connection_type=subj.connection_type,
                    tenant=shown_tenant,
                    scope=subj.scope,
                    status=health.status,
                    availability=health.availability,
                    reason=health.reason,
                    latency_ms=health.latency_ms,
                    last_checked_at=health.last_checked_at,
                    maintenance=health.maintenance,
                )
            )

        return IntegrationHealthRollup(
            total=len(items),
            healthy=by_status[HealthStatus.HEALTHY.value],
            degraded=by_status[HealthStatus.DEGRADED.value],
            down=by_status[HealthStatus.DOWN.value],
            unknown=by_status[HealthStatus.UNKNOWN.value],
            in_maintenance=in_maintenance,
            by_status=dict(sorted(by_status.items())),
            items=tuple(items),
        )

    # ------------------------------------------------------- capacity & quotas

    def _compute_capacity_and_quota(
        self,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        effective_tenants: Sequence[str],
        held_reservations: Sequence[ReservationRecord],
        now: datetime,
    ) -> CapacityQuotaRollup:
        by_tenant: dict[str, list[ReservationRecord]] = {t: [] for t in effective_tenants}
        for record in held_reservations:
            if record.tenant in by_tenant:
                by_tenant[record.tenant].append(record)

        instant = TimeWindow(start=now, end=now + timedelta(seconds=1))
        tenant_rows: list[TenantCapacityQuota] = []
        for t in sorted(by_tenant):
            mine = by_tenant[t]
            limit_raw = self._quotas.tenant_limit(t)
            limit = QuotaDimensions.from_quota(limit_raw) if limit_raw is not None else None
            if mine:
                span = TimeWindow(
                    start=min(r.occupancy.start for r in mine),
                    end=max(r.occupancy.end for r in mine),
                )
                usages = [(r.occupancy, r.reservation.quota) for r in mine]
                used_q = peak_usage(span, usages)
                now_q = peak_usage(instant, usages)
            else:
                used_q = QuotaRequest()
                now_q = QuotaRequest()
            used = QuotaDimensions.from_quota(used_q)
            active_now = QuotaDimensions.from_quota(now_q)
            remaining = limit.minus_clamped(used) if limit is not None else None
            tenant_rows.append(
                TenantCapacityQuota(
                    tenant=t,
                    held_reservations=len(mine),
                    limit=limit,
                    used=used,
                    active_now=active_now,
                    remaining=remaining,
                )
            )

        # Site-wide capacity totals include cross-tenant usage, so they are exposed only on the
        # unfiltered platform-administrator view (invariant 16 / criterion 2: no figure on a
        # tenant-scoped view counts another tenant).
        site_rows: list[SiteCapacitySummary] = []
        if is_admin and scope_tenant is None:
            for site in sorted(self._inventory.sites, key=lambda s: s.name):
                site_held = [r for r in held_reservations if r.site == site.name]
                if site_held:
                    span = TimeWindow(
                        start=min(r.occupancy.start for r in site_held),
                        end=max(r.occupancy.end for r in site_held),
                    )
                    peak = peak_usage(span, [(r.occupancy, r.reservation.quota) for r in site_held])
                else:
                    peak = QuotaRequest()
                cap = site.capacity
                site_rows.append(
                    SiteCapacitySummary(
                        site=site.name,
                        provider=site.provider.value,
                        capacity_vcpu=cap.vcpu,
                        capacity_memory_mb=cap.memory_mb,
                        capacity_storage_gb=cap.storage_gb,
                        used_vcpu=peak.vcpu,
                        used_memory_mb=peak.memory_mb,
                        used_storage_gb=peak.storage_gb,
                        free_vcpu=max(0, cap.vcpu - peak.vcpu),
                        free_memory_mb=max(0, cap.memory_mb - peak.memory_mb),
                        free_storage_gb=max(0, cap.storage_gb - peak.storage_gb),
                    )
                )

        return CapacityQuotaRollup(tenants=tuple(tenant_rows), sites=tuple(site_rows))

    # --------------------------------------------------------- recent activity

    def _compute_recent_activity(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        now: datetime,
    ) -> tuple[RecentActivityFigures, set[str]]:
        ctx = ResourceContext(tenant=principal.tenant, resource_type="audit")
        may_view = (
            is_admin or self._policy.authorize(principal, Action.AUDIT_VIEW, ctx, at=now).allowed
        )
        if not may_view:
            return RecentActivityFigures(may_view=False, total=0, items=()), set()

        seen_tenants: set[str] = set()
        limit = self._config.recent_activity_limit
        if is_admin and scope_tenant is None:
            with self._lock:
                buffered = list(self._recent_platform_activity)
                dash_count = self._dashboard_audit_count
                plat_relevant_count = self._platform_relevant_audit_count
                fully_seeded = self._fully_seeded_audit
            if self._audit_observed and (fully_seeded or len(buffered) >= limit):
                tail = buffered[-limit:][::-1]
                for r in buffered:
                    if r.event.tenant:
                        seen_tenants.add(r.event.tenant)
                total_relevant = (
                    plat_relevant_count
                    if fully_seeded
                    else max(len(tail), self._audit.count() - dash_count)
                )
            else:
                total_chain = self._audit.count()
                tail = []
                skipped_dash = 0
                max_scan = max(limit * 2 + 16, 64)
                for seq in range(total_chain, max(0, total_chain - max_scan), -1):
                    rec = self._audit.get(seq)
                    if rec.event.tenant:
                        seen_tenants.add(rec.event.tenant)
                    if rec.event.action.startswith("dashboard."):
                        skipped_dash += 1
                        continue
                    if len(tail) < limit:
                        tail.append(rec)
                total_relevant = max(len(tail), total_chain - max(dash_count, skipped_dash))
        else:
            target_tenant = scope_tenant if is_admin else principal.tenant
            assert target_tenant is not None
            with self._lock:
                t_buf = list(self._recent_tenant_activity.get(target_tenant, ()))
                t_count = self._tenant_relevant_audit_count.get(target_tenant, 0)
                fully_seeded = self._fully_seeded_audit
            if (
                self._audit_observed
                and fully_seeded
                and (len(t_buf) >= limit or t_count == len(t_buf))
            ):
                tail = t_buf[-limit:][::-1]
                total_relevant = t_count
            else:
                records = self._audit.query(tenant=target_tenant)
                relevant = [r for r in records if not r.event.action.startswith("dashboard.")]
                tail = relevant[-limit:][::-1]
                total_relevant = len(relevant)

        items = tuple(
            ActivityItem(
                sequence=r.sequence,
                id=r.event.id,
                timestamp=r.event.timestamp,
                actor=r.event.actor,
                action=r.event.action,
                subject_type=r.event.subject_type,
                subject_id=r.event.subject_id,
                tenant=r.event.tenant,
                outcome=r.event.outcome,
                correlation_id=r.event.correlation_id,
            )
            for r in tail
        )
        return (
            RecentActivityFigures(may_view=True, total=total_relevant, items=items),
            seen_tenants,
        )

    # ----------------------------------------------------------------- orphans

    def _compute_orphans(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        visible_instances: Sequence[InstanceSummary],
        now: datetime,
    ) -> OrphanedResourcesFigures:
        if is_admin and scope_tenant is None:
            snapshots = self._store.list_reconciliations(include_unscoped=True)
        else:
            target_tenant = scope_tenant if is_admin else principal.tenant
            snapshots = self._store.list_reconciliations(
                tenant=target_tenant, include_unscoped=False
            )

        if not is_admin:
            ctx = ResourceContext(tenant=principal.tenant, resource_type="range")
            tenant_wide_range_view = self._policy.authorize(
                principal, Action.RANGE_VIEW, ctx, at=now
            ).allowed
            if not tenant_wide_range_view:
                visible_reservations = {s.instance.reservation_id for s in visible_instances}
                visible_ranges = {
                    s.instance.range_id
                    for s in visible_instances
                    if s.instance.range_id is not None
                }
                snapshots = tuple(
                    snap
                    for snap in snapshots
                    if (snap.reservation_id in visible_reservations)
                    or (snap.range_id in visible_ranges)
                )

        last_at: datetime | None = None
        orphans_by_key: dict[tuple[str, str], OrphanedResourceItem] = {}
        for snap in snapshots:
            if last_at is None or snap.reconciled_at > last_at:
                last_at = snap.reconciled_at
            for item in snap.orphans:
                orphans_by_key[(item.site, item.resource_id)] = item

        ordered = sorted(
            orphans_by_key.values(),
            key=lambda o: (-o.reconciled_at.timestamp(), o.site, o.resource_id),
        )
        return OrphanedResourcesFigures(
            total=len(ordered),
            last_reconciled_at=last_at,
            items=tuple(ordered[: self._config.orphans_limit]),
        )

    # --------------------------------------------------------- virtualization

    @staticmethod
    def _resolve_widget_status(
        *,
        has_platforms: bool,
        has_data: bool,
        monitoring_enabled: bool,
        platforms: Sequence[VirtualizationPlatform],
        any_partial_snapshot: bool = False,
    ) -> VirtualizationWidgetStatus:
        if not has_platforms:
            return VirtualizationWidgetStatus.NO_PLATFORMS
        if platforms and all(not p.enabled for p in platforms):
            return VirtualizationWidgetStatus.MONITORING_OFF
        enabled_platforms = [p for p in platforms if p.enabled]
        has_degraded = any_partial_snapshot or any(
            p.status in _DEGRADED_PLATFORM_STATUSES for p in enabled_platforms
        )
        if not has_data:
            if has_degraded:
                return VirtualizationWidgetStatus.STALE
            if not monitoring_enabled:
                return VirtualizationWidgetStatus.MONITORING_OFF
            return VirtualizationWidgetStatus.NO_DATA
        if has_degraded:
            return VirtualizationWidgetStatus.STALE
        return VirtualizationWidgetStatus.OK

    def _compute_virtualization(
        self,
        principal: Principal,
        *,
        is_admin: bool,
        scope_tenant: str | None,
        include_inactive_vms: bool,
    ) -> tuple[VirtualizationCapacityFigures | None, ProvisionedVmsFigures, set[str]]:
        if self._virtualization is None:
            empty_cap = (
                VirtualizationCapacityFigures(
                    status=VirtualizationWidgetStatus.NO_PLATFORMS,
                    monitoring_enabled=False,
                    has_platforms=False,
                    has_data=False,
                    platforms=(),
                )
                if is_admin
                else None
            )
            empty_vms = ProvisionedVmsFigures(
                may_view=True,
                status=VirtualizationWidgetStatus.NO_PLATFORMS,
                monitoring_enabled=False,
                has_platforms=False,
                has_data=False,
            )
            return empty_cap, empty_vms, set()

        if not self._virtualization.can_view(principal):
            return (
                None,
                ProvisionedVmsFigures(
                    may_view=False,
                    status=VirtualizationWidgetStatus.NO_DATA,
                    monitoring_enabled=False,
                    has_platforms=False,
                    has_data=False,
                ),
                set(),
            )

        discovered_tenants: set[str] = set()
        if is_admin:
            overviews = self._virtualization.list_platform_overviews(principal, tenant=scope_tenant)
            pv = self._virtualization.provisioned_vms_summary(principal, tenant=scope_tenant)
            platforms = [ov.platform for ov in overviews]
            with self._lock:
                for p in platforms:
                    self._platform_visibility[p.id] = p
            for p in platforms:
                discovered_tenants.update(p.shared_with)
            for vm_item in pv.vms:
                if vm_item.tenant:
                    discovered_tenants.add(vm_item.tenant)
            any_partial = any(
                ov.snapshot_record is not None and ov.snapshot_record.partial for ov in overviews
            )
            cap_fig = self._build_capacity_figures(
                overviews, monitoring_enabled=pv.monitoring_enabled
            )
            vms_fig = self._build_provisioned_vms_figures(
                pv,
                platforms=platforms,
                any_partial=any_partial,
                is_admin=True,
                principal_tenant=principal.tenant,
                include_inactive_vms=include_inactive_vms,
            )
            return cap_fig, vms_fig, discovered_tenants

        pv = self._virtualization.provisioned_vms_summary(principal)
        visible_platforms: list[VirtualizationPlatform] = []
        if pv.has_platforms:
            try:
                all_platforms = self._virtualization.list_platforms(_SYSTEM_VIRT_READER)
                visible_platforms = [
                    p for p in all_platforms if p.shares_vms_with_tenant(principal.tenant)
                ]
            except CyberRangeError:
                with self._lock:
                    visible_platforms = [
                        p
                        for p in self._platform_visibility.values()
                        if p.shares_vms_with_tenant(principal.tenant)
                    ]
        vms_fig = self._build_provisioned_vms_figures(
            pv,
            platforms=visible_platforms,
            any_partial=False,
            is_admin=False,
            principal_tenant=principal.tenant,
            include_inactive_vms=include_inactive_vms,
        )
        return None, vms_fig, set()

    def _build_capacity_figures(
        self,
        overviews: Sequence[PlatformOverview],
        *,
        monitoring_enabled: bool,
    ) -> VirtualizationCapacityFigures:
        platforms = [ov.platform for ov in overviews]
        has_platforms = len(overviews) > 0
        has_data = any(ov.has_data for ov in overviews)
        any_partial = any(
            ov.snapshot_record is not None and ov.snapshot_record.partial for ov in overviews
        )
        status = self._resolve_widget_status(
            has_platforms=has_platforms,
            has_data=has_data,
            monitoring_enabled=monitoring_enabled,
            platforms=platforms,
            any_partial_snapshot=any_partial,
        )
        entries: list[DashboardPlatformCapacityItem] = []
        for ov in overviews:
            p = ov.platform
            if not ov.has_data or ov.snapshot_record is None:
                entries.append(
                    DashboardPlatformCapacityItem(
                        platform_id=p.id,
                        name=p.name,
                        kind=p.kind.value,
                        simulated=p.simulated,
                        enabled=p.enabled,
                        status=p.status.value,
                        has_data=False,
                        linked_site=p.linked_site,
                        last_poll_at=p.last_poll_at,
                        last_good_poll_at=p.last_good_poll_at,
                        last_error_code=p.last_error_code,
                    )
                )
                continue

            host_rows = tuple(
                DashboardHostCapacityItem(
                    name=h.name,
                    cluster=h.cluster,
                    state=(
                        "maintenance"
                        if (h.maintenance_mode and h.connection_state.value == "connected")
                        else h.connection_state.value
                    ),
                    connection_state=h.connection_state.value,
                    power_state=h.power_state.value,
                    maintenance_mode=h.maintenance_mode,
                    physical_cores=h.physical_cores,
                    cpu_usage_percent=h.cpu_usage_percent,
                    memory_usage_percent=h.memory_usage_percent,
                    memory_total_mb=h.memory_total_mb,
                    memory_used_mb=h.memory_used_mb,
                    running_vms=h.running_vms,
                    total_vms=h.total_vms,
                    uptime_seconds=h.uptime_seconds,
                )
                for h in ov.snapshot_record.snapshot.hosts
            )
            reserved_cpu_mhz = (
                max(0, round((ov.reserved_vcpu * ov.cpu_capacity_mhz) / ov.physical_cores))
                if (ov.physical_cores > 0 and ov.cpu_capacity_mhz > 0)
                else 0
            )
            reserved_storage_bytes = ov.reserved_storage_gb * (1024**3)
            entries.append(
                DashboardPlatformCapacityItem(
                    platform_id=p.id,
                    name=p.name,
                    kind=p.kind.value,
                    simulated=p.simulated,
                    enabled=p.enabled,
                    status=p.status.value,
                    has_data=True,
                    linked_site=p.linked_site,
                    last_poll_at=p.last_poll_at,
                    last_good_poll_at=p.last_good_poll_at,
                    last_error_code=p.last_error_code,
                    hosts_connected=ov.connected_host_count,
                    hosts_total=ov.host_count,
                    physical_cores=ov.physical_cores,
                    vms_running=ov.running_vms,
                    vms_total=ov.total_vms,
                    cpu_used_mhz=ov.cpu_used_mhz,
                    cpu_capacity_mhz=ov.cpu_capacity_mhz,
                    cpu_usage_percent=ov.cpu_usage_percent,
                    memory_used_mb=ov.memory_used_mb,
                    memory_capacity_mb=ov.memory_capacity_mb,
                    memory_usage_percent=ov.memory_usage_percent,
                    storage_used_bytes=ov.storage_used_bytes,
                    storage_capacity_bytes=ov.storage_capacity_bytes,
                    storage_free_bytes=ov.storage_free_bytes,
                    storage_used_percent=ov.storage_used_percent,
                    reserved_vcpu=ov.reserved_vcpu,
                    reserved_cpu_mhz=reserved_cpu_mhz,
                    reserved_memory_mb=ov.reserved_memory_mb,
                    reserved_storage_gb=ov.reserved_storage_gb,
                    reserved_storage_bytes=reserved_storage_bytes,
                    hosts=host_rows,
                )
            )
        return VirtualizationCapacityFigures(
            status=status,
            monitoring_enabled=monitoring_enabled,
            has_platforms=has_platforms,
            has_data=has_data,
            platforms=tuple(entries),
        )

    def _build_provisioned_vms_figures(
        self,
        pv: ProvisionedVmsQueryResult,
        *,
        platforms: Sequence[VirtualizationPlatform],
        any_partial: bool,
        is_admin: bool,
        principal_tenant: str,
        include_inactive_vms: bool,
    ) -> ProvisionedVmsFigures:
        status = self._resolve_widget_status(
            has_platforms=pv.has_platforms,
            has_data=pv.has_data,
            monitoring_enabled=pv.monitoring_enabled,
            platforms=platforms,
            any_partial_snapshot=any_partial,
        )
        if not pv.has_data:
            return ProvisionedVmsFigures(
                may_view=True,
                status=status,
                monitoring_enabled=pv.monitoring_enabled,
                has_platforms=pv.has_platforms,
                has_data=False,
            )

        by_power = dict(pv.counts_by_power_state)
        running_cnt = by_power.get("powered_on", pv.running_count)
        powered_off_cnt = by_power.get("powered_off", 0)
        suspended_cnt = by_power.get("suspended", 0)
        total_cnt = len(pv.vms)

        source_vms = (
            pv.vms
            if include_inactive_vms
            else tuple(v for v in pv.vms if v.vm.power_state.value == "powered_on")
        )
        limited = source_vms[: self._config.provisioned_vms_limit]
        rows = tuple(
            DashboardProvisionedVmItem(
                moid=item.vm.moid,
                name=item.vm.name,
                power_state=item.vm.power_state.value,
                instance_id=item.instance_id,  # type: ignore[arg-type]
                instance_title=item.instance_title or str(item.instance_id),
                tenant=(
                    item.tenant
                    if is_admin
                    else (principal_tenant if item.tenant == principal_tenant else None)
                ),
                platform_id=item.platform_id,
                platform_name=item.platform_name,
                platform_kind=item.platform_kind.value,
                simulated=item.platform_simulated,
                folder_path=item.vm.folder_path,
                vcpu=item.vm.vcpu,
                memory_mb=item.vm.memory_mb,
                storage_used_bytes=item.vm.storage_used_bytes,
                storage_provisioned_bytes=item.vm.storage_provisioned_bytes,
                running_seconds=item.vm.running_seconds,
                powered_on_since=item.vm.powered_on_since,
            )
            for item in limited
            if item.managed and item.instance_id is not None
        )
        return ProvisionedVmsFigures(
            may_view=True,
            status=status,
            monitoring_enabled=pv.monitoring_enabled,
            has_platforms=pv.has_platforms,
            has_data=True,
            running=running_cnt,
            powered_off=powered_off_cnt,
            suspended=suspended_cnt,
            total=total_cnt,
            counts_by_power_state=dict(sorted(by_power.items())),
            running_vcpu=pv.running_vcpu,
            running_memory_mb=pv.running_memory_mb,
            running_storage_used_bytes=pv.running_storage_used_bytes,
            running_storage_provisioned_bytes=pv.running_storage_provisioned_bytes,
            items=rows,
        )

    # ================================================================== stream

    def events(
        self,
        principal: Principal,
        *,
        tenant: str | None = None,
        after: int = 0,
        limit: int = 200,
    ) -> tuple[DashboardEvent, ...]:
        """Dashboard stream updates after ``after`` visible to ``principal``, coalesced per
        composite operation and strictly tenant- and permission-scoped."""
        is_admin, scope_tenant = self._resolve_scope(principal, tenant)
        self._sync_unobserved_audit()

        bounded_limit = min(max(1, limit), self._config.max_stream_events)
        raw = self._store.events(after=max(0, after), limit=self._config.max_stream_events)
        if not raw:
            return ()

        visible = self._filter_events(principal, raw, is_admin=is_admin, scope_tenant=scope_tenant)
        coalesced = _coalesce_events(visible)
        return tuple(coalesced[:bounded_limit])

    def _filter_events(
        self,
        principal: Principal,
        events: Sequence[DashboardEvent],
        *,
        is_admin: bool,
        scope_tenant: str | None,
    ) -> list[DashboardEvent]:
        if is_admin and scope_tenant is None:
            return list(events)
        target_tenant = scope_tenant if is_admin else principal.tenant
        assert target_tenant is not None

        visible_integration_ids: set[str] | None = None
        visible_platform_ids: set[str] | None = None

        def _integration_ids_for_target() -> set[str]:
            nonlocal visible_integration_ids
            if visible_integration_ids is None:
                if is_admin:
                    scoped_p = (
                        principal
                        if principal.tenant == target_tenant
                        else principal.evolve(tenant=target_tenant)
                    )
                    visible_integration_ids = {
                        r.subject.id
                        for r in self._integrations.list_for(scoped_p)
                        if r.subject.kind is IntegrationKind.CONNECTION
                        and (
                            r.subject.tenant == target_tenant
                            or target_tenant in r.subject.shared_with
                        )
                    }
                else:
                    visible_integration_ids = {
                        r.subject.id for r in self._integrations.list_for(principal)
                    }
            return visible_integration_ids

        def _virt_platform_ids_for_target() -> set[str]:
            nonlocal visible_platform_ids
            if visible_platform_ids is None:
                if self._virtualization is None or not self._virtualization.can_view(principal):
                    visible_platform_ids = set()
                else:
                    try:
                        all_p = self._virtualization.list_platforms(_SYSTEM_VIRT_READER)
                        visible_platform_ids = {
                            p.id for p in all_p if p.shares_vms_with_tenant(target_tenant)
                        }
                    except CyberRangeError:
                        with self._lock:
                            visible_platform_ids = {
                                p.id
                                for p in self._platform_visibility.values()
                                if p.shares_vms_with_tenant(target_tenant)
                            }
            return visible_platform_ids

        scoped = [
            e
            for e in events
            if e.tenant == target_tenant
            or (
                e.kind == "integration"
                and e.tenant is None
                and e.subject_id in _integration_ids_for_target()
            )
            or (
                e.kind == "virtualization"
                and e.tenant is None
                and (is_admin or e.subject_id in _virt_platform_ids_for_target())
            )
        ]
        if is_admin or not scoped:
            return scoped

        now = self._clock.now()
        can_topology = self._policy.authorize(
            principal,
            Action.TOPOLOGY_VIEW,
            ResourceContext(tenant=principal.tenant, resource_type="scenario"),
            at=now,
        ).allowed
        can_vpn = self._vpn_sessions.can_view(principal)
        visible_instance_ids: set[str] | None = None
        visible_scenario_ids: set[str] | None = None

        kept: list[DashboardEvent] = []
        for event in scoped:
            if event.kind == "instance":
                if visible_instance_ids is None:
                    visible_instance_ids = {
                        s.instance.id
                        for s in self._instances.list_visible(
                            principal, self._policy, tenant=principal.tenant
                        )
                    }
                if event.subject_id not in visible_instance_ids:
                    continue
            elif event.kind == "scenario":
                if not can_topology:
                    continue
                if event.action != "scenario.delete":
                    if visible_scenario_ids is None:
                        visible_scenario_ids = {
                            e.scenario.id
                            for e in self._scenarios.list(
                                Caller.of(principal), include_archived=True
                            )
                        }
                    if event.subject_id not in visible_scenario_ids:
                        continue
            elif (event.kind == "vpn" and not can_vpn) or (
                event.kind == "integration"
                and event.subject_id not in _integration_ids_for_target()
            ):
                continue
            kept.append(event)
        return kept
