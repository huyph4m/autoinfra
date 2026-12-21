"""Coordinator for verifying and running custom-node OS customization on VM creation.

Enforces Invariant 11:
* Only approved, digest-matching, integrity-verified :class:`DefinitionPackage` records
  execute during VM provisioning.
* Unapproved, deprecated, tampered, or cross-tenant definitions are refused before any
  guest side effect.
* Supports dry-run / simulation previews explicitly for authors & reviewers inspecting a
  custom node before approval.
"""

from __future__ import annotations

from cyberrange.catalog.definition_store import DefinitionRecord
from cyberrange.catalog.registry import DefinitionRegistry
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    CyberRangeError,
    DefinitionStatus,
    IdFactory,
    IdPrefix,
    NodeDefinitionPin,
    Principal,
)
from cyberrange.os_customization.ai_agent import AiAgentCustomizer
from cyberrange.os_customization.models import (
    CustomizationExecutionReport,
    OsCustomizationMode,
    OsCustomizationSpec,
)
from cyberrange.os_customization.package_builder import (
    extract_os_customization,
    read_customization_from_registry,
)
from cyberrange.os_customization.pre_script import PreScriptExecutor
from cyberrange.os_customization.store import (
    InMemoryOsCustomizationExecutionStore,
    OsCustomizationExecutionStore,
)
from cyberrange.os_customization.transport import (
    GuestExecutionContext,
    GuestTransport,
    SimulatedGuestTransport,
)


class OsCustomizationExecutionError(CyberRangeError):
    """Raised when an OS customization run is refused or fails."""

    default_code = "os_customization_failed"


