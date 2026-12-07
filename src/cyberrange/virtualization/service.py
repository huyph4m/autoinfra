"""Virtualization platform registry, setup operations, and visibility-scoped query service (T75).

Implements amendment A4.3 and A4.4, decisions D20(a), D21, D22, D23, and safety invariants
1, 2, 8, 13, 15, and 16:

* **Two sources**: configured inventory sites are surfaced automatically (``mock`` sites as
  ``kind="simulated"``, ``esxi`` sites as ``kind="vcenter"`` sharing the site's vSphere client);
  monitor-only vCenters are registered from ``vcenter`` connections with connection probing.
* **Explicit real-vCenter opt-in (D20(a))**: a monitor-only platform configured for a real
  vCenter (``simulated=False``) stays ``not_opted_in`` and is never probed or polled unless
  ``real_vcenter_opted_in=True`` is explicitly set by a platform administrator. It never falls
  back to fake or simulated data (invariant 2).
* **Read-only monitoring**: holds only :class:`MonitorReaderRegistry`; zero methods mutate any
  monitored hypervisor.
* **Strict visibility (A4.4, invariant 16)**:
  - Platform administrators see platforms, snapshots, clusters, ESXi hosts, datastores,
    provisioned VMs, and unmanaged VMs, with optional ``platform_id`` and ``tenant`` filters.
  - Tenant users holding ``virtualization.view`` see **only** provisioned VMs belonging to their
    own tenant's instances on platforms visible to their tenant — zero platform, cluster, host,
    or datastore figures, zero unmanaged VMs, and zero counts outside their tenant.
"""

from __future__ import annotations

import contextlib
import logging
import re
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from cyberrange.connections import (
    ConnectionScope,
    ConnectionService,
    ConnectionUsage,
    SecretUnresolvedError,
)
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    HealthStatus,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    NotFoundError,
    PlatformRole,
    Principal,
    SecretRef,
    TimeWindow,
)
from cyberrange.instances import ARCHIVED, InstanceService, InstanceSummary
from cyberrange.inventory import (
    Inventory,
    ProviderKind,
    ReservationRecord,
    ReservationService,
    ReservationState,
    peak_usage,
)
from cyberrange.platform_settings.live import LiveSettingsProvider
from cyberrange.policy import NoCustomRoles, PolicyEngine, RoleResolver, role_permissions
from cyberrange.policy.catalog import (
    VIRTUALIZATION_MANAGE,
    VIRTUALIZATION_VIEW,
    range_role_permissions,
)
from cyberrange.providers.esxi import (
    DEFAULT_MONITOR_TIMEOUT_SECONDS,
    FakeVSphereMonitorReader,
    HostConnectionState,
    MonitorVm,
    PyVmomiMonitorReader,
    VmPowerState,
    VSphereCredentials,
    VSphereMonitorReader,
    compute_percent,
    validate_monitor_endpoint,
)
from cyberrange.scenarios import Caller, ScenarioService
from cyberrange.virtualization.errors import (
    InventoryPlatformUndeletableError,
    PlatformDisabledError,
    PlatformNotFoundError,
    PlatformProbeFailedError,
    PollInProgressError,
    RealVCenterOptInRequiredError,
    UnsupportedPlatformKindError,
    VirtualizationPermissionError,
    VirtualizationScopeError,
)
from cyberrange.virtualization.models import (
    AVAILABLE_PLATFORM_TYPES,
    DEFAULT_POLL_INTERVAL_SECONDS,
    MAX_POLL_INTERVAL_SECONDS,
    MIN_POLL_INTERVAL_SECONDS,
    STALE_MISSED_POLLS_THRESHOLD,
    EnrichedVm,
    MetricGroups,
    PlatformKind,
    PlatformOverview,
    PlatformProbeOutcome,
    PlatformSnapshotRecord,
    PlatformSource,
    PlatformStatus,
    PlatformTypeDescriptor,
    PlatformVisibility,
    PollCompletedEvent,
    ProvisionedVmsQueryResult,
    VirtualizationPlatform,
)
from cyberrange.virtualization.readers import (
    MockSiteMonitorReader,
    MonitorReaderRegistry,
    classify_monitor_error,
)
from cyberrange.virtualization.store import (
    PlatformSnapshotStore,
    VirtualizationPlatformStore,
)

LOG = logging.getLogger("cyberrange.virtualization")

SUBJECT_TYPE = "virtualization_platform"
_PLATFORM_ID_RE = re.compile(r"^vpl_[A-Za-z0-9]{1,64}$")
_TENANT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

PollCallback = Callable[[PollCompletedEvent], None]
DeleteCallback = Callable[[str], None]


@runtime_checkable
class VirtualizationPermissions(Protocol):
    def holds(self, principal: Principal, permission: str) -> bool: ...


class CatalogVirtualizationPermissions:
    """Evaluates ``virtualization.view`` and ``virtualization.manage`` from the catalog."""

    def __init__(self, resolver: RoleResolver | None = None) -> None:
        self._resolver: RoleResolver = resolver or NoCustomRoles()

    def holds(self, principal: Principal, permission: str) -> bool:
        if permission in range_role_permissions(principal.roles):
            return True
        held = role_permissions(principal.roles, tenant=principal.tenant, resolver=self._resolver)
        return any(permission in perms for perms in held.values())


@dataclass(frozen=True)
class _InstanceOwnerInfo:
    instance_id: str
    instance_title: str
    instance_state: str
    tenant: str
    owner: str
    scenario_id: str
    scenario_title: str


