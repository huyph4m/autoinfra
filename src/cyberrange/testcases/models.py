"""Catalog and mapping models for test cases (plan §6.1).

A :class:`TestCase` is the fine-grained, selectable evaluation unit. It carries one or
more :class:`StimulusRequirement` records that describe *what must happen* — source and
destination roles, protocol or endpoint behaviour, volume, duration, required path and
expected telemetry — independently of the tool that performs it. :class:`BindingRule`
records make tool selection deterministic, explainable and reviewable: a predicate over a
requirement, a preferred engine and its approved fallbacks, and the capability / licence /
safety restrictions a candidate adapter must satisfy.

Everything here is intent and metadata only. A technique is named by its ATT&CK ID, a
profile by a reference name — never a payload, exploit or executable command (CLAUDE.md:
emulation content is metadata only).
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field, PositiveInt, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.adapters import InputKind
from cyberrange.domain import (
    ControlClass,
    DomainModel,
    IdPrefix,
    Name,
    NodeRole,
    NotFoundError,
    SafetyClass,
    Text,
    TransportProtocol,
    prefixed_id,
)

TestCaseId = prefixed_id(IdPrefix.TEST_CASE)

Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.:/-]{0,79}$")]
"""A lowercase capability, telemetry or licence tag, e.g. ``replay`` or ``edr_alert``."""

TechniqueId = Annotated[str, StringConstraints(pattern=r"^T\d{4}(\.\d{3})?$")]
"""An ATT&CK technique identifier, e.g. ``T1082`` (metadata only, never an atomic)."""

OsTag = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,40}$")]
"""An operating-system family, matching :class:`cyberrange.domain.Node` ``os``."""

PortNumber = Annotated[int, Field(ge=1, le=65535)]


class EnforcementMode(StrEnum):
    """Whether the control under test observes or enforces (plan §6.2 step 1)."""

    OBSERVATION = "observation"
    ENFORCEMENT = "enforcement"


class StimulusRequirement(DomainModel):
    """One tool-independent thing the test case needs to happen (plan §6.1).

    The resolver matches it to an adapter through a :class:`BindingRule`; the fields here
    never name a tool. ``input_kind`` is the kind of stimulus (and so the manifest input
    an adapter must accept); ``capabilities`` are capability tags a bound adapter must
    declare. ``source_role`` / ``destination_role`` are logical topology roles the
    resolver maps to nodes. For endpoint behaviour, ``technique_ids`` / ``adversary_profile``
    are references and the destination is the range-owned target.
    """

    id: Name
    input_kind: InputKind
    source_role: NodeRole | None = None
    destination_role: NodeRole | None = None
    protocol: TransportProtocol = TransportProtocol.ANY
    ports: tuple[PortNumber, ...] = ()
    require_inspection: bool = False
    """The source → destination flow must cross the topology's required inspection node."""
    capabilities: tuple[Tag, ...] = ()
    """Capability tags a bound adapter must declare in its manifest."""
    licenses: tuple[Tag, ...] = ()
    """Licence tags a bound adapter must hold."""
    technique_ids: tuple[TechniqueId, ...] = ()
    adversary_profile: Name | None = None
    planner: Name | None = None
    profile: Name | None = None
    """A tool-independent profile reference the run manifest will pin (T14)."""
    target_os: tuple[OsTag, ...] = ()
    """OS families the target endpoints run; a bound adapter must support them."""
    rate_pps: PositiveInt | None = None
    duration_seconds: PositiveInt | None = None
    volume_bytes: PositiveInt | None = None
    snapshot_required: bool = False
    """The target needs a pre-stimulus snapshot (Atomic Red Team safety rule)."""
    expected_telemetry: tuple[Tag, ...] = ()
    description: Text = ""

    @model_validator(mode="after")
    def _ordered(self) -> StimulusRequirement:
        for field, values in (
            ("ports", self.ports),
            ("capabilities", self.capabilities),
            ("licenses", self.licenses),
            ("technique_ids", self.technique_ids),
            ("target_os", self.target_os),
            ("expected_telemetry", self.expected_telemetry),
        ):
            if list(values) != sorted(set(values)):
                raise PydanticCustomError(
                    "unsorted_or_duplicate",
                    "{field} must be sorted and unique",
                    {"field": field},
                )
        if self.rate_pps is not None and self.rate_pps > 100_000_000:
            raise PydanticCustomError("rate_too_high", "rate_pps is implausibly high")
        return self

    @property
    def is_endpoint(self) -> bool:
        """True for endpoint or adversary emulation (the destination must be range-owned)."""
        return self.input_kind in (
            InputKind.ENDPOINT_ACTION,
            InputKind.ATTACK_TECHNIQUE,
            InputKind.ADVERSARY_PROFILE,
        )


class TestCaseVariant(DomainModel):
    """A declared variation of a test case (e.g. a protocol or scale variation)."""

    id: Name
    title: Text
    description: Text = ""
    duration_seconds: PositiveInt | None = None
    """Overrides each requirement's duration when set."""
    rate_pps: PositiveInt | None = None
    """Overrides each requirement's rate ceiling when set."""


