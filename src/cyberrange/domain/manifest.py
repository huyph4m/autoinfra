"""Run manifest (plan §4.2, §6.1, §9): the immutable execution and evidence record.

Two digests are defined:

* :meth:`RunManifest.compute_hash` - everything except ``approvals`` and ``signature``.
  This is what approvers approve; every attached :class:`ApprovalRecord` must carry it as
  ``subject_hash``, so changing any pinned field voids the approvals.
* :meth:`RunManifest.signing_hash` - everything except ``signature`` (approvals included).
  This is what the run controller's ``Signer`` signs.
"""

from __future__ import annotations

from typing import Annotated, ClassVar, Literal

from pydantic import Field, NonNegativeInt, PositiveInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain.common import (
    ApprovalId,
    ConfigValue,
    ContentHash,
    DomainModel,
    EntityId,
    FrozenMap,
    Name,
    ReservationId,
    RunId,
    SecretRef,
    UtcDatetime,
    canonical_hash,
    check_no_secrets,
)
from cyberrange.domain.enums import AdapterFamily, ControlClass, RunPhase, SafetyClass
from cyberrange.domain.reservation import TimeWindow
from cyberrange.domain.roles import RoleRef

Version = Annotated[str, Field(min_length=1, max_length=100)]


class RevisionRef(DomainModel):
    """A pinned, approved revision of a topology or test case."""

    id: EntityId
    number: PositiveInt
    content_hash: ContentHash


class AdapterPin(DomainModel):
    """An adapter and the exact version (and capability-manifest digest) used."""

    name: Name
    version: Version
    family: AdapterFamily
    manifest_hash: ContentHash


class ProfilePin(DomainModel):
    """A traffic/emulation profile reference (identifiers only, never content)."""

    adapter: Name
    name: Name
    version: Version
    content_hash: ContentHash | None = None


class RunLimits(DomainModel):
    """Safety budgets for the stimulus. Duration is always bounded."""

    max_duration_seconds: PositiveInt
    max_rate_pps: PositiveInt | None = None
    max_bandwidth_mbps: PositiveInt | None = None
    max_volume_bytes: PositiveInt | None = None
    max_concurrent_sessions: PositiveInt | None = None


class PolicyRef(DomainModel):
    """The policy bundle version the run was evaluated against."""

    version: Version
    content_hash: ContentHash


class ApprovalRecord(DomainModel):
    """An approval bound to the content hash of the manifest it approves."""

    approval_id: ApprovalId
    approver: Name
    approver_role: RoleRef
    decided_at: UtcDatetime
    expires_at: UtcDatetime | None = None
    subject_hash: ContentHash


class PhasePlan(DomainModel):
    phase: RunPhase
    duration_seconds: PositiveInt


