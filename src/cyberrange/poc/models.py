"""The POC charter and its parts (plan §7 "POC Readiness", §10.4 step 1, §11 live-fire class).

A :class:`PocCharter` is the agreement a POC runs under: product baseline, topology mode,
scope, permitted test cases, scorecard definition, data handling, duration, safety mode and
stop authority (plan §10.4 step 1), plus the control-class agreements the blueprints check
(fail mode and bypass test for an IPS) and, for live fire, the approved site-to-site route
matrices. It is a frozen fact: approval binds to :meth:`PocCharter.compute_hash`, so any
change is a new charter that needs new approvals.

Nothing here holds a credential: secrets are ``secret://`` references (CLAUDE.md invariant 8),
and the charter admits only synthetic or sanitized data (production data has no value in
:class:`DataClass`, invariant 9).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field, PositiveInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.access import RouteMatrix
from cyberrange.domain import (
    ContentHash,
    ControlClass,
    DomainModel,
    FloatOnly,
    FrozenMap,
    IdPrefix,
    Name,
    RevisionRef,
    SafetyClass,
    SecretRef,
    Text,
    TimeWindow,
    find_forbidden_content,
    prefixed_id,
)
from cyberrange.testcases import TestCaseId

CharterId = prefixed_id(IdPrefix.POC)


def screen_text(**fields: str) -> None:
    """Refuse free text that looks like a credential, key material or a command (invariant 8).

    Raises a pydantic custom error naming only the field, never echoing the value."""
    findings = find_forbidden_content(dict(fields))
    if findings:
        code, path = findings[0]
        raise PydanticCustomError(
            "forbidden_free_text",
            "{field} contains secret-like or command-like content ({code})",
            {"field": str(path), "code": code},
        )


_CHARTER_SAFETY = (SafetyClass.CONTROLLED_VALIDATION, SafetyClass.LIVE_FIRE_POC)


class FailMode(StrEnum):
    """Behaviour of an inline DUT when it fails (plan §7: agreed, never assumed)."""

    FAIL_OPEN = "fail_open"
    FAIL_CLOSED = "fail_closed"


class TopologyMode(StrEnum):
    """How the DUT sits in the topology (plan §7 placement pattern)."""

    PASSIVE_TAP = "passive_tap"
    INLINE_TRANSPARENT = "inline_transparent"
    INLINE_ROUTED = "inline_routed"
    PROXY = "proxy"
    AGENT = "agent"

    @property
    def is_inline(self) -> bool:
        return self in (
            TopologyMode.INLINE_TRANSPARENT,
            TopologyMode.INLINE_ROUTED,
            TopologyMode.PROXY,
        )


ALLOWED_MODES: dict[ControlClass, frozenset[TopologyMode]] = {
    ControlClass.IDS: frozenset({TopologyMode.PASSIVE_TAP}),
    ControlClass.IPS: frozenset({TopologyMode.INLINE_TRANSPARENT, TopologyMode.INLINE_ROUTED}),
    ControlClass.FIREWALL_NGFW: frozenset(
        {TopologyMode.INLINE_TRANSPARENT, TopologyMode.INLINE_ROUTED}
    ),
    ControlClass.DATABASE_FIREWALL: frozenset(
        {
            TopologyMode.INLINE_TRANSPARENT,
            TopologyMode.INLINE_ROUTED,
            TopologyMode.PROXY,
            TopologyMode.AGENT,
            TopologyMode.PASSIVE_TAP,
        }
    ),
    ControlClass.EDR: frozenset({TopologyMode.AGENT}),
}
"""Topology modes each control class may use (plan §7 placement patterns)."""


class DataClass(StrEnum):
    """Data a POC may handle. There is deliberately no production value."""

    SYNTHETIC = "synthetic"
    SANITIZED = "sanitized"


class ScoreMeasure(StrEnum):
    """Scorecard-derived measures a charter can ask for (all come from T07 scorecards)."""

    DETECTION_RATE = "detection_rate"
    PRECISION = "precision"
    FALSE_POSITIVES = "false_positives"
    FALSE_NEGATIVES = "false_negatives"
    ALERT_LATENCY_P95_MS = "alert_latency_p95_ms"
    ENFORCEMENT_LATENCY_P95_MS = "enforcement_latency_p95_ms"
    PACKET_LOSS_RATIO = "packet_loss_ratio"
    TARGET_AVAILABILITY = "target_availability"


class ProductBaseline(DomainModel):
    """The product under test as agreed: what the evidence must record (plan §7)."""

    vendor: Name
    product: Name
    version: Name
    firmware_version: Name
    policy_version: Name
    policy_hash: ContentHash | None = None
    """Hash of the DUT's baseline policy/config; when present, closeout restore must match it."""


