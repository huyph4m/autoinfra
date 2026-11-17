"""Adapter framework: contract, capability manifest, registry, mock provider, conformance.

Guide for adapter authors and callers (plan §3, §4.4, §5.1, §5.2; amendment A1)
==============================================================================

Vocabulary (``operations``)
    Every command is a *normalized operation* with a dotted name. Universal operations,
    implemented by every adapter: ``lifecycle.discover``, ``lifecycle.validate_placement``,
    ``lifecycle.observe``, ``lifecycle.stop`` (safe stop), ``lifecycle.export_artifacts``,
    ``lifecycle.cleanup``. Family operations, implemented as listed in the manifest:

    * compute - ``compute.vm.create``, ``compute.vm.clone`` (template), ``compute.container
      .create`` (optional ``host`` VM), ``compute.workload.configure|snapshot|revert|
      power_on|power_cycle|suspend|power_off|delete``, ``compute.snapshot.delete``.
    * network - ``network.segment.create|delete`` (``vlan``, ``cidr``, ``vrf``, ...),
      ``network.port.bind|unbind``, ``network.route.add|remove``, ``network.acl.apply|
      remove``, ``network.nat.add|remove``, ``network.mirror.create|delete`` (``mode``:
      ``session`` = VDS port-mirroring session, ``promiscuous`` = promiscuous port group).
    * physical lab - ``physical.device.reserve|release``, ``physical.cabling.validate``,
      ``physical.interface.map|unmap``, ``physical.pdu.power_on|power_cycle|power_off``.
    * access - ``access.grant.issue|revoke``, ``access.tunnel.create|delete``,
      ``access.route.assign|withdraw``, ``access.dns.publish|withdraw``,
      ``access.session.disconnect``.
    * traffic/attack - ``stimulus.engine.attach|detach``, ``stimulus.profile.configure``,
      ``stimulus.run.start|pause|resume|stop``, ``stimulus.results.export``.
    * telemetry - ``telemetry.collector.attach|detach``, ``telemetry.source.configure|
      remove``, ``telemetry.collection.start|pause|stop``, ``telemetry.artifacts.export``.

    ``OperationSpec`` gives each one's lifecycle phase, effect (read/create/mutate/
    destroy), required and optional parameters and its *compensation* (the operation that
    undoes it, used by the compiler and the workflow engine). ``target`` names the logical
    thing acted on (a topology node/link ID), so plans name resources before they exist;
    ``resource_id`` may address an existing provider resource instead.

Calling (``contract.Adapter.execute``)
    ``execute(context, request) -> ExecutionReceipt``. It never raises for operational
    problems; check ``receipt.status`` / ``receipt.error.code`` or call
    ``receipt.raise_for_status()``. Every call carries an idempotency key: a repeated
    *succeeded* call returns the identical receipt and does nothing; the same key with a
    different payload is ``idempotency_conflict``; a failed or timed-out call may be
    retried with the same key and then completes its own partial work rather than
    duplicating it. ``resources_created`` is truthful on failure too. ``WorkloadContext``
    binds every call to one reservation, site and validity window and carries only
    ``secret://`` credential references. Error codes are ``errors.ErrorCode`` plus the
    codes an adapter declares in its manifest.

Writing an adapter
    Subclass the family interface (``ComputeAdapter``, ``NetworkAdapter``,
    ``PhysicalLabAdapter``, ``AccessAdapter``, ``TrafficAttackAdapter``,
    ``TelemetryAdapter``), give it a sealed ``CapabilityManifest`` listing the operations
    it supports, and implement ``do_<operation_with_underscores>(call)`` for each, plus
    ``do_lifecycle_stop``, ``do_lifecycle_cleanup``, ``provider_inventory`` and
    ``check_health``. In a handler: read parameters with ``call.param``/
    ``call.typed_param``, find resources only within ``call.reservation_id``, tag every
    provider object with the reservation and ``call.key``, record effects with
    ``call.record_created/record_released/record_affected`` *as they happen*, and raise
    ``AdapterRejectedError`` (nothing done), ``AdapterFailedError`` or
    ``AdapterTimeoutError``. Before any destructive provider call, prove ownership.
    ``mock.MockAdapter`` shows the pattern (idempotent ``create``, ownership-checked
    ``destroy`` of dependents first).

Registry (``registry.AdapterRegistry``)
    Registers only sealed, approved (approval records bound to the manifest content hash)
    and - when signed - verified manifests; duplicate name+version is a conflict. Lookups
    (``find``, ``get``, ``resolve(AdapterPin)``, ``for_provider``) are sorted and never
    guess a version.

Mock provider (``mock``)
    ``MockProvider`` + ``build_mock_adapters``: deterministic in-memory compute, network,
    physical-lab and telemetry adapters on one inventory (``provider.inventory()``), with
    ``provider.faults.inject(FaultMode.FAIL | TIMEOUT | PARTIAL_CREATE | FAIL_ON_CLEANUP,
    operation=..., nth=...)``.

Conformance (``conformance``)
    ``CONFORMANCE_CHECKS`` + ``run_check(name, make_subject)`` / ``run_conformance``;
    see that module's docstring for how to parametrize it from another package's tests.
"""