class OsCustomizationRunner:
    """Runs Option 1 (Pre-Script) or Option 2 (AI Agent) customization on created VMs."""

    def __init__(
        self,
        *,
        registry: DefinitionRegistry,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        store: OsCustomizationExecutionStore | None = None,
        transport: GuestTransport | None = None,
        pre_script_executor: PreScriptExecutor | None = None,
        ai_customizer: AiAgentCustomizer | None = None,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._store: OsCustomizationExecutionStore = (
            store or InMemoryOsCustomizationExecutionStore()
        )
        self._transport: GuestTransport = transport or SimulatedGuestTransport()
        self._pre_script = pre_script_executor or PreScriptExecutor()
        self._ai = ai_customizer or AiAgentCustomizer()

    @property
    def store(self) -> OsCustomizationExecutionStore:
        return self._store

    @property
    def ai_customizer(self) -> AiAgentCustomizer:
        return self._ai

    def _emit(
        self,
        action: str,
        actor: str,
        tenant: str,
        subject_id: str,
        outcome: AuditOutcome,
        **details: object,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type="os_customization",
                subject_id=subject_id[:200] or "-",
                tenant=tenant,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    def resolve_approved_customization(
        self,
        pin: NodeDefinitionPin,
        *,
        tenant: str,
    ) -> tuple[DefinitionRecord, OsCustomizationSpec | None]:
        """Resolve an approved, digest-matching definition visible to ``tenant`` (Invariant 11)."""
        candidates = [
            r
            for r in self._registry._store.list()
            if r.definition_id == pin.id
            and r.version == pin.version
            and (r.tenant is None or r.tenant == tenant)
        ]
        # Prefer tenant-owned exact digest match, else platform exact digest match
        matching = [r for r in candidates if r.manifest.digest == pin.digest]
        if not matching:
            raise OsCustomizationExecutionError(
                f"definition {pin.id}@{pin.version} with digest {pin.digest} not found for tenant",
                code="definition_digest_mismatch" if candidates else "definition_unknown",
            )
        matching.sort(key=lambda r: r.tenant is None)
        record = matching[0]
        if record.status is DefinitionStatus.DEPRECATED:
            raise OsCustomizationExecutionError(
                f"definition {pin.id}@{pin.version} is deprecated and cannot run",
                code="definition_deprecated",
            )
        if record.status is not DefinitionStatus.APPROVED:
            raise OsCustomizationExecutionError(
                f"definition {pin.id}@{pin.version} is not approved (status={record.status.value})",
                code="definition_unapproved",
            )
        if record.approved_by is None or record.approved_by == record.author:
            raise OsCustomizationExecutionError(
                f"definition {pin.id}@{pin.version} lacks independent approval (invariant 11)",
                code="definition_approval_invalid",
            )
        # Re-verify every stored file against record.package_digest before execution.
        package = self._registry.load_package(record.id)
        spec = extract_os_customization(package)
        return record, spec

    def run_for_vm(
        self,
        *,
        pin: NodeDefinitionPin,
        tenant: str,
        reservation_id: str,
        node_id: str,
        vm_name: str,
        actor: str = "workflow-engine",
        instance_id: str | None = None,
        connection_ref: str | None = None,
        transport: GuestTransport | None = None,
    ) -> CustomizationExecutionReport:
        """Execute the pinned approved custom node's OS customization on a newly created VM."""
        record, spec = self.resolve_approved_customization(pin, tenant=tenant)
        if spec is None or spec.mode is OsCustomizationMode.NONE:
            raise OsCustomizationExecutionError(
                f"definition {pin.id}@{pin.version} has no OS customization configured",
                code="os_customization_absent",
            )
        ctx = GuestExecutionContext(
            reservation_id=reservation_id,
            instance_id=instance_id,
            tenant=tenant,
            node_id=node_id,
            vm_name=vm_name,
            os_family=spec.os_family,
            definition_id=record.definition_id,
            definition_version=record.version,
            definition_digest=record.manifest.digest,
            connection_ref=connection_ref,
        )
        chosen_transport = transport or self._transport
        report = self._dispatch(spec, ctx, chosen_transport)
        self._store.save(report)
        self._emit(
            "os_customization.execute",
            actor,
            tenant,
            f"{reservation_id}:{node_id}",
            AuditOutcome.SUCCESS if report.status == "succeeded" else AuditOutcome.FAILURE,
            mode=report.mode.value,
            definition_id=record.definition_id,
            definition_version=record.version,
            transport=chosen_transport.name,
            status=report.status,
            steps=len(report.steps),
        )
        return report

    def simulate_record(
        self,
        principal: Principal,
        record_id: str,
        *,
        node_name: str = "preview-vm",
    ) -> CustomizationExecutionReport:
        """Dry-run a visible custom node's OS customization against an isolated simulated VM.

        Does NOT modify any real infrastructure or save to any reservation; allows authors
        and reviewers to inspect exact Option 1 / Option 2 execution behavior prior to approval.
        """
        record = self._registry.get(principal, record_id)
        spec = read_customization_from_registry(self._registry, record)
        if spec is None or spec.mode is OsCustomizationMode.NONE:
            raise OsCustomizationExecutionError(
                f"definition {record.definition_id}@{record.version} has no OS customization",
                code="os_customization_absent",
            )
        ctx = GuestExecutionContext(
            reservation_id="res_simulation",
            tenant=principal.tenant,
            node_id=node_name,
            vm_name=node_name,
            os_family=spec.os_family,
            definition_id=record.definition_id,
            definition_version=record.version,
            definition_digest=record.manifest.digest,
        )
        sim_transport = SimulatedGuestTransport()
        report = self._dispatch(spec, ctx, sim_transport)
        self._emit(
            "os_customization.simulate",
            principal.id,
            principal.tenant,
            record.id,
            AuditOutcome.SUCCESS if report.status == "succeeded" else AuditOutcome.FAILURE,
            mode=report.mode.value,
            definition_id=record.definition_id,
            status=report.status,
        )
        return report

    def _dispatch(
        self,
        spec: OsCustomizationSpec,
        ctx: GuestExecutionContext,
        transport: GuestTransport,
    ) -> CustomizationExecutionReport:
        if spec.mode is OsCustomizationMode.PRE_SCRIPT and spec.pre_script is not None:
            return self._pre_script.execute(
                spec.pre_script,
                ctx,
                transport,
                clock=self._clock,
                ids=self._ids,
            )
        if spec.mode is OsCustomizationMode.AI_AGENT and spec.ai_agent is not None:
            return self._ai.execute(
                spec.ai_agent,
                ctx,
                transport,
                clock=self._clock,
                ids=self._ids,
            )
        raise OsCustomizationExecutionError(
            f"unsupported OS customization mode {spec.mode.value!r}",
            code="os_customization_mode_unsupported",
        )