class PocScope(DomainModel):
    """What the POC may touch."""

    target_nodes: tuple[Name, ...] = Field(min_length=1)
    """Named, range-owned target nodes; no stimulus may be aimed anywhere else."""
    dut_nodes: tuple[Name, ...] = Field(min_length=1)
    """The device(s) under test: the only nodes a vendor may be given management access to."""
    non_destructive_only: bool = True
    """Only approved non-destructive behaviour (EDR gate)."""

    @field_validator("target_nodes", "dut_nodes")
    @classmethod
    def _sorted_unique(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_node", "a node may be named only once")
        return tuple(sorted(names))


class ScorecardDefinition(DomainModel):
    """The scorecard agreed before any candidate is evaluated (plan §7 design rule)."""

    version: Name
    measures: tuple[ScoreMeasure, ...] = Field(min_length=1)
    thresholds: FrozenMap[Name, FloatOnly] = Field(default_factory=dict)
    """Optional pass thresholds by measure name (informational in the comparison)."""

    @field_validator("measures")
    @classmethod
    def _measures(cls, measures: tuple[ScoreMeasure, ...]) -> tuple[ScoreMeasure, ...]:
        return tuple(sorted(set(measures)))

    @model_validator(mode="after")
    def _thresholds(self) -> ScorecardDefinition:
        unknown = sorted(set(self.thresholds) - {m.value for m in self.measures})
        if unknown:
            raise PydanticCustomError(
                "threshold_not_a_measure",
                "thresholds name measures the scorecard does not define: {names}",
                {"names": ", ".join(unknown)},
            )
        return self


class DataHandling(DomainModel):
    """How data, credentials and retained evidence are handled (plan §7 database gate)."""

    data_class: DataClass
    sanitization_attested_by: Name | None = None
    evidence_retention_days: Annotated[int, Field(ge=1, le=3650)]
    evidence_access: tuple[Name, ...] = Field(min_length=1)
    credential_refs: tuple[SecretRef, ...] = ()
    """References to credentials the POC uses (e.g. database credentials); never values."""
    temporary_secret_refs: tuple[SecretRef, ...] = ()
    """Temporary secrets that closeout must remove (according to the agreement)."""
    temporary_licences: tuple[Name, ...] = ()
    """Temporary licences that closeout must remove."""

    @field_validator("evidence_access", "temporary_licences")
    @classmethod
    def _names(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(names)))

    @field_validator("credential_refs", "temporary_secret_refs")
    @classmethod
    def _refs(cls, refs: tuple[SecretRef, ...]) -> tuple[SecretRef, ...]:
        return tuple(sorted(set(refs), key=lambda r: r.ref))


class BypassTest(DomainModel):
    """The POC-specific bypass test an IPS must pass (plan §7: never assume generic)."""

    path: Name
    """Label of the bypass path under test (hardware bypass NIC, software bypass, ...)."""
    induced_failure: Name
    """What is induced (``power_loss``, ``process_failure``, ``link_down``, ...)."""
    expected: FailMode


class DutAgreements(DomainModel):
    """Control-class agreements the blueprints check."""

    fail_mode: FailMode | None = None
    agreed_by: tuple[Name, ...] = ()
    bypass_test: BypassTest | None = None

    @field_validator("agreed_by")
    @classmethod
    def _agreed(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(names)))


class StopAuthority(DomainModel):
    """The named people who may stop the POC at any time."""

    primary: Name
    deputies: tuple[Name, ...] = ()

    @field_validator("deputies")
    @classmethod
    def _deputies(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(names)))

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted({self.primary, *self.deputies}))


class VendorAccessTerms(DomainModel):
    """Limits on just-in-time vendor management access."""

    max_access_seconds: Annotated[int, Field(ge=60, le=8 * 3600)] = 4 * 3600
    operators: tuple[Name, ...] = ()
    """The vendor operators the charter names. Approvers approve this list as part of the
    charter content (it is in the charter hash); only a party listed here can be recorded as a
    member of a reservation for vendor access. Empty means no vendor operator is named, and
    none can be recorded (fail closed). It is not ``agreements.agreed_by``, which lists who
    agreed the fail mode, not who may operate the device."""

    @field_validator("operators")
    @classmethod
    def _operators(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(names)))


class SiteToSiteRoute(DomainModel):
    """The approved route matrix of one site-to-site link of the topology."""

    link_id: Name
    matrix: RouteMatrix


