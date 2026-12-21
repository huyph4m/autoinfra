"""Domain models for custom-node in-OS customization (Option 1: Pre-Script, Option 2: AI Agent).

All models are frozen ``DomainModel`` instances (``extra="forbid"``) with strict bounds
and zero raw secrets (safety invariants 1, 8, 9, 13, 14).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import Field, NonNegativeInt, PositiveInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    FrozenMap,
    Name,
    SecretRef,
    Text,
    UtcDatetime,
    canonical_hash,
)

OS_CUSTOMIZATION_FILE = "iac/os-customization.yaml"
"""Canonical path inside a ``DefinitionPackage`` where the OS customization spec lives."""

MAX_SCRIPT_BYTES = 32 * 1024
MAX_SCRIPT_LINES = 500
MAX_INSTRUCTION_CHARS = 4000
MAX_VERIFY_CHECKS = 20
MAX_AI_STEPS = 16
MAX_ENV_REFS = 32

_SAFE_USER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
_SAFE_WORKDIR = re.compile(r"^(/[A-Za-z0-9_./-]{0,200}|[A-Za-z]:\\[A-Za-z0-9_.\\ -]{0,200})$")
_ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class OsCustomizationMode(StrEnum):
    """How a custom node customizes the guest OS after VM creation."""

    NONE = "none"
    PRE_SCRIPT = "pre_script"
    AI_AGENT = "ai_agent"


class GuestOsFamily(StrEnum):
    """Target guest OS family inside the created VM."""

    LINUX = "linux"
    WINDOWS = "windows"


class ScriptInterpreter(StrEnum):
    """Supported guest script interpreters for Option 1 (Pre-Script)."""

    BASH = "bash"
    SH = "sh"
    POWERSHELL = "powershell"
    CLOUD_INIT = "cloud_init"


class AiCapability(StrEnum):
    """Allow-listed guest OS customization capabilities for Option 2 (AI Agent)."""

    PACKAGES = "packages"
    SERVICES = "services"
    USERS = "users"
    FILES = "files"
    FIREWALL = "firewall"
    HARDENING = "hardening"
    NETWORKING = "networking"
    OBSERVABILITY = "observability"
    WEB_APP = "web_app"
    CONTAINERS = "containers"


DEFAULT_AI_CAPABILITIES: tuple[AiCapability, ...] = (
    AiCapability.PACKAGES,
    AiCapability.SERVICES,
    AiCapability.USERS,
    AiCapability.FILES,
    AiCapability.FIREWALL,
    AiCapability.HARDENING,
    AiCapability.OBSERVABILITY,
    AiCapability.WEB_APP,
)


class AiProviderMode(StrEnum):
    """Execution engine for the Option 2 AI Agent planner."""

    DETERMINISTIC = "deterministic"
    """Built-in offline deterministic customization planner (default; zero external calls)."""
    LIVE_LLM = "live_llm"
    """Explicit opt-in live LLM provider (gated by environment & secret ref)."""


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class FindingSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class CustomizationFinding(DomainModel):
    """One safety or validation diagnostic (never echoes secrets or raw payloads)."""

    code: Name
    severity: FindingSeverity = FindingSeverity.ERROR
    message: Text
    line: PositiveInt | None = None


class ScriptValidationResult(DomainModel):
    """Result of screening an Option 1 pre-script."""

    ok: bool
    os_family: GuestOsFamily
    interpreter: ScriptInterpreter
    script_digest: str
    line_count: NonNegativeInt
    byte_length: NonNegativeInt
    findings: tuple[CustomizationFinding, ...] = ()


class VerifyCheck(DomainModel):
    """Declarative post-customization verification check run inside the guest."""

    kind: Annotated[
        str,
        Field(
            pattern=r"^(service_active|port_listening|file_exists|package_installed|user_exists|command_exit_zero)$"
        ),
    ]
    target: Annotated[str, Field(min_length=1, max_length=200)]
    description: Text = ""


class PreScriptSpec(DomainModel):
    """Option 1 specification: user-supplied pre-script run inside the guest OS on VM creation."""

    os_family: GuestOsFamily = GuestOsFamily.LINUX
    interpreter: ScriptInterpreter = ScriptInterpreter.BASH
    script: Annotated[str, Field(min_length=1, max_length=MAX_SCRIPT_BYTES)]
    timeout_seconds: Annotated[int, Field(ge=10, le=1800)] = 300
    run_as: str | None = Field(default=None, max_length=64)
    working_dir: str | None = Field(default=None, max_length=220)
    env_refs: FrozenMap[str, SecretRef] = Field(default_factory=dict)
    verify_checks: tuple[VerifyCheck, ...] = ()

    @field_validator("run_as")
    @classmethod
    def _validate_run_as(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not _SAFE_USER.match(value):
            raise PydanticCustomError("invalid_run_as", "run_as must be a safe OS username")
        return value

    @field_validator("working_dir")
    @classmethod
    def _validate_workdir(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if ".." in value.split("/") or ".." in value.split("\\") or not _SAFE_WORKDIR.match(value):
            raise PydanticCustomError(
                "invalid_working_dir", "working_dir must be a safe absolute path without '..'"
            )
        return value

    @field_validator("env_refs")
    @classmethod
    def _validate_env_refs(cls, refs: FrozenMap[str, str]) -> FrozenMap[str, str]:
        if len(refs) > MAX_ENV_REFS:
            raise PydanticCustomError("too_many_env_refs", "too many environment secret references")
        for key in refs:
            if not _ENV_KEY.match(key):
                raise PydanticCustomError(
                    "invalid_env_key", "environment variable name must be UPPER_SNAKE_CASE"
                )
        return refs

    @field_validator("verify_checks")
    @classmethod
    def _validate_checks(cls, checks: tuple[VerifyCheck, ...]) -> tuple[VerifyCheck, ...]:
        if len(checks) > MAX_VERIFY_CHECKS:
            raise PydanticCustomError("too_many_verify_checks", "too many verification checks")
        return checks

    @model_validator(mode="after")
    def _check_os_interpreter(self) -> PreScriptSpec:
        if self.os_family is GuestOsFamily.WINDOWS and self.interpreter in {
            ScriptInterpreter.BASH,
            ScriptInterpreter.SH,
            ScriptInterpreter.CLOUD_INIT,
        }:
            raise PydanticCustomError(
                "incompatible_interpreter",
                f"interpreter {self.interpreter.value!r} is not supported on Windows guests",
            )
        return self

    @property
    def script_digest(self) -> str:
        return canonical_hash({"interpreter": self.interpreter.value, "script": self.script})


class AiPlanStep(DomainModel):
    """One declarative OS customization step synthesized by the Option 2 AI Agent."""

    step_id: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")]
    order: PositiveInt
    title: Annotated[str, Field(min_length=1, max_length=160)]
    capability: AiCapability
    rationale: Annotated[str, Field(min_length=1, max_length=400)]
    target_os: GuestOsFamily
    interpreter: ScriptInterpreter
    action_script: Annotated[str, Field(min_length=1, max_length=8192)]
    verify_check: VerifyCheck
    risk_level: RiskLevel = RiskLevel.LOW


class AiCustomizationPlan(DomainModel):
    """Human-reviewable OS customization plan synthesized by the Option 2 AI Agent."""

    os_family: GuestOsFamily
    provider_mode: AiProviderMode
    model_used: Annotated[str, Field(min_length=1, max_length=120)]
    instruction_digest: str
    summary: Annotated[str, Field(min_length=1, max_length=600)]
    allowed_capabilities: tuple[AiCapability, ...]
    steps: tuple[AiPlanStep, ...]
    warnings: tuple[Text, ...] = ()
    plan_digest: str

    @field_validator("steps")
    @classmethod
    def _check_step_limit(cls, steps: tuple[AiPlanStep, ...]) -> tuple[AiPlanStep, ...]:
        if not steps:
            raise PydanticCustomError("empty_ai_plan", "AI plan must contain at least one step")
        if len(steps) > MAX_AI_STEPS:
            raise PydanticCustomError("ai_plan_too_large", "AI plan exceeds maximum step count")
        return steps


class AiAgentSpec(DomainModel):
    """Option 2: AI Agent customizes the guest OS from user natural-language instruction."""

    os_family: GuestOsFamily = GuestOsFamily.LINUX
    instruction: Annotated[str, Field(min_length=10, max_length=MAX_INSTRUCTION_CHARS)]
    allowed_capabilities: tuple[AiCapability, ...] = DEFAULT_AI_CAPABILITIES
    max_iterations: Annotated[int, Field(ge=1, le=10)] = 5
    timeout_seconds: Annotated[int, Field(ge=30, le=1800)] = 600
    provider_mode: AiProviderMode = AiProviderMode.DETERMINISTIC
    model_hint: Annotated[str, Field(min_length=1, max_length=120)] = "cyberrange-os-agent-v1"
    approved_plan: AiCustomizationPlan | None = None

    @field_validator("allowed_capabilities")
    @classmethod
    def _unique_caps(cls, caps: tuple[AiCapability, ...]) -> tuple[AiCapability, ...]:
        if not caps:
            raise PydanticCustomError(
                "empty_capabilities", "at least one allowed capability must be selected"
            )
        return tuple(sorted(set(caps), key=lambda c: c.value))

    @property
    def instruction_digest(self) -> str:
        return canonical_hash(
            {
                "os_family": self.os_family.value,
                "instruction": self.instruction.strip(),
                "allowed_capabilities": [c.value for c in self.allowed_capabilities],
            }
        )


class OsCustomizationSummary(DomainModel):
    """Secret-free public summary exposed in Templates Gallery and Designer Palette."""

    mode: OsCustomizationMode = OsCustomizationMode.NONE
    os_family: GuestOsFamily = GuestOsFamily.LINUX
    interpreter: ScriptInterpreter | None = None
    script_digest: str | None = None
    line_count: NonNegativeInt | None = None
    verify_check_count: NonNegativeInt = 0
    provider_mode: AiProviderMode | None = None
    model_hint: str | None = None
    allowed_capabilities: tuple[AiCapability, ...] = ()
    planned_step_count: NonNegativeInt = 0
    plan_digest: str | None = None
    instruction_preview: str | None = None


class OsCustomizationSpec(DomainModel):
    """Top-level OS customization document stored in ``iac/os-customization.yaml``."""

    schema_version: Annotated[int, Field(ge=1, le=1)] = 1
    mode: OsCustomizationMode = OsCustomizationMode.NONE
    os_family: GuestOsFamily = GuestOsFamily.LINUX
    pre_script: PreScriptSpec | None = None
    ai_agent: AiAgentSpec | None = None

    @model_validator(mode="after")
    def _validate_mode_payload(self) -> OsCustomizationSpec:
        if self.mode is OsCustomizationMode.NONE:
            if self.pre_script is not None or self.ai_agent is not None:
                raise PydanticCustomError(
                    "unexpected_customization_payload",
                    "mode 'none' must not include pre_script or ai_agent configuration",
                )
        elif self.mode is OsCustomizationMode.PRE_SCRIPT:
            if self.pre_script is None:
                raise PydanticCustomError(
                    "pre_script_required", "mode 'pre_script' requires pre_script configuration"
                )
            if self.ai_agent is not None:
                raise PydanticCustomError(
                    "conflicting_customization_mode",
                    "mode 'pre_script' cannot also specify ai_agent",
                )
            if self.pre_script.os_family is not self.os_family:
                raise PydanticCustomError(
                    "os_family_mismatch", "pre_script.os_family must match spec.os_family"
                )
        elif self.mode is OsCustomizationMode.AI_AGENT:
            if self.ai_agent is None:
                raise PydanticCustomError(
                    "ai_agent_required", "mode 'ai_agent' requires ai_agent configuration"
                )
            if self.pre_script is not None:
                raise PydanticCustomError(
                    "conflicting_customization_mode",
                    "mode 'ai_agent' cannot also specify pre_script",
                )
            if self.ai_agent.os_family is not self.os_family:
                raise PydanticCustomError(
                    "os_family_mismatch", "ai_agent.os_family must match spec.os_family"
                )
        return self

    def summary(self) -> OsCustomizationSummary:
        if self.mode is OsCustomizationMode.PRE_SCRIPT and self.pre_script is not None:
            return OsCustomizationSummary(
                mode=self.mode,
                os_family=self.os_family,
                interpreter=self.pre_script.interpreter,
                script_digest=self.pre_script.script_digest,
                line_count=len(self.pre_script.script.splitlines()),
                verify_check_count=len(self.pre_script.verify_checks),
            )
        if self.mode is OsCustomizationMode.AI_AGENT and self.ai_agent is not None:
            preview = " ".join(self.ai_agent.instruction.strip().split())
            if len(preview) > 140:
                preview = preview[:137] + "..."
            plan = self.ai_agent.approved_plan
            return OsCustomizationSummary(
                mode=self.mode,
                os_family=self.os_family,
                provider_mode=self.ai_agent.provider_mode,
                model_hint=self.ai_agent.model_hint,
                allowed_capabilities=self.ai_agent.allowed_capabilities,
                planned_step_count=len(plan.steps) if plan is not None else 0,
                plan_digest=plan.plan_digest if plan is not None else None,
                instruction_preview=preview,
            )
        return OsCustomizationSummary(mode=OsCustomizationMode.NONE, os_family=self.os_family)


class GuestStepExecution(DomainModel):
    """Observed execution trace for one guest customization step."""

    step_id: Annotated[str, Field(min_length=1, max_length=80)]
    title: Annotated[str, Field(min_length=1, max_length=200)]
    phase: Annotated[str, Field(min_length=1, max_length=40)]
    status: Annotated[str, Field(pattern=r"^(succeeded|failed|skipped)$")]
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    verified: bool = True
    duration_ms: NonNegativeInt = 0
    changes: tuple[str, ...] = ()


class AiAgentTurn(DomainModel):
    """One closed-loop iteration (observe -> plan -> apply -> verify) of the AI Agent."""

    iteration: PositiveInt
    phase: Annotated[str, Field(pattern=r"^(observe|plan|apply|verify|reconcile)$")]
    summary: Annotated[str, Field(min_length=1, max_length=500)]
    planned_step_ids: tuple[str, ...] = ()
    applied_step_ids: tuple[str, ...] = ()
    verified_step_ids: tuple[str, ...] = ()
    status: Annotated[str, Field(pattern=r"^(succeeded|failed|continued)$")] = "succeeded"


class CustomizationExecutionReport(DomainModel):
    """Complete, secret-free audit record of an in-OS customization run on a created VM."""

    execution_id: Annotated[str, Field(min_length=1, max_length=80)]
    reservation_id: Annotated[str, Field(min_length=1, max_length=80)]
    instance_id: str | None = None
    tenant: Name
    node_id: Name
    definition_id: Name
    definition_version: str
    definition_digest: str
    mode: OsCustomizationMode
    os_family: GuestOsFamily
    transport: Annotated[str, Field(min_length=1, max_length=60)]
    status: Annotated[str, Field(pattern=r"^(succeeded|failed)$")]
    started_at: UtcDatetime
    finished_at: UtcDatetime
    duration_ms: NonNegativeInt = 0
    interpreter: ScriptInterpreter | None = None
    ai_provider: AiProviderMode | None = None
    ai_model: str | None = None
    plan_digest: str | None = None
    steps: tuple[GuestStepExecution, ...] = ()
    ai_turns: tuple[AiAgentTurn, ...] = ()
    summary: Annotated[str, Field(min_length=1, max_length=600)]
    error_code: str | None = None
    error_message: str | None = None
