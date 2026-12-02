"""POC charter, control-class blueprints and bake-off (task T15; plan §7, §10.4, §11).

Public surface (import from ``cyberrange.poc``)
    * **Charter** - :class:`PocCharter` (and :class:`PocScope`, :class:`ProductBaseline`,
      :class:`ScorecardDefinition`, :class:`DataHandling`, :class:`DutAgreements`,
      :class:`StopAuthority`, :class:`SiteToSiteRoute`, ...); :class:`CharterService`
      (``create``, ``submit``, ``approve``, ``reject``, ``revoke``, ``decision``,
      ``require_approved``, ``bind_reservation``, ``approved_charter_for_reservation``,
      ``safety_decision``/``require_safe``). Approval is the T03 ``ApprovalService``, bound to
      the charter's content hash and re-evaluated on every use.
    * **Blueprints** - :data:`BLUEPRINTS` / :func:`blueprint_for` / :func:`evaluate_gate`:
      per control class, the plan §7 row and its executable special-gate checks
      (:class:`GateStage` ``DESIGN`` < ``NEGATIVE_STIMULUS`` < ``ENFORCEMENT``).
    * **Sessions** - :class:`PocSessionService` (``authorize_provisioning``, ``record_baseline``,
      ``record_observations``, ``enforcement_gate``, ``request_enforcement``,
      ``enable_enforcement``, ``request_run``, ``start_run``, ``sync_run``),
      :class:`PocProvisioner` (wraps the T13 lifecycle).
    * **Bake-off** - :class:`BakeOffService` (``prepare``, ``compare``), :func:`pinned_inputs`.
    * **Vendor access** - :class:`VendorAccessService` (``request_access``, ``approve``,
      ``activate``, ``check``, ``revoke``, ``revoke_all``, ``sweep_expired``).
    * **Closeout** - :class:`CloseoutService` (the six-step checklist).
    * **Route matrices** - :class:`CharterRouteMatrixSource`, the production
      ``RouteMatrixSource`` for the compiler: reads the approved charter, fails closed.
    * **Stores** - :class:`PocStore` with :class:`InMemoryPocStore` and :class:`SqlitePocStore`.
"""

from cyberrange.poc.bakeoff import (
    BakeOffCandidate,
    BakeOffPreparation,
    BakeOffReport,
    BakeOffService,
    BakeOffSpec,
    CandidateResult,
    CandidateRun,
    PinnedInputs,
    differing_fields,
    pinned_inputs,
)
from cyberrange.poc.blueprints import (
    BLUEPRINTS,
    BusinessBaselineResult,
    BypassTestResult,
    ControlBlueprint,
    GateCheck,
    GateContext,
    GateFinding,
    GateObservations,
    GateResult,
    GateStage,
    blueprint_for,
    evaluate_gate,
)
from cyberrange.poc.charter import (
    CHARTER_APPROVER_ROLES,
    CharterService,
)
from cyberrange.poc.closeout import CloseoutService, RestoreReceipt
from cyberrange.poc.errors import (
    AttestationDeniedError,
    BakeOffRefusedError,
    CharterConflictError,
    CharterNotApprovedError,
    CharterNotFoundError,
    CloseoutIncompleteError,
    EvidenceNotValidError,
    OutsideCharterError,
    PinMismatchError,
    PocError,
    PocGateError,
    PocGuardUnavailableError,
    VendorAccessDeniedError,
)
from cyberrange.poc.models import (
    ALLOWED_MODES,
    BypassTest,
    CharterId,
    DataClass,
    DataHandling,
    DutAgreements,
    FailMode,
    PocCharter,
    PocScope,
    ProductBaseline,
    ScorecardDefinition,
    ScoreMeasure,
    SiteToSiteRoute,
    StopAuthority,
    TopologyMode,
    VendorAccessTerms,
)
from cyberrange.poc.records import (
    REQUIRED_BASELINE_CHECKS,
    BaselineCheck,
    BaselineReading,
    BaselineRecord,
    CharterRecord,
    CloseoutEntry,
    CloseoutRecord,
    CloseoutStep,
    EnforcementRecord,
    PocSession,
    ReservationBinding,
    SessionRun,
    VendorGrant,
    VendorGrantStatus,
)
from cyberrange.poc.routes import CharterRouteMatrixSource
from cyberrange.poc.session import PocProvisioner, PocSessionService, is_negative
from cyberrange.poc.store import InMemoryPocStore, PocStore, SqlitePocStore
from cyberrange.poc.vendor import (
    VendorAccessService,
    VendorTargetRef,
    management_boundary,
    scope_violations,
)

__all__ = [
    "ALLOWED_MODES",
    "BLUEPRINTS",
    "CHARTER_APPROVER_ROLES",
    "REQUIRED_BASELINE_CHECKS",
    "AttestationDeniedError",
    "BakeOffCandidate",
    "BakeOffPreparation",
    "BakeOffRefusedError",
    "BakeOffReport",
    "BakeOffService",
    "BakeOffSpec",
    "BaselineCheck",
    "BaselineReading",
    "BaselineRecord",
    "BusinessBaselineResult",
    "BypassTest",
    "BypassTestResult",
    "CandidateResult",
    "CandidateRun",
    "CharterConflictError",
    "CharterId",
    "CharterNotApprovedError",
    "CharterNotFoundError",
    "CharterRecord",
    "CharterRouteMatrixSource",
    "CharterService",
    "CloseoutEntry",
    "CloseoutIncompleteError",
    "CloseoutRecord",
    "CloseoutService",
    "CloseoutStep",
    "ControlBlueprint",
    "DataClass",
    "DataHandling",
    "DutAgreements",
    "EnforcementRecord",
    "EvidenceNotValidError",
    "FailMode",
    "GateCheck",
    "GateContext",
    "GateFinding",
    "GateObservations",
    "GateResult",
    "GateStage",
    "InMemoryPocStore",
    "OutsideCharterError",
    "PinMismatchError",
    "PinnedInputs",
    "PocCharter",
    "PocError",
    "PocGateError",
    "PocGuardUnavailableError",
    "PocProvisioner",
    "PocScope",
    "PocSession",
    "PocSessionService",
    "PocStore",
    "ProductBaseline",
    "ReservationBinding",
    "RestoreReceipt",
    "ScoreMeasure",
    "ScorecardDefinition",
    "SessionRun",
    "SiteToSiteRoute",
    "SqlitePocStore",
    "StopAuthority",
    "TopologyMode",
    "VendorAccessDeniedError",
    "VendorAccessService",
    "VendorAccessTerms",
    "VendorGrant",
    "VendorGrantStatus",
    "VendorTargetRef",
    "blueprint_for",
    "differing_fields",
    "evaluate_gate",
    "is_negative",
    "management_boundary",
    "pinned_inputs",
    "scope_violations",
]