class RunSchedule(DomainModel):
    """When the run may execute and the planned phase timeline."""

    window: TimeWindow
    phases: tuple[PhasePlan, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _phases(self) -> RunSchedule:
        orders = [p.phase.order for p in self.phases]
        if orders != sorted(set(orders)):
            raise PydanticCustomError("phase_order", "phases must be unique and in timeline order")
        total = sum(p.duration_seconds for p in self.phases)
        if total > self.window.duration.total_seconds():
            raise PydanticCustomError(
                "phases_exceed_window", "planned phases do not fit in the schedule window"
            )
        return self


class ManifestSignature(DomainModel):
    """A signature over :meth:`RunManifest.signing_hash`, keyed by a secret reference."""

    algorithm: Annotated[str, Field(pattern=r"^[a-z0-9-]{2,32}$")]
    key_ref: SecretRef
    value: Annotated[str, Field(pattern=r"^[0-9a-f]{16,1024}$")]


class RunManifest(DomainModel):
    """Frozen record of everything that determines a run."""

    hash_exclude: ClassVar[frozenset[str]] = frozenset({"approvals", "signature"})

    schema_version: Literal[1] = 1
    run_id: RunId
    tenant: Name
    reservation_id: ReservationId
    correlation_id: EntityId
    safety_class: SafetyClass
    control_class: ControlClass | None = None
    topology: RevisionRef
    test_case: RevisionRef
    test_case_variant: Name | None = None
    stimulus_plan_hash: ContentHash
    targets: tuple[Name, ...] = ()
    """Named range-owned target nodes."""
    adapters: tuple[AdapterPin, ...] = Field(min_length=1)
    profiles: tuple[ProfilePin, ...] = ()
    seed: NonNegativeInt
    parameters: FrozenMap[Name, ConfigValue] = Field(default_factory=dict)
    limits: RunLimits
    policy: PolicyRef
    schedule: RunSchedule
    stop_authority: Name | None = None
    created_at: UtcDatetime
    approvals: tuple[ApprovalRecord, ...] = ()
    signature: ManifestSignature | None = None

    @field_validator("parameters")
    @classmethod
    def _no_secrets(cls, value: dict[str, object]) -> dict[str, object]:
        return check_no_secrets(value)

    @field_validator("targets")
    @classmethod
    def _targets(cls, targets: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(targets)))

    @field_validator("adapters")
    @classmethod
    def _adapters(cls, adapters: tuple[AdapterPin, ...]) -> tuple[AdapterPin, ...]:
        names = [a.name for a in adapters]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_adapter", "each adapter may be pinned once")
        return tuple(sorted(adapters, key=lambda a: a.name))

    @field_validator("profiles")
    @classmethod
    def _profiles(cls, profiles: tuple[ProfilePin, ...]) -> tuple[ProfilePin, ...]:
        return tuple(sorted(profiles, key=lambda p: (p.adapter, p.name, p.version)))

    @field_validator("approvals")
    @classmethod
    def _approvals(cls, approvals: tuple[ApprovalRecord, ...]) -> tuple[ApprovalRecord, ...]:
        return tuple(sorted(approvals, key=lambda a: a.approval_id))

    @model_validator(mode="after")
    def _consistent(self) -> RunManifest:
        if self.safety_class is SafetyClass.PROHIBITED:
            raise PydanticCustomError(
                "prohibited_safety_class", "prohibited scenarios can never be manifested"
            )
        if self.safety_class >= SafetyClass.CONTROLLED_VALIDATION and not self.targets:
            raise PydanticCustomError(
                "named_target_required", "controlled validation and above need named targets"
            )
        if self.safety_class is SafetyClass.LIVE_FIRE_POC and self.stop_authority is None:
            raise PydanticCustomError(
                "stop_authority_required", "live-fire POC runs need a named stop authority"
            )
        pinned = {a.name for a in self.adapters}
        for profile in self.profiles:
            if profile.adapter not in pinned:
                raise PydanticCustomError(
                    "profile_adapter_not_pinned",
                    "profile {profile} references unpinned adapter {adapter}",
                    {"profile": profile.name, "adapter": profile.adapter},
                )
        if self.limits.max_duration_seconds > self.schedule.window.duration.total_seconds():
            raise PydanticCustomError(
                "limits_exceed_window", "the duration budget exceeds the schedule window"
            )
        subject = self.compute_hash()
        for approval in self.approvals:
            if approval.subject_hash != subject:
                raise PydanticCustomError(
                    "approval_hash_mismatch",
                    "approval {approval} was given for different manifest content",
                    {"approval": approval.approval_id},
                )
        return self

    def signing_hash(self) -> str:
        """Digest covering everything except the signature (approvals included)."""
        return canonical_hash(
            {name: getattr(self, name) for name in type(self).model_fields if name != "signature"}
        )

    def with_approvals(self, *approvals: ApprovalRecord) -> RunManifest:
        """A copy with ``approvals`` added. Each must be bound to :meth:`compute_hash`."""
        return self.evolve(approvals=(*self.approvals, *approvals), signature=None)

    def with_signature(self, signature: ManifestSignature) -> RunManifest:
        return self.evolve(signature=signature)