from cyberrange.adapters.contract import (
    FAMILY_INTERFACES,
    AccessAdapter,
    Adapter,
    Call,
    ComputeAdapter,
    NetworkAdapter,
    PhysicalLabAdapter,
    TelemetryAdapter,
    TrafficAttackAdapter,
    family_operations,
    receipt_digest,
)
from cyberrange.adapters.errors import (
    CONTRACT_ERROR_CODES,
    AdapterError,
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    ErrorCode,
    ReceiptError,
)
from cyberrange.adapters.manifest import (
    CapabilityManifest,
    CleanupMethod,
    EgressMode,
    EgressRestrictions,
    InputKind,
    InputSchema,
    Locality,
    ManifestApproval,
    ParameterSpec,
    PolicyProfile,
    RetryPolicy,
    RuntimeProfile,
    StopSemantics,
    ToolProfile,
)
from cyberrange.adapters.model import (
    MAX_CONTEXT_TTL,
    AdapterRequest,
    ArtifactRef,
    Effect,
    ErrorInfo,
    ExecutionReceipt,
    HealthCheckResult,
    HealthReport,
    HealthStatus,
    LifecyclePhase,
    LimitsReport,
    LimitValue,
    Observation,
    ProgressReport,
    ProviderResource,
    ReceiptStatus,
    ResourceRef,
    WorkloadContext,
)
from cyberrange.adapters.operations import (
    OPERATIONS,
    UNIVERSAL_OPERATIONS,
    OperationSpec,
    compensation_for,
    get_operation,
    is_operation,
    operations_for,
)
from cyberrange.adapters.registry import AdapterRegistry, ManifestVerifier, RegisteredAdapter
from cyberrange.adapters.store import InMemoryReceiptStore, ReceiptStore, SqliteReceiptStore

__all__ = [
    "CONTRACT_ERROR_CODES",
    "FAMILY_INTERFACES",
    "MAX_CONTEXT_TTL",
    "OPERATIONS",
    "UNIVERSAL_OPERATIONS",
    "AccessAdapter",
    "Adapter",
    "AdapterError",
    "AdapterFailedError",
    "AdapterRegistry",
    "AdapterRejectedError",
    "AdapterRequest",
    "AdapterTimeoutError",
    "ArtifactRef",
    "Call",
    "CapabilityManifest",
    "CleanupMethod",
    "ComputeAdapter",
    "Effect",
    "EgressMode",
    "EgressRestrictions",
    "ErrorCode",
    "ErrorInfo",
    "ExecutionReceipt",
    "HealthCheckResult",
    "HealthReport",
    "HealthStatus",
    "InMemoryReceiptStore",
    "InputKind",
    "InputSchema",
    "LifecyclePhase",
    "LimitValue",
    "LimitsReport",
    "Locality",
    "ManifestApproval",
    "ManifestVerifier",
    "NetworkAdapter",
    "Observation",
    "OperationSpec",
    "ParameterSpec",
    "PhysicalLabAdapter",
    "PolicyProfile",
    "ProgressReport",
    "ProviderResource",
    "ReceiptError",
    "ReceiptStatus",
    "ReceiptStore",
    "RegisteredAdapter",
    "ResourceRef",
    "RetryPolicy",
    "RuntimeProfile",
    "SqliteReceiptStore",
    "StopSemantics",
    "TelemetryAdapter",
    "ToolProfile",
    "TrafficAttackAdapter",
    "WorkloadContext",
    "compensation_for",
    "family_operations",
    "get_operation",
    "is_operation",
    "operations_for",
    "receipt_digest",
]
