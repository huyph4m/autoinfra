"""IaC runner (task T52; decision D7): realises nodes from approved, digest-pinned definitions.

* :class:`IacRunner` - verifies the definition, runs an :class:`IacEngine` in a private working
  directory, keeps the engine state per tenant, instance and node, and answers every apply or
  destroy with a frozen :class:`IacReceipt`.
* :class:`SimulatedEngine` / :class:`SimulatedInfrastructure` - the deterministic default for every
  gate; interprets declared resources, injects faults, exposes an inspectable inventory.
* ``live`` - OpenTofu, ansible-core and Docker Compose engines running the pinned binary in an
  isolated worker process. **Opt-in only**: nothing in the default gates imports a binary path
  or starts a process (see ``docs/runbooks/iac.md``).
* :class:`StateStore` - in-memory and filesystem; engine state is secret material.
* :class:`EngineRules` - the T43 ``PackageRule`` rejecting command-running constructs and
  unpinned or non-allow-listed providers, modules and collections.
* :class:`IacComputeAdapter` - the runner as a T06 compute adapter (``iac_manifest``).
"""

from cyberrange.iac.adapter import (
    ADAPTER_NAME,
    IAC_ERROR_CODES,
    BindingSource,
    IacComputeAdapter,
    StaticBindings,
    TargetResolver,
    iac_manifest,
)
from cyberrange.iac.engine import (
    CancelToken,
    ConnectionInfo,
    EngineJob,
    EngineOutcome,
    EngineResource,
    IacEngine,
    LiveGate,
    PlannedChange,
    redact,
)
from cyberrange.iac.errors import (
    DefinitionRefusedError,
    EngineCancelled,
    EngineFailure,
    EngineTimeout,
    EngineUnavailableError,
    IacCapacityError,
    IacConnectionError,
    IacError,
    LiveEngineDisabledError,
    StateIntegrityError,
)
from cyberrange.iac.model import (
    IacErrorInfo,
    IacOperation,
    IacReceipt,
    IacStatus,
    ResourceView,
    RunRequest,
    StateKey,
)
from cyberrange.iac.rules import (
    DEFAULT_ALLOWED_COLLECTIONS,
    DEFAULT_ALLOWED_PROVIDERS,
    EngineRules,
)
from cyberrange.iac.runner import (
    IacRunner,
    InMemoryLogSink,
    LogSink,
    PackageSource,
    StorePackageSource,
    VerifiedDefinition,
)
from cyberrange.iac.simulated import (
    SIMULATED_ENGINE,
    SimFaultMode,
    SimResource,
    SimulatedEngine,
    SimulatedInfrastructure,
)
from cyberrange.iac.state import FilesystemStateStore, InMemoryStateStore, StateStore

__all__ = [
    "ADAPTER_NAME",
    "DEFAULT_ALLOWED_COLLECTIONS",
    "DEFAULT_ALLOWED_PROVIDERS",
    "IAC_ERROR_CODES",
    "SIMULATED_ENGINE",
    "BindingSource",
    "CancelToken",
    "ConnectionInfo",
    "DefinitionRefusedError",
    "EngineCancelled",
    "EngineFailure",
    "EngineJob",
    "EngineOutcome",
    "EngineResource",
    "EngineRules",
    "EngineTimeout",
    "EngineUnavailableError",
    "FilesystemStateStore",
    "IacCapacityError",
    "IacComputeAdapter",
    "IacConnectionError",
    "IacEngine",
    "IacError",
    "IacErrorInfo",
    "IacOperation",
    "IacReceipt",
    "IacRunner",
    "IacStatus",
    "InMemoryLogSink",
    "InMemoryStateStore",
    "LiveEngineDisabledError",
    "LiveGate",
    "LogSink",
    "PackageSource",
    "PlannedChange",
    "ResourceView",
    "RunRequest",
    "SimFaultMode",
    "SimResource",
    "SimulatedEngine",
    "SimulatedInfrastructure",
    "StateIntegrityError",
    "StateKey",
    "StateStore",
    "StaticBindings",
    "StorePackageSource",
    "TargetResolver",
    "VerifiedDefinition",
    "iac_manifest",
    "redact",
]