class ExpectedObservation(DomainModel):
    """What a qualified run should observe (metadata only; scored by T07)."""

    id: Name
    telemetry: Tag
    """The telemetry source expected to carry it, e.g. ``ids_alert`` or ``edr_alert``."""
    description: Text


class Assertion(DomainModel):
    """A declarative success criterion (intent only; evaluated downstream)."""

    id: Name
    statement: Text


class TestCase(DomainModel):
    """The fine-grained selectable evaluation unit (plan §6.1)."""

    id: TestCaseId  # type: ignore[valid-type]
    title: Text
    objective: Text
    scenario_family: Name
    """Grouping for selection, e.g. ``ips_ngfw``, ``ids``, ``edr``, ``database_firewall``."""
    control_class: ControlClass
    safety_class: SafetyClass
    prerequisites: tuple[Text, ...] = ()
    requirements: tuple[StimulusRequirement, ...] = Field(min_length=1)
    variants: tuple[TestCaseVariant, ...] = Field(min_length=1)
    expected_observations: tuple[ExpectedObservation, ...] = ()
    assertions: tuple[Assertion, ...] = ()
    cleanup: tuple[Text, ...] = ()
    tags: tuple[Name, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> TestCase:
        req_ids = [r.id for r in self.requirements]
        if len(set(req_ids)) != len(req_ids):
            raise PydanticCustomError("duplicate_requirement_id", "requirement ids must be unique")
        var_ids = [v.id for v in self.variants]
        if len(set(var_ids)) != len(var_ids):
            raise PydanticCustomError("duplicate_variant_id", "variant ids must be unique")
        if list(self.tags) != sorted(set(self.tags)):
            raise PydanticCustomError("unsorted_tags", "tags must be sorted and unique")
        return self

    @property
    def default_variant(self) -> TestCaseVariant:
        return self.variants[0]

    def variant(self, variant_id: str) -> TestCaseVariant:
        for variant in self.variants:
            if variant.id == variant_id:
                return variant
        raise NotFoundError(
            f"test case {self.id} has no variant {variant_id}",
            code="variant_not_found",
            details={"test_case": self.id, "variant": variant_id},
        )

    @property
    def required_roles(self) -> tuple[NodeRole, ...]:
        """Logical roles the topology must provide, sorted."""
        roles: set[NodeRole] = set()
        for req in self.requirements:
            if req.source_role is not None:
                roles.add(req.source_role)
            if req.destination_role is not None:
                roles.add(req.destination_role)
        return tuple(sorted(roles, key=lambda r: r.value))


class BindingPredicate(DomainModel):
    """When a :class:`BindingRule` applies to a requirement (plan §6.1 predicate)."""

    input_kind: InputKind | None = None
    capabilities: tuple[Tag, ...] = ()
    """Every tag here must be among the requirement's capabilities."""
    control_class: ControlClass | None = None
    scenario_family: Name | None = None

    def matches(self, requirement: StimulusRequirement, test_case: TestCase) -> bool:
        if self.input_kind is not None and requirement.input_kind is not self.input_kind:
            return False
        if not set(self.capabilities) <= set(requirement.capabilities):
            return False
        if self.control_class is not None and test_case.control_class is not self.control_class:
            return False
        return not (
            self.scenario_family is not None and test_case.scenario_family != self.scenario_family
        )


class BindingRule(DomainModel):
    """A deterministic mapping from a requirement to a preferred engine and fallbacks.

    ``preferred`` and ``fallbacks`` name adapters; the resolver resolves each name against
    the registry (never a hard-coded tool in resolver logic) and keeps only approved,
    capable, eligible candidates. ``complement`` is the §6.3 "typical complement" — purely
    informational, not selected here.
    """

    id: Name
    description: Text = ""
    predicate: BindingPredicate
    preferred: Name
    fallbacks: tuple[Name, ...] = ()
    complement: Name | None = None
    required_capabilities: tuple[Tag, ...] = ()
    """Capability tags a candidate adapter must declare (beyond the requirement's)."""
    required_licenses: tuple[Tag, ...] = ()
    max_safety_class: SafetyClass | None = None
    """A candidate whose manifest safety class exceeds this is rejected."""

    @model_validator(mode="after")
    def _consistent(self) -> BindingRule:
        if self.preferred in self.fallbacks:
            raise PydanticCustomError(
                "preferred_in_fallbacks", "the preferred engine is also listed as a fallback"
            )
        if len(set(self.fallbacks)) != len(self.fallbacks):
            raise PydanticCustomError("duplicate_fallback", "a fallback engine is listed twice")
        return self

    @property
    def candidates(self) -> tuple[str, ...]:
        """Adapter names in preference order: the preferred engine then its fallbacks."""
        return (self.preferred, *self.fallbacks)

    def matches(self, requirement: StimulusRequirement, test_case: TestCase) -> bool:
        return self.predicate.matches(requirement, test_case)