class PocCharter(DomainModel):
    """The agreement a POC runs under. See the module docstring."""

    id: CharterId  # type: ignore[valid-type]
    tenant: Name
    title: Annotated[str, Field(min_length=1, max_length=200)]
    sponsor: Name
    evaluator: Name
    control_class: ControlClass
    product: ProductBaseline
    topology_mode: TopologyMode
    topology: RevisionRef | None = None
    """The pinned topology revision, when the charter pins one (provisioning must match)."""
    scope: PocScope
    permitted_test_cases: tuple[TestCaseId, ...] = Field(min_length=1)  # type: ignore[valid-type]
    scorecard: ScorecardDefinition
    data_handling: DataHandling
    window: TimeWindow
    """The POC engagement window; nothing runs outside it."""
    max_run_duration_seconds: PositiveInt
    max_rate_pps: PositiveInt | None = None
    safety_mode: SafetyClass
    stop_authority: StopAuthority
    active_operator: Name | None = None
    """The operator with active visibility of every execution (required for live fire)."""
    observe_first: bool = True
    """Run observe-only before enabling enforcement (plan §10.4 safeguards)."""
    observe_waiver_reason: Text = ""
    agreements: DutAgreements = DutAgreements()
    vendor: VendorAccessTerms = VendorAccessTerms()
    route_matrices: tuple[SiteToSiteRoute, ...] = ()
    notes: Text = ""

    @field_validator("permitted_test_cases")
    @classmethod
    def _cases(cls, cases: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(cases)))

    @field_validator("route_matrices")
    @classmethod
    def _routes(cls, routes: tuple[SiteToSiteRoute, ...]) -> tuple[SiteToSiteRoute, ...]:
        links = [r.link_id for r in routes]
        if len(set(links)) != len(links):
            raise PydanticCustomError(
                "duplicate_route_matrix", "a link has at most one route matrix"
            )
        return tuple(sorted(routes, key=lambda r: r.link_id))

    @model_validator(mode="after")
    def _consistent(self) -> PocCharter:
        screen_text(
            title=self.title, notes=self.notes, observe_waiver_reason=self.observe_waiver_reason
        )
        if self.safety_mode not in _CHARTER_SAFETY:
            raise PydanticCustomError(
                "charter_safety_mode",
                "a POC charter is controlled_validation or live_fire_poc, never {mode}",
                {"mode": self.safety_mode.value},
            )
        if self.topology_mode not in ALLOWED_MODES[self.control_class]:
            raise PydanticCustomError(
                "topology_mode_not_allowed",
                "{mode} is not a placement pattern for {control}",
                {"mode": self.topology_mode.value, "control": self.control_class.value},
            )
        if (
            self.data_handling.data_class is DataClass.SANITIZED
            and self.data_handling.sanitization_attested_by is None
        ):
            raise PydanticCustomError(
                "sanitization_unattested", "sanitized data needs a named attestor"
            )
        if not self.observe_first and not self.observe_waiver_reason.strip():
            raise PydanticCustomError(
                "observe_waiver_reason_required",
                "skipping observe-only before enforcement needs a stated reason",
            )
        if self.safety_mode is SafetyClass.LIVE_FIRE_POC:
            if self.active_operator is None:
                raise PydanticCustomError(
                    "active_operator_required", "live fire needs an active operator"
                )
            if not self.route_matrices:
                raise PydanticCustomError(
                    "route_matrix_required", "live fire needs an approved route matrix"
                )
        stoppers = set(self.stop_authority.names)
        for route in self.route_matrices:
            matrix = route.matrix
            if matrix.poc_id != self.id:
                raise PydanticCustomError(
                    "matrix_poc_mismatch", "a route matrix must carry this charter's ID"
                )
            if matrix.tenant != self.tenant:
                raise PydanticCustomError(
                    "matrix_tenant_mismatch", "a route matrix must name the charter's tenant"
                )
            if not self.window.covers(matrix.window):
                raise PydanticCustomError(
                    "matrix_outside_window", "a route matrix window must lie inside the charter's"
                )
            if not set(matrix.stop_authority) <= stoppers:
                raise PydanticCustomError(
                    "matrix_stop_authority",
                    "a route matrix names a stop authority the charter does not",
                )
        return self


__all__ = [
    "ALLOWED_MODES",
    "BypassTest",
    "CharterId",
    "DataClass",
    "DataHandling",
    "DutAgreements",
    "FailMode",
    "PocCharter",
    "PocScope",
    "ProductBaseline",
    "ScoreMeasure",
    "ScorecardDefinition",
    "SiteToSiteRoute",
    "StopAuthority",
    "TopologyMode",
    "VendorAccessTerms",
    "screen_text",
]