class VirtualizationService:
    """Registry, setup operations, read-only polling, and A4.4 query interface (task T75)."""

    def __init__(
        self,
        *,
        store: VirtualizationPlatformStore,
        snapshots: PlatformSnapshotStore,
        readers: MonitorReaderRegistry,
        connections: ConnectionService,
        inventory: Inventory,
        reservations: ReservationService,
        instances: InstanceService,
        scenarios: ScenarioService,
        policy: PolicyEngine,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        permissions: VirtualizationPermissions | None = None,
        live_settings: LiveSettingsProvider | None = None,
    ) -> None:
        self.store = store
        self.snapshots = snapshots
        self.readers = readers
        self.connections = connections
        self.inventory = inventory
        self.reservations = reservations
        self.instances = instances
        self.scenarios = scenarios
        self.policy = policy
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.permissions: VirtualizationPermissions = (
            permissions or CatalogVirtualizationPermissions()
        )
        self._live_settings = live_settings

        self._lock = threading.RLock()
        self._platform_locks: dict[str, threading.Lock] = {}
        self._next_sub_id = 1
        self._poll_subscribers: dict[int, PollCallback] = {}
        self._delete_subscribers: dict[int, DeleteCallback] = {}

        self._sync_inventory_sites()

    # ======================================================= live settings view

    def monitoring_enabled(self) -> bool:
        if self._live_settings is not None:
            return bool(self._live_settings.virtualization_monitor_enabled())
        return False

    def default_poll_seconds(self) -> int:
        if self._live_settings is not None:
            val = int(self._live_settings.virtualization_poll_seconds())
            return min(MAX_POLL_INTERVAL_SECONDS, max(MIN_POLL_INTERVAL_SECONDS, val))
        return DEFAULT_POLL_INTERVAL_SECONDS

    def poll_timeout_seconds(self) -> float:
        if self._live_settings is not None:
            return float(self._live_settings.virtualization_poll_timeout_seconds())
        return DEFAULT_MONITOR_TIMEOUT_SECONDS

    def effective_platform(self, platform: VirtualizationPlatform) -> VirtualizationPlatform:
        """Apply live ``virtualization_poll_seconds`` when no per-platform override is set."""
        if not platform.uses_default_interval:
            return platform
        live_interval = self.default_poll_seconds()
        if platform.polling_interval_seconds == live_interval:
            return platform
        return platform.evolve(polling_interval_seconds=live_interval)

    # ================================================ subscription hooks (T76/T77)

    def subscribe_polls(self, callback: PollCallback) -> Callable[[], None]:
        """Subscribe ``callback`` to every completed poll (success or failure).

        Returns an idempotent ``unsubscribe()`` callable. Used by T76 (utilization history and
        ``/virtualization/stream``) and T77 (Operations Dashboard cache invalidation and stream).
        """
        with self._lock:
            sub_id = self._next_sub_id
            self._next_sub_id += 1
            self._poll_subscribers[sub_id] = callback

        def unsubscribe() -> None:
            with self._lock:
                self._poll_subscribers.pop(sub_id, None)

        return unsubscribe

    def subscribe_delete(self, callback: DeleteCallback) -> Callable[[], None]:
        """Subscribe ``callback(platform_id)`` when a platform is deleted (T76 history purge)."""
        with self._lock:
            sub_id = self._next_sub_id
            self._next_sub_id += 1
            self._delete_subscribers[sub_id] = callback

        def unsubscribe() -> None:
            with self._lock:
                self._delete_subscribers.pop(sub_id, None)

        return unsubscribe

    def _notify_poll(self, event: PollCompletedEvent) -> None:
        with self._lock:
            callbacks = [self._poll_subscribers[k] for k in sorted(self._poll_subscribers)]
        for cb in callbacks:
            try:
                cb(event)
            except Exception as exc:
                LOG.warning("virtualization poll subscriber failed (%s)", type(exc).__name__)

    def _notify_delete(self, platform_id: str) -> None:
        with self._lock:
            callbacks = [self._delete_subscribers[k] for k in sorted(self._delete_subscribers)]
        for cb in callbacks:
            try:
                cb(platform_id)
            except Exception as exc:
                LOG.warning("virtualization delete subscriber failed (%s)", type(exc).__name__)

    # =========================================== inventory-site zero-setup sync

    def _sync_inventory_sites(self) -> None:
        """Ensure every configured inventory site has a corresponding platform record (T75 c1)."""
        now = self.clock.now()
        default_interval = self.default_poll_seconds()
        for site in self.inventory.sites:
            if site.provider is ProviderKind.MOCK:
                kind = PlatformKind.SIMULATED
                simulated = True
                opted_in = False
                endpoint = f"{site.name}.mock.internal"
            else:
                assert site.esxi is not None
                kind = PlatformKind.VCENTER
                simulated = self.readers.is_site_simulated(site.name)
                opted_in = not simulated
                endpoint = str(site.esxi.vcenter.endpoint)

            existing = self.store.find_by_inventory_site(site.name)
            if existing is None:
                created = VirtualizationPlatform(
                    id=self.ids.new_id(IdPrefix.VIRTUALIZATION_PLATFORM),
                    name=site.name,
                    kind=kind,
                    source=PlatformSource.INVENTORY_SITE,
                    connection_id=None,
                    linked_site=site.name,
                    endpoint=endpoint,
                    visibility=PlatformVisibility.ALL_TENANTS,
                    shared_with=(),
                    polling_interval_seconds=default_interval,
                    uses_default_interval=True,
                    metric_groups=MetricGroups(),
                    enabled=True,
                    real_vcenter_opted_in=opted_in,
                    simulated=simulated,
                    status=PlatformStatus.NO_DATA,
                    created_at=now,
                    updated_at=now,
                )
                self.store.add(created)
            elif (
                existing.endpoint != endpoint
                or existing.simulated != simulated
                or existing.real_vcenter_opted_in != opted_in
            ):
                updated = existing.evolve(
                    endpoint=endpoint,
                    simulated=simulated,
                    real_vcenter_opted_in=opted_in,
                    revision=existing.revision + 1,
                    updated_at=now,
                )
                self.store.update(updated, expected_revision=existing.revision)

    # ===================================================== authorization & audit

    @staticmethod
    def is_platform_admin(principal: Principal) -> bool:
        return PlatformRole.PLATFORM_ADMIN.value in principal.roles

    def can_manage(self, principal: Principal) -> bool:
        return self.is_platform_admin(principal) and self.permissions.holds(
            principal, VIRTUALIZATION_MANAGE
        )

    def can_view(self, principal: Principal) -> bool:
        return self.can_manage(principal) or self.permissions.holds(principal, VIRTUALIZATION_VIEW)

    def require_view(self, principal: Principal) -> None:
        if self.can_view(principal):
            return
        self._emit(
            principal,
            "virtualization.access_denied",
            "-",
            AuditOutcome.DENIED,
            {"permission": VIRTUALIZATION_VIEW},
        )
        raise VirtualizationPermissionError(
            f"the {VIRTUALIZATION_VIEW} permission is required",
            details={
                "permission": VIRTUALIZATION_VIEW,
                "rule_ids": [f"permission.{VIRTUALIZATION_VIEW}"],
            },
        )

    def require_manage(self, principal: Principal, *, subject: str = "-") -> None:
        if self.can_manage(principal):
            return
        safe_subject = subject if _PLATFORM_ID_RE.match(subject) else "-"
        self._emit(
            principal,
            "virtualization.access_denied",
            safe_subject,
            AuditOutcome.DENIED,
            {"permission": VIRTUALIZATION_MANAGE},
        )
        raise VirtualizationPermissionError(
            f"the {VIRTUALIZATION_MANAGE} permission is required",
            details={
                "permission": VIRTUALIZATION_MANAGE,
                "rule_ids": [f"permission.{VIRTUALIZATION_MANAGE}"],
            },
        )

    def resolve_scope(
        self, principal: Principal, *, tenant: str | None = None
    ) -> tuple[bool, str | None]:
        """Validate ``virtualization.view`` and return ``(is_platform_admin, scope_tenant)``.

        Non-platform-administrators are confined to ``principal.tenant``; passing any other
        ``tenant`` is audited and rejected with 403 ``tenant_scope_violation`` (invariant 16).
        """
        self.require_view(principal)
        is_admin = self.is_platform_admin(principal)
        if not is_admin:
            if tenant is not None and tenant != principal.tenant:
                self._emit(
                    principal,
                    "virtualization.access_denied",
                    "-",
                    AuditOutcome.DENIED,
                    {"reason": "tenant_scope_violation"},
                )
                raise VirtualizationScopeError(
                    "only platform administrators may view another tenant's virtualization data",
                    details={"rule_ids": [f"permission.{VIRTUALIZATION_VIEW}"]},
                )
            return False, principal.tenant
        if tenant is not None:
            if not _TENANT_NAME_RE.fullmatch(tenant):
                raise DomainValidationError(
                    "invalid tenant filter identifier",
                    code="invalid_tenant",
                )
            return True, tenant
        return True, None

    def _emit(
        self,
        principal: Principal,
        action: str,
        subject_id: str,
        outcome: AuditOutcome,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        self.audit.emit(
            AuditEvent.new(
                clock=self.clock,
                ids=self.ids,
                actor=principal.id,
                action=action,
                subject_type=SUBJECT_TYPE,
                subject_id=subject_id,
                tenant=principal.tenant,
                correlation_id=self.ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    def _stored_platform(self, platform_id: str) -> VirtualizationPlatform:
        if not _PLATFORM_ID_RE.fullmatch(platform_id):
            raise PlatformNotFoundError("virtualization platform not found", details={})
        return self.store.get(platform_id)

    def _lock_for(self, platform_id: str) -> threading.Lock:
        with self._lock:
            lock = self._platform_locks.get(platform_id)
            if lock is None:
                lock = threading.Lock()
                self._platform_locks[platform_id] = lock
            return lock

    # ======================================================= connection usages

    def connection_usages(self, connection_id: str) -> Iterable[ConnectionUsage]:
        """``UsageIndex`` provider so ``ConnectionService`` blocks deleting an in-use connection."""
        found: list[ConnectionUsage] = []
        for platform in self.store.list_all():
            if platform.connection_id == connection_id:
                found.append(
                    ConnectionUsage(
                        kind="virtualization_platform",
                        id=platform.id,
                        name=platform.name,
                        tenant=None,
                    )
                )
        return found

    # ============================================================== setup & CRUD

    def platform_types(self, principal: Principal) -> tuple[PlatformTypeDescriptor, ...]:
        """Return available virtualization platform types (decision D22)."""
        self.require_view(principal)
        return AVAILABLE_PLATFORM_TYPES

    def _resolve_simulated_flag(self, requested: bool | None) -> bool:
        if self.readers.default_mode == "real":
            # Never allow simulated data when the service runs in real vCenter mode (invariant 2).
            return False
        return True if requested is None else bool(requested)

    def _validate_linked_site(self, linked_site: str | None) -> str | None:
        if linked_site is None:
            return None
        cleaned = linked_site.strip()
        if not cleaned:
            return None
        try:
            self.inventory.site(cleaned)
        except NotFoundError:
            raise DomainValidationError(
                "linked_site does not name a configured inventory site",
                code="unknown_linked_site",
                details={"linked_site": cleaned[:80]},
            ) from None
        return cleaned

    def probe_candidate(
        self,
        principal: Principal,
        *,
        kind: PlatformKind = PlatformKind.VCENTER,
        connection_id: str | None = None,
        endpoint: str | None = None,
        credential_ref: str | None = None,
        username: str | None = None,
        tls_verify: bool = True,
        ca_ref: str | None = None,
        real_vcenter_opted_in: bool = False,
        simulated: bool | None = None,
        timeout_seconds: float | None = None,
    ) -> PlatformProbeOutcome:
        """Stateless read-only probe for wizard Step 2 before creating a connection or platform."""
        self.require_manage(principal)
        if kind is not PlatformKind.VCENTER:
            raise UnsupportedPlatformKindError(
                "only 'vcenter' platforms can be probed through the setup API",
                details={"kind": kind.value},
            )
        is_simulated = self._resolve_simulated_flag(simulated)
        budget = (
            float(timeout_seconds) if timeout_seconds is not None else self.poll_timeout_seconds()
        )

        if connection_id is not None:
            conn, _ = self.connections.get(principal, connection_id)
            if conn.connection_type != "vcenter":
                raise DomainValidationError(
                    "virtualization platform requires a connection of type 'vcenter'",
                    code="invalid_platform_connection_type",
                    details={"connection_type": conn.connection_type},
                )
            outcome = self._probe_connection(
                conn.id,
                simulated=is_simulated,
                real_vcenter_opted_in=real_vcenter_opted_in,
                timeout_seconds=budget,
            )
            self._emit(
                principal,
                "virtualization.platform.probe",
                conn.id,
                AuditOutcome.SUCCESS if outcome.ok else AuditOutcome.FAILURE,
                {
                    "status": outcome.status.value,
                    "reason": outcome.reason,
                    "simulated": is_simulated,
                },
            )
            return outcome

        if not endpoint:
            raise DomainValidationError(
                "endpoint or connection_id is required to probe a vCenter",
                code="missing_endpoint",
            )
        checked_endpoint = validate_monitor_endpoint(endpoint)
        if not credential_ref:
            raise DomainValidationError(
                "credential_ref is required to probe a vCenter",
                code="credential_required",
            )
        parsed_ref = SecretRef.parse({"ref": credential_ref})
        parsed_ca = SecretRef.parse({"ref": ca_ref}) if ca_ref else None

        started = self.clock.now()
        if not is_simulated and not real_vcenter_opted_in:
            outcome = PlatformProbeOutcome(
                ok=False,
                status=HealthStatus.DOWN,
                reason="real_vcenter_not_opted_in",
                latency_ms=0,
                simulated=False,
                observed_at=started,
            )
            self._emit(
                principal,
                "virtualization.platform.probe",
                "-",
                AuditOutcome.FAILURE,
                {"endpoint": checked_endpoint, "reason": outcome.reason, "simulated": False},
            )
            return outcome

        reader: VSphereMonitorReader | None = None
        owns_session = False
        try:
            # Verify platform-scope namespace & secret resolution without keeping secret material.
            self.connections._check_namespace(ConnectionScope.PLATFORM, None, parsed_ref)
            pwd = self.connections.secrets.resolve(parsed_ref, 1)
            del pwd
            if parsed_ca is not None and tls_verify:
                self.connections._check_namespace(ConnectionScope.PLATFORM, None, parsed_ca)
                ca_val = self.connections.secrets.resolve(parsed_ca, 1)
                del ca_val

            if is_simulated:
                reader = self.readers.fake_reader_for(checked_endpoint)
            else:
                user_str = (username or "").strip()
                if not user_str:
                    raise SecretUnresolvedError(
                        "username is required to probe a real vCenter",
                        code="credential_unresolved",
                    )
                secrets = self.connections.secrets

                def creds_fn() -> VSphereCredentials:
                    return VSphereCredentials(
                        username=user_str,
                        password=secrets.resolve(parsed_ref, 1),
                    )

                ca_fn: Callable[[], str] | None = None
                if parsed_ca is not None and tls_verify:

                    def ca_fn(_ca: SecretRef = parsed_ca) -> str:
                        return secrets.resolve(_ca, 1)

                reader = PyVmomiMonitorReader(
                    endpoint=checked_endpoint,
                    credentials=creds_fn,
                    verify_tls=tls_verify,
                    ca_pem=ca_fn,
                    clock=self.clock,
                    default_timeout_seconds=budget,
                )
                owns_session = True

            about = reader.connect()
            finished = self.clock.now()
            latency_ms = max(0, int((finished - started).total_seconds() * 1000))
            outcome = PlatformProbeOutcome(
                ok=True,
                status=HealthStatus.HEALTHY if tls_verify else HealthStatus.DEGRADED,
                reason="ok" if tls_verify else "tls_verification_disabled",
                latency_ms=latency_ms,
                product_version=about.version,
                api_type=about.api_type,
                simulated=is_simulated,
                observed_at=finished,
            )
        except Exception as exc:
            finished = self.clock.now()
            latency_ms = max(0, int((finished - started).total_seconds() * 1000))
            outcome = PlatformProbeOutcome(
                ok=False,
                status=HealthStatus.DOWN,
                reason=classify_monitor_error(exc),
                latency_ms=latency_ms,
                simulated=is_simulated,
                observed_at=finished,
            )
        finally:
            if owns_session and isinstance(reader, PyVmomiMonitorReader):
                reader.disconnect()

        self._emit(
            principal,
            "virtualization.platform.probe",
            "-",
            AuditOutcome.SUCCESS if outcome.ok else AuditOutcome.FAILURE,
            {
                "endpoint": checked_endpoint,
                "status": outcome.status.value,
                "reason": outcome.reason,
                "simulated": is_simulated,
            },
        )
        return outcome

    def _probe_connection(
        self,
        connection_id: str,
        *,
        simulated: bool,
        real_vcenter_opted_in: bool,
        timeout_seconds: float | None = None,
    ) -> PlatformProbeOutcome:
        started = self.clock.now()
        budget = (
            float(timeout_seconds) if timeout_seconds is not None else self.poll_timeout_seconds()
        )
        if not simulated and not real_vcenter_opted_in:
            return PlatformProbeOutcome(
                ok=False,
                status=HealthStatus.DOWN,
                reason="real_vcenter_not_opted_in",
                latency_ms=0,
                simulated=False,
                observed_at=started,
            )
        reader: VSphereMonitorReader | None = None
        owns_session = False
        try:
            reader, tls_verify, owns_session = self.readers.build_connection_reader(
                connection_id=connection_id,
                simulated=simulated,
                real_vcenter_opted_in=real_vcenter_opted_in,
                timeout_seconds=budget,
            )
            if not simulated and isinstance(
                reader, (FakeVSphereMonitorReader, MockSiteMonitorReader)
            ):
                raise InvariantViolationError(
                    "real vCenter platform cannot fall back to a simulated reader",
                    code="simulated_fallback_forbidden",
                )
            about = reader.connect()
            finished = self.clock.now()
            latency_ms = max(0, int((finished - started).total_seconds() * 1000))
            return PlatformProbeOutcome(
                ok=True,
                status=HealthStatus.HEALTHY if tls_verify else HealthStatus.DEGRADED,
                reason="ok" if tls_verify else "tls_verification_disabled",
                latency_ms=latency_ms,
                product_version=about.version,
                api_type=about.api_type,
                simulated=simulated,
                observed_at=finished,
            )
        except InvariantViolationError:
            raise
        except Exception as exc:
            finished = self.clock.now()
            latency_ms = max(0, int((finished - started).total_seconds() * 1000))
            return PlatformProbeOutcome(
                ok=False,
                status=HealthStatus.DOWN,
                reason=classify_monitor_error(exc),
                latency_ms=latency_ms,
                simulated=simulated,
                observed_at=finished,
            )
        finally:
            if owns_session and reader is not None:
                disconnect = getattr(reader, "disconnect", None)
                if callable(disconnect):
                    with contextlib.suppress(Exception):
                        disconnect()

    def create_platform(
        self,
        principal: Principal,
        *,
        name: str,
        connection_id: str,
        kind: PlatformKind = PlatformKind.VCENTER,
        linked_site: str | None = None,
        visibility: PlatformVisibility = PlatformVisibility.PLATFORM_ADMINS,
        shared_with: Iterable[str] = (),
        polling_interval_seconds: int | None = None,
        metric_groups: MetricGroups | None = None,
        real_vcenter_opted_in: bool = False,
        confirm_endpoint: str | None = None,
        simulated: bool | None = None,
    ) -> VirtualizationPlatform:
        """Create a monitor-only platform from a ``vcenter`` connection (T75 c2, c6)."""
        self.require_manage(principal)
        if kind is not PlatformKind.VCENTER:
            self._emit(
                principal,
                "virtualization.platform.create",
                "-",
                AuditOutcome.FAILURE,
                {"reason": "unsupported_platform_kind", "kind": kind.value},
            )
            raise UnsupportedPlatformKindError(
                "only 'vcenter' platforms can be created through the setup API",
                details={"kind": kind.value},
            )

        connection, _ = self.connections.get(principal, connection_id)
        if connection.connection_type != "vcenter":
            self._emit(
                principal,
                "virtualization.platform.create",
                connection.id,
                AuditOutcome.FAILURE,
                {
                    "reason": "invalid_platform_connection_type",
                    "connection_type": connection.connection_type,
                },
            )
            raise DomainValidationError(
                "virtualization platform requires a connection of type 'vcenter'",
                code="invalid_platform_connection_type",
                details={
                    "connection_id": connection.id,
                    "connection_type": connection.connection_type,
                },
            )

        if self.store.find_by_connection(connection.id) is not None:
            self._emit(
                principal,
                "virtualization.platform.create",
                connection.id,
                AuditOutcome.FAILURE,
                {"reason": "platform_connection_in_use"},
            )
            raise ConflictError(
                "a virtualization platform is already registered for this connection",
                code="platform_connection_in_use",
                details={"connection_id": connection.id},
            )

        checked_site = self._validate_linked_site(linked_site)
        endpoint = validate_monitor_endpoint(connection.endpoint or "")
        if confirm_endpoint is not None and confirm_endpoint.strip() != endpoint:
            self._emit(
                principal,
                "virtualization.platform.create",
                connection.id,
                AuditOutcome.FAILURE,
                {"reason": "endpoint_confirmation_mismatch"},
            )
            raise DomainValidationError(
                "endpoint confirmation does not match the vCenter endpoint",
                code="endpoint_confirmation_mismatch",
            )

        is_simulated = self._resolve_simulated_flag(simulated)
        uses_default = polling_interval_seconds is None
        interval = (
            self.default_poll_seconds()
            if polling_interval_seconds is None
            else polling_interval_seconds
        )
        groups = metric_groups or MetricGroups()

        # Criterion 6: without explicit opt-in on a real vCenter, mark not_opted_in & skip poll.
        if not is_simulated and not real_vcenter_opted_in:
            enabled = False
            status = PlatformStatus.NOT_OPTED_IN
            last_error: str | None = "real_vcenter_not_opted_in"
            product_version: str | None = None
            probe_outcome: PlatformProbeOutcome | None = None
        else:
            probe_outcome = self._probe_connection(
                connection.id,
                simulated=is_simulated,
                real_vcenter_opted_in=real_vcenter_opted_in,
            )
            if probe_outcome.ok:
                enabled = True
                status = PlatformStatus.NO_DATA
                last_error = None
                product_version = probe_outcome.product_version
            else:
                enabled = False
                status = PlatformStatus.DISABLED
                last_error = probe_outcome.reason
                product_version = None

        now = self.clock.now()
        platform = VirtualizationPlatform.parse(
            {
                "id": self.ids.new_id(IdPrefix.VIRTUALIZATION_PLATFORM),
                "name": name,
                "kind": PlatformKind.VCENTER,
                "source": PlatformSource.CONNECTION,
                "connection_id": connection.id,
                "linked_site": checked_site,
                "endpoint": endpoint,
                "visibility": visibility,
                "shared_with": tuple(shared_with),
                "polling_interval_seconds": interval,
                "uses_default_interval": uses_default,
                "metric_groups": groups,
                "enabled": enabled,
                "real_vcenter_opted_in": real_vcenter_opted_in,
                "simulated": is_simulated,
                "status": status,
                "last_error_code": last_error,
                "product_version": product_version,
                "last_probe": probe_outcome,
                "created_at": now,
                "updated_at": now,
                "created_by": principal.id,
            }
        )
        self.store.add(platform)
        self._emit(
            principal,
            "virtualization.platform.create",
            platform.id,
            AuditOutcome.SUCCESS,
            {
                "kind": platform.kind.value,
                "connection_id": connection.id,
                "endpoint": platform.endpoint,
                "linked_site": platform.linked_site or "",
                "visibility": platform.visibility.value,
                "simulated": platform.simulated,
                "real_vcenter_opted_in": platform.real_vcenter_opted_in,
                "enabled": platform.enabled,
                "status": platform.status.value,
                "probe_reason": probe_outcome.reason if probe_outcome is not None else "skipped",
            },
        )
        return self.effective_platform(platform)

    def update_platform(
        self,
        principal: Principal,
        platform_id: str,
        *,
        expected_revision: int | None = None,
        name: str | None = None,
        linked_site: str | None = None,
        clear_linked_site: bool = False,
        visibility: PlatformVisibility | None = None,
        shared_with: Iterable[str] | None = None,
        polling_interval_seconds: int | None = None,
        use_default_polling_interval: bool = False,
        metric_groups: MetricGroups | None = None,
        real_vcenter_opted_in: bool | None = None,
        confirm_endpoint: str | None = None,
    ) -> VirtualizationPlatform:
        """Update mutable platform configuration and audit every change (T75 c6, c7)."""
        self.require_manage(principal, subject=platform_id)
        current = self._stored_platform(platform_id)
        changes: dict[str, Any] = {}

        if name is not None and name.strip() != current.name:
            changes["name"] = name
        if clear_linked_site or linked_site is not None:
            if current.source is PlatformSource.INVENTORY_SITE:
                raise ConflictError(
                    "an inventory-site platform is permanently bound to its inventory site",
                    code="inventory_site_immutable",
                    details={"platform_id": current.id},
                )
            new_site = None if clear_linked_site else self._validate_linked_site(linked_site)
            if new_site != current.linked_site:
                changes["linked_site"] = new_site

        if visibility is not None or shared_with is not None:
            target_vis = visibility if visibility is not None else current.visibility
            if shared_with is not None:
                target_shared = tuple(sorted(set(shared_with)))
            elif target_vis is not PlatformVisibility.SHARED:
                target_shared = ()
            else:
                target_shared = current.shared_with
            if (target_vis, target_shared) != (current.visibility, current.shared_with):
                changes["visibility"] = target_vis
                changes["shared_with"] = target_shared

        if use_default_polling_interval:
            changes["uses_default_interval"] = True
            changes["polling_interval_seconds"] = self.default_poll_seconds()
        elif polling_interval_seconds is not None:
            changes["uses_default_interval"] = False
            changes["polling_interval_seconds"] = polling_interval_seconds

        if metric_groups is not None and metric_groups != current.metric_groups:
            changes["metric_groups"] = metric_groups

        if (
            real_vcenter_opted_in is not None
            and real_vcenter_opted_in != current.real_vcenter_opted_in
        ):
            if current.source is PlatformSource.INVENTORY_SITE:
                raise ConflictError(
                    "inventory-site real-vCenter opt-in is controlled by "
                    "CYBERRANGE_ESXI_REAL_SITES",
                    code="inventory_site_opt_in_immutable",
                    details={"platform_id": current.id},
                )
            if confirm_endpoint is not None and confirm_endpoint.strip() != current.endpoint:
                raise DomainValidationError(
                    "endpoint confirmation does not match the vCenter endpoint",
                    code="endpoint_confirmation_mismatch",
                )
            changes["real_vcenter_opted_in"] = real_vcenter_opted_in
            if not current.simulated:
                if not real_vcenter_opted_in:
                    changes["enabled"] = False
                    changes["status"] = PlatformStatus.NOT_OPTED_IN
                    changes["last_error_code"] = "real_vcenter_not_opted_in"
                    changes["last_probe"] = None
                elif current.status is PlatformStatus.NOT_OPTED_IN:
                    changes["status"] = PlatformStatus.DISABLED
                    changes["last_error_code"] = None

        if not changes:
            return self.effective_platform(current)

        expected = current.revision if expected_revision is None else expected_revision
        updated = current.evolve(
            **changes,
            revision=current.revision + 1,
            updated_at=self.clock.now(),
        )
        self.store.update(updated, expected_revision=expected)
        self._emit(
            principal,
            "virtualization.platform.update",
            updated.id,
            AuditOutcome.SUCCESS,
            {
                "changed": sorted(changes),
                "endpoint": updated.endpoint,
                "real_vcenter_opted_in": updated.real_vcenter_opted_in,
                "status": updated.status.value,
            },
        )
        return self.effective_platform(updated)

    def test_platform(
        self,
        principal: Principal,
        platform_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> PlatformProbeOutcome:
        """Probe an existing virtualization platform and record ``last_probe`` (T75 c2)."""
        self.require_manage(principal, subject=platform_id)
        current = self._stored_platform(platform_id)
        if not current.simulated and not current.real_vcenter_opted_in:
            self._emit(
                principal,
                "virtualization.platform.test",
                current.id,
                AuditOutcome.FAILURE,
                {"reason": "real_vcenter_not_opted_in"},
            )
            raise RealVCenterOptInRequiredError(
                "real vCenter monitoring requires explicit platform-administrator opt-in",
                details={"platform_id": current.id},
            )

        if current.source is PlatformSource.CONNECTION:
            assert current.connection_id is not None
            outcome = self._probe_connection(
                current.connection_id,
                simulated=current.simulated,
                real_vcenter_opted_in=current.real_vcenter_opted_in,
                timeout_seconds=timeout_seconds,
            )
        else:
            started = self.clock.now()
            try:
                reader, _ = self.readers.reader_for_platform(current)
                about = reader.connect()
                finished = self.clock.now()
                outcome = PlatformProbeOutcome(
                    ok=True,
                    status=HealthStatus.HEALTHY,
                    reason="ok",
                    latency_ms=max(0, int((finished - started).total_seconds() * 1000)),
                    product_version=about.version,
                    api_type=about.api_type,
                    simulated=current.simulated,
                    observed_at=finished,
                )
            except Exception as exc:
                finished = self.clock.now()
                outcome = PlatformProbeOutcome(
                    ok=False,
                    status=HealthStatus.DOWN,
                    reason=classify_monitor_error(exc),
                    latency_ms=max(0, int((finished - started).total_seconds() * 1000)),
                    simulated=current.simulated,
                    observed_at=finished,
                )

        latest = self.store.get(current.id)
        updates: dict[str, Any] = {
            "last_probe": outcome,
            "updated_at": self.clock.now(),
        }
        if outcome.ok and outcome.product_version:
            updates["product_version"] = outcome.product_version
        if not outcome.ok and not latest.enabled:
            updates["last_error_code"] = outcome.reason
        elif outcome.ok and not latest.enabled and latest.last_error_code is not None:
            updates["last_error_code"] = None
        self.store.update(latest.evolve(**updates), expected_revision=latest.revision)

        self._emit(
            principal,
            "virtualization.platform.test",
            current.id,
            AuditOutcome.SUCCESS if outcome.ok else AuditOutcome.FAILURE,
            {
                "status": outcome.status.value,
                "reason": outcome.reason,
                "latency_ms": outcome.latency_ms,
            },
        )
        return outcome

    def enable_platform(
        self,
        principal: Principal,
        platform_id: str,
        *,
        expected_revision: int | None = None,
    ) -> VirtualizationPlatform:
        """Enable a platform after verifying opt-in and a passing probe (T75 c2, c6)."""
        self.require_manage(principal, subject=platform_id)
        current = self._stored_platform(platform_id)
        if not current.simulated and not current.real_vcenter_opted_in:
            self._emit(
                principal,
                "virtualization.platform.enable",
                current.id,
                AuditOutcome.FAILURE,
                {"reason": "real_vcenter_not_opted_in"},
            )
            raise RealVCenterOptInRequiredError(
                "real vCenter monitoring requires explicit platform-administrator opt-in",
                details={"platform_id": current.id},
            )
        if current.enabled:
            return self.effective_platform(current)

        expected = current.revision if expected_revision is None else expected_revision
        probe_outcome = current.last_probe
        if current.source is PlatformSource.CONNECTION:
            assert current.connection_id is not None
            probe_outcome = self._probe_connection(
                current.connection_id,
                simulated=current.simulated,
                real_vcenter_opted_in=current.real_vcenter_opted_in,
            )
            if not probe_outcome.ok:
                failed = current.evolve(
                    last_probe=probe_outcome,
                    last_error_code=probe_outcome.reason,
                    updated_at=self.clock.now(),
                )
                self.store.update(failed, expected_revision=current.revision)
                self._emit(
                    principal,
                    "virtualization.platform.enable",
                    current.id,
                    AuditOutcome.FAILURE,
                    {"reason": probe_outcome.reason},
                )
                raise PlatformProbeFailedError(
                    "enabling a virtualization platform requires a passing connection probe",
                    details={"platform_id": current.id, "reason": probe_outcome.reason},
                )

        if current.last_good_poll_at is None:
            restored_status = PlatformStatus.NO_DATA
        elif current.missed_polls >= STALE_MISSED_POLLS_THRESHOLD:
            restored_status = PlatformStatus.STALE
        else:
            restored_status = PlatformStatus.OK

        updated = current.evolve(
            enabled=True,
            status=restored_status,
            last_error_code=None
            if restored_status is PlatformStatus.NO_DATA
            else current.last_error_code,
            last_probe=probe_outcome,
            product_version=(
                probe_outcome.product_version
                if (probe_outcome is not None and probe_outcome.product_version)
                else current.product_version
            ),
            revision=current.revision + 1,
            updated_at=self.clock.now(),
        )
        self.store.update(updated, expected_revision=expected)
        self._emit(
            principal,
            "virtualization.platform.enable",
            updated.id,
            AuditOutcome.SUCCESS,
            {"status": updated.status.value},
        )
        return self.effective_platform(updated)

    def disable_platform(
        self,
        principal: Principal,
        platform_id: str,
        *,
        expected_revision: int | None = None,
    ) -> VirtualizationPlatform:
        """Disable monitoring polls for a virtualization platform (T75 c7)."""
        self.require_manage(principal, subject=platform_id)
        current = self._stored_platform(platform_id)
        if not current.enabled and current.status is PlatformStatus.DISABLED:
            return self.effective_platform(current)

        expected = current.revision if expected_revision is None else expected_revision
        new_status = (
            PlatformStatus.NOT_OPTED_IN
            if (not current.simulated and not current.real_vcenter_opted_in)
            else PlatformStatus.DISABLED
        )
        updated = current.evolve(
            enabled=False,
            status=new_status,
            revision=current.revision + 1,
            updated_at=self.clock.now(),
        )
        self.store.update(updated, expected_revision=expected)
        self._emit(
            principal,
            "virtualization.platform.disable",
            updated.id,
            AuditOutcome.SUCCESS,
            {"status": updated.status.value},
        )
        return self.effective_platform(updated)

    def delete_platform(self, principal: Principal, platform_id: str) -> None:
        """Delete a monitor-only platform record and snapshot without touching vCenter."""
        self.require_manage(principal, subject=platform_id)
        current = self._stored_platform(platform_id)
        if current.source is PlatformSource.INVENTORY_SITE:
            self._emit(
                principal,
                "virtualization.platform.delete",
                current.id,
                AuditOutcome.FAILURE,
                {"reason": "inventory_platform_undeletable"},
            )
            raise InventoryPlatformUndeletableError(
                "an inventory-site platform comes from the site inventory and cannot be deleted; "
                "disable it instead",
                details={"platform_id": current.id, "linked_site": str(current.linked_site)},
            )

        lock = self._lock_for(current.id)
        if not lock.acquire(blocking=False):
            raise PollInProgressError(
                "cannot delete virtualization platform while a poll is in progress",
                details={"platform_id": current.id},
            )
        try:
            self.snapshots.delete(current.id)
            self._notify_delete(current.id)
            self.readers.remove_platform(current)
            self.store.delete(current.id)
        finally:
            lock.release()
            with self._lock:
                self._platform_locks.pop(current.id, None)

        self._emit(
            principal,
            "virtualization.platform.delete",
            current.id,
            AuditOutcome.SUCCESS,
            {"endpoint": current.endpoint, "kind": current.kind.value},
        )

    # ========================================================== read-only poll

    def poll_platform(
        self,
        principal: Principal,
        platform_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> PollCompletedEvent:
        """Run an immediate read-only poll on ``platform_id`` and audit the outcome."""
        self.require_manage(principal, subject=platform_id)
        current = self._stored_platform(platform_id)
        event = self.execute_poll(current.id, timeout_seconds=timeout_seconds)
        self._emit(
            principal,
            "virtualization.platform.poll",
            current.id,
            AuditOutcome.SUCCESS if event.succeeded else AuditOutcome.FAILURE,
            {
                "status": event.platform.status.value,
                "succeeded": event.succeeded,
                "duration_ms": event.duration_ms,
                "error_code": event.error_code or "",
            },
        )
        return event

    def execute_poll(
        self,
        platform_id: str,
        *,
        timeout_seconds: float | None = None,
    ) -> PollCompletedEvent:
        """Collector poll entry point guarded by a non-blocking per-platform lock (T75 c3, c8)."""
        lock = self._lock_for(platform_id)
        if not lock.acquire(blocking=False):
            raise PollInProgressError(
                "a poll of this virtualization platform is already in progress",
                details={"platform_id": platform_id},
            )
        try:
            current = self._stored_platform(platform_id)
            if not current.simulated and not current.real_vcenter_opted_in:
                raise RealVCenterOptInRequiredError(
                    "real vCenter monitoring requires explicit platform-administrator opt-in",
                    details={"platform_id": current.id},
                )
            if not current.enabled:
                raise PlatformDisabledError(
                    "virtualization platform is disabled",
                    details={"platform_id": current.id},
                )

            budget = (
                float(timeout_seconds)
                if timeout_seconds is not None
                else self.poll_timeout_seconds()
            )
            started = self.clock.now()
            reader: VSphereMonitorReader | None = None
            owns_session = False
            try:
                reader, owns_session = self.readers.reader_for_platform(
                    current, timeout_seconds=budget
                )
                if not current.simulated and isinstance(
                    reader, (FakeVSphereMonitorReader, MockSiteMonitorReader)
                ):
                    raise InvariantViolationError(
                        "real vCenter platform cannot fall back to a simulated reader",
                        code="simulated_fallback_forbidden",
                    )
                reader.connect()
                raw_snapshot = reader.snapshot(timeout_seconds=budget)
                if not current.simulated and raw_snapshot.simulated:
                    raise InvariantViolationError(
                        "real vCenter platform rejected simulated snapshot data",
                        code="simulated_fallback_forbidden",
                    )
                if not current.metric_groups.vm_inventory:
                    raw_snapshot = raw_snapshot.evolve(vms=())
                if not current.metric_groups.alarms_and_events:
                    raw_snapshot = raw_snapshot.evolve(alarms=(), events=())

                finished = self.clock.now()
                duration_ms = max(0, int((finished - started).total_seconds() * 1000))
                snap_record = PlatformSnapshotRecord(
                    platform_id=current.id,
                    snapshot=raw_snapshot,
                    polled_at=finished,
                    duration_ms=duration_ms,
                    partial=raw_snapshot.partial,
                )
                self.snapshots.put(snap_record)

                latest = self.store.get(current.id)
                updated = latest.evolve(
                    status=PlatformStatus.OK,
                    last_poll_at=finished,
                    last_poll_duration_ms=duration_ms,
                    last_good_poll_at=finished,
                    missed_polls=0,
                    last_error_code=None,
                    product_version=raw_snapshot.product_version,
                    revision=latest.revision + 1,
                    updated_at=finished,
                )
                self.store.update(updated, expected_revision=latest.revision)
                event = PollCompletedEvent(
                    platform=self.effective_platform(updated),
                    snapshot_record=snap_record,
                    succeeded=True,
                    polled_at=finished,
                    duration_ms=duration_ms,
                    error_code=None,
                )
            except InvariantViolationError:
                raise
            except Exception as exc:
                finished = self.clock.now()
                duration_ms = max(0, int((finished - started).total_seconds() * 1000))
                err_code = classify_monitor_error(exc)
                retained = self.snapshots.get(current.id)
                latest = self.store.get(current.id)
                missed = latest.missed_polls + 1
                if missed >= STALE_MISSED_POLLS_THRESHOLD:
                    new_status = PlatformStatus.STALE
                elif err_code in {"auth_failed", "credential_unresolved", "secret_unresolved"}:
                    new_status = PlatformStatus.AUTH_FAILED
                else:
                    new_status = PlatformStatus.UNREACHABLE

                updated = latest.evolve(
                    status=new_status,
                    last_poll_at=finished,
                    last_poll_duration_ms=duration_ms,
                    missed_polls=missed,
                    last_error_code=err_code,
                    revision=latest.revision + 1,
                    updated_at=finished,
                )
                self.store.update(updated, expected_revision=latest.revision)
                event = PollCompletedEvent(
                    platform=self.effective_platform(updated),
                    snapshot_record=retained,
                    succeeded=False,
                    polled_at=finished,
                    duration_ms=duration_ms,
                    error_code=err_code,
                )
            finally:
                if owns_session and reader is not None:
                    disconnect = getattr(reader, "disconnect", None)
                    if callable(disconnect):
                        with contextlib.suppress(Exception):
                            disconnect()
        finally:
            lock.release()

        self._notify_poll(event)
        return event

    def due_platforms(self) -> tuple[VirtualizationPlatform, ...]:
        """Return enabled, opted-in platforms due for a collector poll at ``clock.now()``."""
        now = self.clock.now()
        due: list[VirtualizationPlatform] = []
        for raw in self.store.list_all():
            platform = self.effective_platform(raw)
            if not platform.enabled:
                continue
            if not platform.simulated and not platform.real_vcenter_opted_in:
                continue
            if platform.last_poll_at is None:
                due.append(platform)
                continue
            elapsed = (now - platform.last_poll_at).total_seconds()
            if elapsed >= platform.polling_interval_seconds:
                due.append(platform)
        return tuple(due)

    # ==================================== query interface & A4.4 visibility

    def list_platforms(
        self,
        principal: Principal,
        *,
        platform_id: str | None = None,
    ) -> tuple[VirtualizationPlatform, ...]:
        """List virtualization platforms visible to ``principal`` (A4.4, T75 c5).

        Platform records and figures include cross-tenant capacity/usage, so non-platform-admin
        callers holding ``virtualization.view`` receive ``()`` (empty tuple).
        """
        self.require_view(principal)
        if not self.is_platform_admin(principal):
            return ()
        all_platforms = tuple(self.effective_platform(p) for p in self.store.list_all())
        if platform_id is not None:
            return tuple(p for p in all_platforms if p.id == platform_id)
        return all_platforms

    def get_platform(self, principal: Principal, platform_id: str) -> VirtualizationPlatform:
        """Return one platform for a platform administrator; 404 for non-admins or unknown IDs."""
        self.require_view(principal)
        if not self.is_platform_admin(principal):
            raise PlatformNotFoundError("virtualization platform not found", details={})
        return self.effective_platform(self._stored_platform(platform_id))

    def latest_snapshot(
        self, principal: Principal, platform_id: str
    ) -> PlatformSnapshotRecord | None:
        """Return the latest stored snapshot for ``platform_id`` (platform administrators only)."""
        platform = self.get_platform(principal, platform_id)
        return self.snapshots.get(platform.id)

    def list_snapshots(
        self,
        principal: Principal,
        *,
        platform_id: str | None = None,
    ) -> dict[str, PlatformSnapshotRecord]:
        """Return ``{platform_id: PlatformSnapshotRecord}`` in 1 store call (admins only)."""
        self.require_view(principal)
        if not self.is_platform_admin(principal):
            return {}
        known_ids = {
            p.id for p in self.store.list_all() if platform_id is None or p.id == platform_id
        }
        return {r.platform_id: r for r in self.snapshots.list_all() if r.platform_id in known_ids}

    def list_platform_overviews(
        self,
        principal: Principal,
        *,
        platform_id: str | None = None,
        tenant: str | None = None,
    ) -> tuple[PlatformOverview, ...]:
        """Return capacity, host/VM counts, and reservation markers per platform (T76 & T77).

        Platform administrators only; tenant users holding ``virtualization.view`` receive ``()``.
        Executes in a constant O(1) budget of store calls (1 platform list + 1 snapshot list +
        1 held-reservation list).
        """
        is_admin, scope_tenant = self.resolve_scope(principal, tenant=tenant)
        if not is_admin:
            return ()

        platforms = [
            self.effective_platform(p)
            for p in self.store.list_all()
            if platform_id is None or p.id == platform_id
        ]
        if not platforms:
            return ()

        snapshots_by_id = {r.platform_id: r for r in self.snapshots.list_all()}
        now = self.clock.now()
        held_reservations = self.reservations.list(tenant=scope_tenant, state=ReservationState.HELD)
        by_site: dict[str, list[ReservationRecord]] = {}
        for rec in held_reservations:
            by_site.setdefault(rec.site, []).append(rec)

        reserved_by_site: dict[str, tuple[int, int, int]] = {}
        for site_name, site_held in by_site.items():
            span = TimeWindow(
                start=min(r.occupancy.start for r in site_held),
                end=max(r.occupancy.end for r in site_held),
            )
            peak = peak_usage(span, [(r.occupancy, r.reservation.quota) for r in site_held])
            reserved_by_site[site_name] = (
                int(peak.vcpu),
                int(peak.memory_mb),
                int(peak.storage_gb),
            )

        overviews: list[PlatformOverview] = []
        for platform in platforms:
            snap_rec = snapshots_by_id.get(platform.id)
            range_folder = self._range_folder_for_site(platform.linked_site)
            res_vcpu, res_mem, res_disk = (
                reserved_by_site.get(platform.linked_site, (0, 0, 0))
                if platform.linked_site is not None
                else (0, 0, 0)
            )
            if snap_rec is None:
                overviews.append(
                    PlatformOverview(
                        platform=platform,
                        snapshot_record=None,
                        has_data=False,
                        reserved_vcpu=res_vcpu,
                        reserved_memory_mb=res_mem,
                        reserved_storage_gb=res_disk,
                        range_folder=range_folder,
                    )
                )
                continue

            snap = snap_rec.snapshot
            vms = self._vms_for_platform_snapshot(platform, snap_rec, now=now)
            hosts = snap.hosts
            clusters = snap.clusters
            datastores = snap.datastores

            connected_hosts = sum(
                1 for h in hosts if h.connection_state is HostConnectionState.CONNECTED
            )
            physical_cores = (
                sum(h.physical_cores for h in hosts)
                if hosts
                else sum(c.physical_cores for c in clusters)
            )
            cpu_cap = (
                sum(h.cpu_capacity_mhz for h in hosts)
                if hosts
                else sum(c.cpu_capacity_mhz for c in clusters)
            )
            cpu_used = (
                sum(h.cpu_used_mhz for h in hosts)
                if hosts
                else sum(c.cpu_used_mhz for c in clusters)
            )
            mem_cap = (
                sum(h.memory_total_mb for h in hosts)
                if hosts
                else sum(c.memory_capacity_mb for c in clusters)
            )
            mem_used = (
                sum(h.memory_used_mb for h in hosts)
                if hosts
                else sum(c.memory_used_mb for c in clusters)
            )
            storage_cap = sum(d.capacity_bytes for d in datastores)
            storage_used = sum(d.used_bytes for d in datastores)
            storage_free = sum(d.free_bytes for d in datastores)
            running_vms = sum(1 for v in vms if v.power_state is VmPowerState.POWERED_ON)

            overviews.append(
                PlatformOverview(
                    platform=platform,
                    snapshot_record=snap_rec,
                    has_data=True,
                    cluster_count=len(clusters),
                    resource_pool_count=snap.resource_pool_count,
                    host_count=len(hosts),
                    connected_host_count=connected_hosts,
                    datastore_count=len(datastores),
                    total_vms=len(vms),
                    running_vms=running_vms,
                    physical_cores=physical_cores,
                    cpu_capacity_mhz=cpu_cap,
                    cpu_used_mhz=cpu_used,
                    cpu_usage_percent=compute_percent(cpu_used, cpu_cap),
                    memory_capacity_mb=mem_cap,
                    memory_used_mb=mem_used,
                    memory_usage_percent=compute_percent(mem_used, mem_cap),
                    storage_capacity_bytes=storage_cap,
                    storage_used_bytes=storage_used,
                    storage_free_bytes=storage_free,
                    storage_used_percent=compute_percent(storage_used, storage_cap),
                    reserved_vcpu=res_vcpu,
                    reserved_memory_mb=res_mem,
                    reserved_storage_gb=res_disk,
                    range_folder=range_folder,
                )
            )
        return tuple(overviews)

    def _range_folder_for_site(self, site_name: str | None) -> str | None:
        if site_name is None:
            return None
        try:
            site = self.inventory.site(site_name)
        except NotFoundError:
            return None
        if site.esxi is not None:
            return str(site.esxi.range_folder)
        return f"/dc-{site.name}/vm/cyber-range"

    def _vms_for_platform_snapshot(
        self,
        platform: VirtualizationPlatform,
        snap_rec: PlatformSnapshotRecord,
        *,
        now: Any,
    ) -> tuple[MonitorVm, ...]:
        """Return VMs for ``platform`` from ``snap_rec``.

        When ``platform`` is a healthy (``status == OK``, ``missed_polls == 0``) simulated
        ``mock`` inventory site that has already completed at least one poll and collects
        ``vm_inventory``, live reservation-tagged workloads in ``MockProvider`` are overlaid
        in memory (0 store calls) so dashboard and VM views reflect launches, suspends, and
        teardowns immediately between scheduled polls while retaining any planted VMs.
        """
        base_vms = snap_rec.snapshot.vms
        if (
            platform.source is PlatformSource.INVENTORY_SITE
            and platform.kind is PlatformKind.SIMULATED
            and platform.status is PlatformStatus.OK
            and platform.missed_polls == 0
            and platform.metric_groups.vm_inventory
            and platform.linked_site is not None
        ):
            mock_reader = self.readers.mock_site_reader(platform.linked_site)
            if mock_reader is not None:
                # Keep non-provider planted VMs (moids that are not rsc_ mock provider rows),
                # and replace provider rsc_ VMs with current MockProvider truth.
                extra = {v.moid: v for v in base_vms if not v.moid.startswith("rsc_")}
                live = mock_reader.collect_live_vms(now=now, extra_vms=extra)
                return tuple(
                    sorted(live, key=lambda v: (v.datacenter, v.folder_path, v.name, v.moid))
                )
        return base_vms

    def _build_ownership_map(
        self,
        principal: Principal,
        *,
        is_admin: bool,
    ) -> dict[str, _InstanceOwnerInfo]:
        """Resolve ``reservation_id -> _InstanceOwnerInfo`` in O(1) store calls."""
        summaries: tuple[InstanceSummary, ...]
        if is_admin:
            summaries = self.instances.list_visible(principal, self.policy, tenant=None)
        else:
            summaries = self.instances.list_instances(principal.tenant)

        if not summaries:
            return {}

        active_tenants = sorted({s.instance.tenant for s in summaries})
        scenario_titles: dict[str, str] = {}
        for t in active_tenants:
            caller = Caller(id=principal.id, tenant=t, administrator=True)
            for entry in self.scenarios.list(caller, include_archived=True):
                scenario_titles[entry.scenario.id] = entry.scenario.title

        by_reservation: dict[str, _InstanceOwnerInfo] = {}
        for summary in summaries:
            inst = summary.instance
            # Archived (torn-down) instances no longer own active provisioned VMs.
            if summary.state == ARCHIVED:
                continue
            by_reservation[inst.reservation_id] = _InstanceOwnerInfo(
                instance_id=inst.id,
                instance_title=inst.title,
                instance_state=summary.state,
                tenant=inst.tenant,
                owner=inst.owner,
                scenario_id=inst.scenario_id,
                scenario_title=scenario_titles.get(inst.scenario_id, inst.title),
            )
        return by_reservation

    def list_vms(
        self,
        principal: Principal,
        *,
        platform_id: str | None = None,
        tenant: str | None = None,
        include_unmanaged: bool = True,
        power_state: VmPowerState | None = None,
    ) -> tuple[EnrichedVm, ...]:
        """Return enriched VMs strictly scoped by A4.4 visibility rules (T75 c4, c5; T76 c4, c5).

        * **Platform administrators** see both provisioned (``managed=True``) and unmanaged
          (``managed=False``) VMs across all platforms, filterable by ``platform_id``,
          ``tenant``, ``include_unmanaged``, and ``power_state``.
        * **Tenant users with ``virtualization.view``** see **only** provisioned VMs of their
          own tenant's instances on platforms shared with their tenant — never unmanaged VMs
          and never another tenant's VMs.
        """
        is_admin, scope_tenant = self.resolve_scope(principal, tenant=tenant)
        all_platforms = [
            self.effective_platform(p)
            for p in self.store.list_all()
            if (platform_id is None or p.id == platform_id)
            and (is_admin or p.shares_vms_with_tenant(principal.tenant))
        ]
        if not all_platforms:
            return ()

        snapshots_by_id = {r.platform_id: r for r in self.snapshots.list_all()}
        owners_by_res = self._build_ownership_map(principal, is_admin=is_admin)
        now = self.clock.now()

        enriched: list[EnrichedVm] = []
        for platform in all_platforms:
            snap_rec = snapshots_by_id.get(platform.id)
            if snap_rec is None:
                continue
            vms = self._vms_for_platform_snapshot(platform, snap_rec, now=now)
            for vm in vms:
                if power_state is not None and vm.power_state is not power_state:
                    continue
                owner_info = (
                    owners_by_res.get(vm.reservation_id) if vm.reservation_id is not None else None
                )
                if owner_info is not None:
                    if scope_tenant is not None and owner_info.tenant != scope_tenant:
                        continue
                    enriched.append(
                        EnrichedVm(
                            platform_id=platform.id,
                            platform_name=platform.name,
                            platform_kind=platform.kind,
                            platform_simulated=platform.simulated,
                            vm=vm,
                            managed=True,
                            instance_id=owner_info.instance_id,
                            instance_title=owner_info.instance_title,
                            instance_state=owner_info.instance_state,
                            tenant=owner_info.tenant,
                            owner=owner_info.owner,
                            scenario_id=owner_info.scenario_id,
                            scenario_title=owner_info.scenario_title,
                        )
                    )
                else:
                    # Unmanaged VM (or foreign-tenant VM when caller is a tenant user):
                    # visible ONLY to platform administrators when unfiltered by tenant.
                    if not is_admin or not include_unmanaged or scope_tenant is not None:
                        continue
                    enriched.append(
                        EnrichedVm(
                            platform_id=platform.id,
                            platform_name=platform.name,
                            platform_kind=platform.kind,
                            platform_simulated=platform.simulated,
                            vm=vm,
                            managed=False,
                        )
                    )
        return tuple(enriched)

    def provisioned_vms_summary(
        self,
        principal: Principal,
        *,
        platform_id: str | None = None,
        tenant: str | None = None,
    ) -> ProvisionedVmsQueryResult:
        """Return visibility-scoped provisioned VMs sorted by running time desc (A4.5, T77)."""
        is_admin, scope_tenant = self.resolve_scope(principal, tenant=tenant)
        visible_platforms = [
            self.effective_platform(p)
            for p in self.store.list_all()
            if (platform_id is None or p.id == platform_id)
            and (is_admin or p.shares_vms_with_tenant(principal.tenant))
        ]
        snapshots_by_id = {r.platform_id: r for r in self.snapshots.list_all()}
        has_platforms = len(visible_platforms) > 0
        has_data = any(p.id in snapshots_by_id for p in visible_platforms)

        provisioned = self.list_vms(
            principal,
            platform_id=platform_id,
            tenant=scope_tenant,
            include_unmanaged=False,
        )
        ordered = tuple(
            sorted(
                provisioned,
                key=lambda item: (
                    0 if item.vm.power_state is VmPowerState.POWERED_ON else 1,
                    -(item.vm.running_seconds if item.vm.running_seconds is not None else -1),
                    item.vm.name.lower(),
                    item.vm.moid,
                ),
            )
        )
        by_power: dict[str, int] = {state.value: 0 for state in VmPowerState}
        running_count = 0
        running_vcpu = 0
        running_mem = 0
        running_used_bytes = 0
        running_prov_bytes = 0

        for item in ordered:
            by_power[item.vm.power_state.value] = by_power.get(item.vm.power_state.value, 0) + 1
            if item.vm.power_state is VmPowerState.POWERED_ON:
                running_count += 1
                running_vcpu += item.vm.vcpu
                running_mem += item.vm.memory_mb
                running_used_bytes += item.vm.storage_used_bytes
                running_prov_bytes += item.vm.storage_provisioned_bytes

        return ProvisionedVmsQueryResult(
            monitoring_enabled=self.monitoring_enabled(),
            has_platforms=has_platforms,
            has_data=has_data,
            vms=ordered,
            counts_by_power_state=dict(sorted(by_power.items())),
            running_count=running_count,
            running_vcpu=running_vcpu,
            running_memory_mb=running_mem,
            running_storage_used_bytes=running_used_bytes,
            running_storage_provisioned_bytes=running_prov_bytes,
        )
