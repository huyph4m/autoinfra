"""Custom Node & In-OS Customization API routes for the Templates Gallery.

Supports creating custom nodes (registered as real, digest-pinned :class:`DefinitionPackage`
entries in :class:`DefinitionRegistry`) with two in-OS customization mechanisms executed when
a VM is created:

* **Option 1 (Pre-Script):** user supplies a screened ``bash`` / ``sh`` / ``powershell`` /
  ``cloud_init`` pre-script + optional declarative verification checks.
* **Option 2 (AI Agent):** user supplies a natural-language customization instruction +
  allow-listed OS capabilities; the AI Agent synthesizes an auditable, safety-screened
  customization plan and runs a closed-loop observe -> plan -> apply -> verify cycle on VM
  creation.

Authorisation & Safety:
* Reads require ``catalog.view`` or a definition permission and are tenant-scoped (Invariant 16).
* Creating custom nodes requires ``definition.manage`` (checked by ``DefinitionRegistry``).
* Full script / AI plan details are returned only to callers holding ``definition.manage`` or
  ``definition.approve`` (matching ``/definitions`` rules).
* Approval remains a separate second-identity act through ``POST /definitions/{id}/approve``
  (Invariant 11).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, entity_id
from cyberrange.api.pagination import ListQueryDep, ListSpec, dict_sorts, paginate
from cyberrange.catalog import DefinitionRegistry, record_view
from cyberrange.domain import DefinitionStatus, IdPrefix, NodeType, PortType, Visibility
from cyberrange.os_customization import (
    DEFAULT_AI_CAPABILITIES,
    MAX_INSTRUCTION_CHARS,
    MAX_SCRIPT_BYTES,
    AiAgentSpec,
    AiCapability,
    AiCustomizationPlan,
    AiProviderMode,
    GuestOsFamily,
    OsCustomizationMode,
    OsCustomizationSpec,
    PreScriptSpec,
    ScriptInterpreter,
    VerifyCheck,
    build_custom_node_manifest_and_files,
    detail_record_customization,
    screen_pre_script,
    summarize_record_customization,
)
from cyberrange.policy import Action

router = APIRouter(prefix="/custom-nodes", tags=["custom-nodes"])


def _gate(g: Gate, registry: DefinitionRegistry) -> None:
    if registry.can_manage(g.principal) or registry.can_approve(g.principal):
        return
    g.require(Action.CATALOG_VIEW, resource_type="definition")


def _record_id(raw: str) -> str:
    return entity_id("definition", raw, IdPrefix.NODE_DEFINITION)


class PortInput(m.StrictRequest):
    id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
    type: PortType = PortType.DATA
    description: str = Field(default="", max_length=200)


class VerifyCheckInput(m.StrictRequest):
    kind: str = Field(
        pattern=r"^(service_active|port_listening|file_exists|package_installed|user_exists|command_exit_zero)$"
    )
    target: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=300)


class PreScriptInput(m.StrictRequest):
    interpreter: ScriptInterpreter = ScriptInterpreter.BASH
    script: str = Field(min_length=1, max_length=MAX_SCRIPT_BYTES)
    timeout_seconds: int = Field(default=300, ge=10, le=1800)
    run_as: str | None = Field(default=None, max_length=64)
    working_dir: str | None = Field(default=None, max_length=220)
    env_refs: dict[str, str] = Field(default_factory=dict)
    verify_checks: list[VerifyCheckInput] = Field(default_factory=list, max_length=20)


class AiAgentInput(m.StrictRequest):
    instruction: str = Field(min_length=10, max_length=MAX_INSTRUCTION_CHARS)
    allowed_capabilities: list[AiCapability] = Field(
        default_factory=lambda: list(DEFAULT_AI_CAPABILITIES),
        min_length=1,
        max_length=16,
    )
    max_iterations: int = Field(default=5, ge=1, le=10)
    timeout_seconds: int = Field(default=600, ge=30, le=1800)
    provider_mode: AiProviderMode = AiProviderMode.DETERMINISTIC
    model_hint: str = Field(default="cyberrange-os-agent-v1", min_length=1, max_length=120)
    approved_plan: dict[str, Any] | None = None


class CreateCustomNodeRequest(m.StrictRequest):
    definition_id: str = Field(
        min_length=2,
        max_length=63,
        pattern=r"^[a-z][a-z0-9_-]{1,62}$",
    )
    version: str = Field(default="1.0.0", min_length=1, max_length=32)
    display_name: str = Field(min_length=2, max_length=120)
    category: str = Field(default="compute", min_length=1, max_length=63)
    kind: NodeType = NodeType.VM
    description: str = Field(default="", max_length=1000)
    base_image: str = Field(default="ubuntu-22.04-lts", min_length=1, max_length=120)
    os_family: GuestOsFamily = GuestOsFamily.LINUX
    vcpu: int = Field(default=2, ge=1, le=64)
    memory_mb: int = Field(default=2048, ge=256, le=262144)
    storage_gb: int = Field(default=20, ge=1, le=4096)
    ports: list[PortInput] = Field(default_factory=list, max_length=16)
    visibility: Visibility = Visibility.TENANT
    shared_with: list[str] = Field(default_factory=list, max_length=100)
    customization_mode: OsCustomizationMode = OsCustomizationMode.NONE
    pre_script: PreScriptInput | None = None
    ai_agent: AiAgentInput | None = None
    submit_for_review: bool = False


class ValidateScriptRequest(m.StrictRequest):
    os_family: GuestOsFamily = GuestOsFamily.LINUX
    interpreter: ScriptInterpreter = ScriptInterpreter.BASH
    script: str = Field(max_length=MAX_SCRIPT_BYTES + 1024)


class AiPlanPreviewRequest(m.StrictRequest):
    os_family: GuestOsFamily = GuestOsFamily.LINUX
    instruction: str = Field(min_length=1, max_length=MAX_INSTRUCTION_CHARS)
    allowed_capabilities: list[AiCapability] = Field(
        default_factory=lambda: list(DEFAULT_AI_CAPABILITIES)
    )
    max_iterations: int = Field(default=5, ge=1, le=10)
    provider_mode: AiProviderMode = AiProviderMode.DETERMINISTIC
    model_hint: str = Field(default="cyberrange-os-agent-v1", min_length=1, max_length=120)


class SimulateRunRequest(m.StrictRequest):
    node_name: str = Field(default="preview-vm", min_length=1, max_length=63)


_CUSTOM_NODES = ListSpec[dict[str, Any]](
    sorts=dict_sorts("definition_id", "version", "display_name", "category", "status"),
    default_sort="display_name",
    search=lambda d: (
        d.get("definition_id"),
        d.get("display_name"),
        d.get("category"),
        d.get("kind"),
        d.get("description"),
        (d.get("os_customization") or {}).get("mode"),
        (d.get("os_customization") or {}).get("os_family"),
    ),
)


def _node_item(registry: DefinitionRegistry, record: Any) -> dict[str, Any]:
    data = record_view(record)
    data["os_customization"] = summarize_record_customization(registry, record).to_data()
    return data


@router.get(
    "",
    response_model=m.ItemList,
    summary="List visible node templates & custom nodes with OS customization summaries",
)
def list_custom_nodes(
    g: GateDep,
    query: ListQueryDep,
    category: Annotated[str | None, Query(max_length=64)] = None,
    status: Annotated[DefinitionStatus | None, Query()] = None,
    mode: Annotated[OsCustomizationMode | None, Query()] = None,
) -> m.ItemList:
    registry = g.s.definitions
    _gate(g, registry)
    items: list[dict[str, Any]] = []
    for record in registry.list(g.principal, status=status):
        entry = _node_item(registry, record)
        if category is not None and entry["category"] != category:
            continue
        if mode is not None and entry["os_customization"]["mode"] != mode.value:
            continue
        items.append(entry)
    page = paginate(items, query, _CUSTOM_NODES)
    return m.ItemList(items=list(page.items), **page.meta())


@router.post(
    "/validate-script",
    response_model=dict[str, Any],
    summary="Option 1: Validate and safety-screen a pre-script before creating a custom node",
)
def validate_pre_script(body: ValidateScriptRequest, g: GateDep) -> dict[str, Any]:
    _gate(g, g.s.definitions)
    result = screen_pre_script(
        body.script,
        os_family=body.os_family,
        interpreter=body.interpreter,
    )
    return result.to_data()


@router.post(
    "/ai-plan-preview",
    response_model=dict[str, Any],
    summary="Option 2: Generate and safety-screen an AI Agent OS customization plan",
)
def preview_ai_plan(body: AiPlanPreviewRequest, g: GateDep) -> dict[str, Any]:
    _gate(g, g.s.definitions)
    spec = AiAgentSpec(
        os_family=body.os_family,
        instruction=body.instruction,
        allowed_capabilities=tuple(body.allowed_capabilities),
        max_iterations=body.max_iterations,
        provider_mode=body.provider_mode,
        model_hint=body.model_hint,
    )
    plan = g.s.os_customizations.ai_customizer.plan(spec)
    return plan.to_data()


@router.post(
    "",
    status_code=201,
    response_model=dict[str, Any],
    summary="Create a custom node definition with optional Pre-Script or AI Agent OS customization",
)
def create_custom_node(
    body: CreateCustomNodeRequest,
    g: GateDep,
    response: Response,
) -> dict[str, Any]:
    registry = g.s.definitions
    _gate(g, registry)

    pre_spec: PreScriptSpec | None = None
    ai_spec: AiAgentSpec | None = None

    if body.customization_mode is OsCustomizationMode.PRE_SCRIPT and body.pre_script is not None:
        pre_spec = PreScriptSpec(
            os_family=body.os_family,
            interpreter=body.pre_script.interpreter,
            script=body.pre_script.script,
            timeout_seconds=body.pre_script.timeout_seconds,
            run_as=body.pre_script.run_as,
            working_dir=body.pre_script.working_dir,
            env_refs=body.pre_script.env_refs,
            verify_checks=tuple(
                VerifyCheck(kind=c.kind, target=c.target, description=c.description)
                for c in body.pre_script.verify_checks
            ),
        )
    elif body.customization_mode is OsCustomizationMode.AI_AGENT and body.ai_agent is not None:
        raw_ai = body.ai_agent
        base_ai = AiAgentSpec(
            os_family=body.os_family,
            instruction=raw_ai.instruction,
            allowed_capabilities=tuple(raw_ai.allowed_capabilities),
            max_iterations=raw_ai.max_iterations,
            timeout_seconds=raw_ai.timeout_seconds,
            provider_mode=raw_ai.provider_mode,
            model_hint=raw_ai.model_hint,
        )
        # Synthesize and pin an auditable plan if the caller did not already supply one,
        # so security reviewers inspect exact steps before approval (Invariant 11).
        if raw_ai.approved_plan is not None:
            pinned_plan = AiCustomizationPlan.parse(raw_ai.approved_plan)
        else:
            pinned_plan = g.s.os_customizations.ai_customizer.plan(base_ai)
        ai_spec = base_ai.evolve(approved_plan=pinned_plan)

    customization = OsCustomizationSpec(
        mode=body.customization_mode,
        os_family=body.os_family,
        pre_script=pre_spec,
        ai_agent=ai_spec,
    )

    ports_payload = [
        {"id": p.id, "type": p.type.value, "description": p.description} for p in body.ports
    ]
    manifest, files = build_custom_node_manifest_and_files(
        definition_id=body.definition_id,
        version=body.version,
        display_name=body.display_name,
        category=body.category,
        kind=body.kind.value,
        description=body.description,
        base_image=body.base_image,
        os_family=body.os_family,
        vcpu=body.vcpu,
        memory_mb=body.memory_mb,
        storage_gb=body.storage_gb,
        ports=ports_payload,
        customization=customization,
    )

    record = registry.register(
        g.principal,
        manifest,
        files,
        visibility=body.visibility,
        shared_with=body.shared_with,
    )
    if body.submit_for_review and record.status is DefinitionStatus.DRAFT:
        record = registry.submit(g.principal, record.id)

    response.headers["Location"] = f"/api/v1/custom-nodes/{record.id}"
    detail = registry.detail(g.principal, record.id)
    cust_detail = detail_record_customization(registry, g.principal, record)
    detail["os_customization"] = cust_detail["summary"]
    detail["os_customization_spec"] = cust_detail["spec"]
    return detail


@router.get(
    "/{record_id}",
    response_model=dict[str, Any],
    summary="Inspect one node template or custom node including OS customization details",
)
def get_custom_node(record_id: str, g: GateDep) -> dict[str, Any]:
    registry = g.s.definitions
    _gate(g, registry)
    rid = _record_id(record_id)
    record = registry.get(g.principal, rid)
    detail = registry.detail(g.principal, rid)
    cust_detail = detail_record_customization(registry, g.principal, record)
    detail["os_customization"] = cust_detail["summary"]
    detail["os_customization_spec"] = cust_detail["spec"]
    return detail


@router.post(
    "/{record_id}/simulate-run",
    response_model=dict[str, Any],
    summary="Dry-run a custom node's OS customization (Option 1 or 2) on a simulated VM",
)
def simulate_custom_node(
    record_id: str,
    g: GateDep,
    body: SimulateRunRequest | None = None,
) -> dict[str, Any]:
    registry = g.s.definitions
    _gate(g, registry)
    rid = _record_id(record_id)
    node_name = body.node_name if body is not None else "preview-vm"
    report = g.s.os_customizations.simulate_record(g.principal, rid, node_name=node_name)
    return report.to_data()
