"""T68: kernel revision for settings, virtualization, and knowledge kinds (amendment A4).

Covers T68 acceptance criteria 1-4:
- Criterion 1: VirtualizationPlatformId (vpl_) and SettingChangeId (stg_) round-trip, reject
  malformed/wrong-prefix values, and keep every existing IdPrefix and typed ID unchanged (golden).
- Criterion 2: KnowledgeKind and SettingApply serialize to exact lowercase values and reject
  unknown values.
- Criterion 3: Every pre-existing public name of cyberrange.domain is preserved unchanged.
- Criterion 4: docs/domain.md documents every new prefix, ID type alias, and enum.
"""

from __future__ import annotations

import inspect
import json
import random
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

import cyberrange.domain as domain
from cyberrange.domain import (
    AuditEvent,
    DomainModel,
    DomainValidationError,
    FixedClock,
    IdPrefix,
    KnowledgeKind,
    RandomIdFactory,
    SequentialIdFactory,
    SettingApply,
    SettingChangeId,
    VirtualizationPlatformId,
    canonical_hash,
    canonical_json,
    id_prefix,
    is_entity_id,
    prefixed_id,
)
from cyberrange.domain.common import (
    SettingChangeId as CommonSettingChangeId,
)
from cyberrange.domain.common import (
    VirtualizationPlatformId as CommonVirtualizationPlatformId,
)

from .test_determinism_exports import DOC

# Golden snapshot of every IdPrefix member and value prior to T68 (41 members).
GOLDEN_PRE_T68_ID_PREFIXES: dict[str, str] = {
    "TOPOLOGY": "top",
    "REVISION": "rev",
    "RESERVATION": "res",
    "RANGE": "rng",
    "CHECKPOINT": "chk",
    "SNAPSHOT": "snp",
    "RUN": "run",
    "CORRELATION": "cor",
    "LOCK": "lck",
    "ALLOCATION": "alc",
    "ACCESS_GRANT": "grt",
    "ACCESS_SESSION": "ses",
    "TUNNEL": "tun",
    "APPROVAL": "apr",
    "APPROVAL_REQUEST": "apq",
    "AUDIT_EVENT": "evt",
    "ARTIFACT": "art",
    "EVIDENCE_PACKAGE": "pkg",
    "SCORECARD": "scr",
    "REPORT": "rpt",
    "EXECUTION_PLAN": "pln",
    "PLAN_STEP": "stp",
    "WORKFLOW": "wfl",
    "RECEIPT": "rct",
    "RESOURCE": "rsc",
    "ADAPTER": "adp",
    "TEST_CASE": "tcs",
    "TEST_CASE_REVISION": "tcr",
    "STIMULUS_PLAN": "spl",
    "POC": "poc",
    "TEARDOWN_RECORD": "tdr",
    "OPERATION": "op",
    "SCENARIO": "scn",
    "INSTANCE": "ins",
    "NODE_DEFINITION": "ndf",
    "CONNECTION": "con",
    "LIBRARY_ENTRY": "lib",
    "ASSET": "ast",
    "USER": "usr",
    "SESSION": "ssn",
    "ROLE": "rol",
}

GOLDEN_T68_NEW_ID_PREFIXES: dict[str, str] = {
    "VIRTUALIZATION_PLATFORM": "vpl",
    "SETTING_CHANGE": "stg",
}

GOLDEN_PRE_T68_TYPED_IDS: dict[str, tuple[str, Any]] = {
    "TopologyId": ("top", domain.TopologyId),
    "RevisionId": ("rev", domain.RevisionId),
    "ReservationId": ("res", domain.ReservationId),
    "RunId": ("run", domain.RunId),
    "RangeId": ("rng", domain.RangeId),
    "CorrelationId": ("cor", domain.CorrelationId),
    "AuditEventId": ("evt", domain.AuditEventId),
    "ApprovalId": ("apr", domain.ApprovalId),
    "ScenarioId": ("scn", domain.ScenarioId),
    "InstanceId": ("ins", domain.InstanceId),
    "NodeDefinitionId": ("ndf", domain.NodeDefinitionId),
    "ConnectionId": ("con", domain.ConnectionId),
    "LibraryEntryId": ("lib", domain.LibraryEntryId),
    "AssetId": ("ast", domain.AssetId),
    "UserId": ("usr", domain.UserId),
    "SessionId": ("ssn", domain.SessionId),
    "RoleId": ("rol", domain.RoleId),
}

# Golden snapshot of every public symbol exported by cyberrange.domain prior to T68 (190 names).
GOLDEN_PRE_T68_EXPORTS: frozenset[str] = frozenset(
    {
        "ACTION_PATTERN",
        "BUILTIN_ROLES",
        "DEFAULT_EPOCH",
        "DEFAULT_LINK_PLANE",
        "DEFAULT_MAX_DOCUMENT_BYTES",
        "DEFAULT_NODE_PLANE",
        "MAX_FREEFORM_STRING_LENGTH",
        "MAX_SAFE_INTEGER",
        "MAX_SCHEMA_DEPTH",
        "MAX_SCHEMA_PATTERN_LENGTH",
        "MAX_SCHEMA_PROPERTIES",
        "MAX_SETTINGS_BYTES",
        "MAX_SETTINGS_DEPTH",
        "MAX_SETTINGS_ENTRIES",
        "PERMISSION_MAX_LENGTH",
        "PERMISSION_PATTERN",
        "RANGE_LIFECYCLE",
        "ROLE_REF_MAX_LENGTH",
        "ROLE_REF_PATTERN",
        "RUN_LIFECYCLE",
        "SUPPORTED_SCHEMA_FORMATS",
        "SUPPORTED_SCHEMA_KEYWORDS",
        "SUPPORTED_SCHEMA_TYPES",
        "TOPOLOGY_SCHEMA_VERSION",
        "AccessGrantSpec",
        "AccessKind",
        "AdapterFamily",
        "AdapterPin",
        "ApprovalId",
        "ApprovalRecord",
        "ApprovalStatus",
        "AssetId",
        "AuditAction",
        "AuditDetails",
        "AuditEvent",
        "AuditEventId",
        "AuditOutcome",
        "AuditSink",
        "CanvasLayout",
        "CanvasNote",
        "Clock",
        "ConfigMap",
        "ConfigScalar",
        "ConfigValue",
        "ConflictError",
        "ConnectionId",
        "ContentHash",
        "ControlClass",
        "CorrelationId",
        "CyberRangeError",
        "DefaultResources",
        "DefinitionLookup",
        "DefinitionPort",
        "DefinitionResolution",
        "DefinitionResolutionStatus",
        "DefinitionStatus",
        "DefinitionVersion",
        "DomainModel",
        "DomainValidationError",
        "EgressPolicy",
        "EgressRule",
        "EngineDescriptor",
        "EntityId",
        "EntryPoint",
        "EvidenceValidity",
        "ExpectedFlow",
        "ExpiryPolicy",
        "FixedClock",
        "FloatOnly",
        "FrozenDict",
        "FrozenMap",
        "HealthCheck",
        "HealthStatus",
        "IdFactory",
        "IdPrefix",
        "IdempotencyConflictError",
        "IdempotencyKey",
        "ImageRef",
        "ImmutableError",
        "InstanceId",
        "InvalidTransitionError",
        "InvariantViolationError",
        "JsonData",
        "LayoutHint",
        "LibraryEntryId",
        "LifecycleSpec",
        "Link",
        "LinkEndpoint",
        "LinkType",
        "ManifestSignature",
        "Name",
        "Node",
        "NodeDefinition",
        "NodeDefinitionId",
        "NodeDefinitionPin",
        "NodeRole",
        "NodeSetting",
        "NodeSettings",
        "NodeType",
        "NotFoundError",
        "NullAuditSink",
        "OpaqueHints",
        "ParameterSchema",
        "Permission",
        "PhasePlan",
        "PlacementConstraints",
        "Plane",
        "PlatformRole",
        "PocSessionRequiredError",
        "PolicyDeniedError",
        "PolicyRef",
        "Port",
        "PortName",
        "PortNumber",
        "PortType",
        "Principal",
        "PrincipalKind",
        "ProfilePin",
        "ProviderBinding",
        "QuotaRequest",
        "RandomIdFactory",
        "RangeId",
        "RangeState",
        "RecordingAuditSink",
        "Reservation",
        "ReservationId",
        "ResourceKind",
        "ResourceLock",
        "RevisionId",
        "RevisionRef",
        "Role",
        "RoleId",
        "RoleRef",
        "RunId",
        "RunLimits",
        "RunManifest",
        "RunPhase",
        "RunSchedule",
        "RunState",
        "SafeInt",
        "SafetyClass",
        "ScenarioId",
        "SecretRef",
        "SequentialIdFactory",
        "SessionId",
        "StateMachine",
        "StaticDefinitionLookup",
        "StaticRoute",
        "SystemClock",
        "Text",
        "TimeWindow",
        "Topology",
        "TopologyId",
        "TransitionRecord",
        "TransportProtocol",
        "UnauthenticatedError",
        "UserId",
        "UtcDatetime",
        "Visibility",
        "VlanId",
        "VpnProtocol",
        "canonical_hash",
        "canonical_json",
        "check_document_size",
        "check_no_secrets",
        "check_parameter_schema",
        "check_settings_limits",
        "classify_definition",
        "derive_key",
        "dump_yaml",
        "ensure_utc",
        "find_forbidden_content",
        "freeze",
        "hash_bytes",
        "id_prefix",
        "is_builtin_role",
        "is_command_key",
        "is_content_hash",
        "is_entity_id",
        "is_secret_key",
        "is_secret_ref",
        "load_json",
        "load_yaml",
        "looks_like_secret_value",
        "prefixed_id",
        "range_state_machine",
        "resolution_status",
        "run_state_machine",
        "utc_iso",
        "validation_error_from_pydantic",
    }
)


class _Revision3Envelope(DomainModel):
    platform_id: VirtualizationPlatformId
    change_id: SettingChangeId
    kind: KnowledgeKind
    apply: SettingApply


# --------------------------------------------------------------- criterion 1: IDs & golden check


def test_golden_id_prefixes_unchanged_and_new_prefixes_registered() -> None:
    actual = {member.name: member.value for member in IdPrefix}
    expected = {**GOLDEN_PRE_T68_ID_PREFIXES, **GOLDEN_T68_NEW_ID_PREFIXES}
    assert actual == expected
    # Every pre-existing prefix keeps its exact enum name and wire prefix.
    for name, prefix in GOLDEN_PRE_T68_ID_PREFIXES.items():
        assert IdPrefix[name].value == prefix
    # All prefix values remain unique.
    values = [member.value for member in IdPrefix]
    assert len(values) == len(set(values))


def test_golden_existing_typed_ids_still_validate_and_reject_new_prefixes() -> None:
    ids = SequentialIdFactory()
    vpl_id = ids.new_id(IdPrefix.VIRTUALIZATION_PLATFORM)
    stg_id = ids.new_id(IdPrefix.SETTING_CHANGE)
    for type_name, (expected_prefix, annotation) in GOLDEN_PRE_T68_TYPED_IDS.items():
        adapter = TypeAdapter(annotation)
        valid = f"{expected_prefix}_000001"
        assert adapter.validate_python(valid) == valid, type_name
        with pytest.raises(ValidationError):
            adapter.validate_python(vpl_id)
        with pytest.raises(ValidationError):
            adapter.validate_python(stg_id)


def test_new_id_types_round_trip_through_factories_pydantic_json_and_yaml() -> None:
    assert VirtualizationPlatformId is CommonVirtualizationPlatformId
    assert SettingChangeId is CommonSettingChangeId

    seq = SequentialIdFactory()
    vpl_1 = seq.new_id(IdPrefix.VIRTUALIZATION_PLATFORM)
    vpl_2 = seq.new_id(IdPrefix.VIRTUALIZATION_PLATFORM)
    stg_1 = seq.new_id(IdPrefix.SETTING_CHANGE)
    assert (vpl_1, vpl_2, stg_1) == ("vpl_000001", "vpl_000002", "stg_000001")

    rng_factory = RandomIdFactory(random.Random(42))
    rand_vpl = rng_factory.new_id(IdPrefix.VIRTUALIZATION_PLATFORM)
    rand_stg = rng_factory.new_id(IdPrefix.SETTING_CHANGE)
    assert is_entity_id(rand_vpl, IdPrefix.VIRTUALIZATION_PLATFORM)
    assert is_entity_id(rand_stg, IdPrefix.SETTING_CHANGE)
    assert id_prefix(rand_vpl) == "vpl"
    assert id_prefix(rand_stg) == "stg"

    for annotation, sample in (
        (VirtualizationPlatformId, vpl_1),
        (VirtualizationPlatformId, rand_vpl),
        (SettingChangeId, stg_1),
        (SettingChangeId, rand_stg),
        (prefixed_id(IdPrefix.VIRTUALIZATION_PLATFORM), "vpl_AbC9z"),
        (prefixed_id(IdPrefix.SETTING_CHANGE), "stg_AbC9z"),
    ):
        adapter = TypeAdapter(annotation)
        assert adapter.validate_python(sample) == sample
        dumped = adapter.dump_json(sample)
        assert dumped == json.dumps(sample).encode("utf-8")
        assert adapter.validate_json(dumped) == sample

    record = _Revision3Envelope.parse(
        {
            "platform_id": vpl_1,
            "change_id": stg_1,
            "kind": "scenario",
            "apply": "live",
        }
    )
    assert record.platform_id == "vpl_000001"
    assert record.change_id == "stg_000001"
    assert _Revision3Envelope.from_json(record.to_json()) == record
    assert _Revision3Envelope.from_yaml(record.to_yaml()) == record
    assert canonical_hash(_Revision3Envelope.from_json(record.to_json())) == record.compute_hash()


@pytest.mark.parametrize(
    "bad_vpl",
    [
        "",
        "vpl",
        "vpl_",
        "_000001",
        "vpl-000001",
        "VPL_000001",
        "vpl_000 001",
        "vpl_000/001",
        "vpl_000_001",
        "vpl_" + "a" * 65,
        "stg_000001",
        "run_000001",
        "con_000001",
        123,
        None,
    ],
)
def test_virtualization_platform_id_rejects_malformed_and_wrong_prefix(bad_vpl: Any) -> None:
    adapter = TypeAdapter(VirtualizationPlatformId)
    with pytest.raises(ValidationError):
        adapter.validate_python(bad_vpl)
    with pytest.raises(DomainValidationError):
        _Revision3Envelope.parse(
            {
                "platform_id": bad_vpl,
                "change_id": "stg_000001",
                "kind": "scenario",
                "apply": "live",
            }
        )


@pytest.mark.parametrize(
    "bad_stg",
    [
        "",
        "stg",
        "stg_",
        "_000001",
        "stg-000001",
        "STG_000001",
        "stg_000 001",
        "stg_000/001",
        "stg_000_001",
        "stg_" + "a" * 65,
        "vpl_000001",
        "stp_000001",
        "run_000001",
        123,
        None,
    ],
)
def test_setting_change_id_rejects_malformed_and_wrong_prefix(bad_stg: Any) -> None:
    adapter = TypeAdapter(SettingChangeId)
    with pytest.raises(ValidationError):
        adapter.validate_python(bad_stg)
    with pytest.raises(DomainValidationError):
        _Revision3Envelope.parse(
            {
                "platform_id": "vpl_000001",
                "change_id": bad_stg,
                "kind": "scenario",
                "apply": "live",
            }
        )


# --------------------------------------------------------------- criterion 2: new enums


def test_knowledge_kind_members_and_lowercase_serialization() -> None:
    assert [(m.name, m.value) for m in KnowledgeKind] == [
        ("SCENARIO", "scenario"),
        ("BLOG", "blog"),
        ("PRESENTATION", "presentation"),
        ("VIDEO_DEMO", "video_demo"),
    ]
    adapter = TypeAdapter(KnowledgeKind)
    for kind in KnowledgeKind:
        assert isinstance(kind, str)
        assert str(kind) == kind.value
        assert adapter.dump_json(kind) == f'"{kind.value}"'.encode()
        assert adapter.validate_json(f'"{kind.value}"') is kind
        assert canonical_json({"kind": kind}) == f'{{"kind":"{kind.value}"}}'
        env = _Revision3Envelope.parse(
            {
                "platform_id": "vpl_000001",
                "change_id": "stg_000001",
                "kind": kind.value,
                "apply": "live",
            }
        )
        assert env.kind is kind
        assert env.to_data()["kind"] == kind.value
        assert json.loads(env.to_json())["kind"] == kind.value
        assert _Revision3Envelope.from_yaml(env.to_yaml()).kind is kind


def test_setting_apply_members_and_lowercase_serialization() -> None:
    assert [(m.name, m.value) for m in SettingApply] == [
        ("LIVE", "live"),
        ("RESTART", "restart"),
        ("DEPLOYMENT", "deployment"),
    ]
    adapter = TypeAdapter(SettingApply)
    for apply in SettingApply:
        assert isinstance(apply, str)
        assert str(apply) == apply.value
        assert adapter.dump_json(apply) == f'"{apply.value}"'.encode()
        assert adapter.validate_json(f'"{apply.value}"') is apply
        assert canonical_json({"apply": apply}) == f'{{"apply":"{apply.value}"}}'
        env = _Revision3Envelope.parse(
            {
                "platform_id": "vpl_000001",
                "change_id": "stg_000001",
                "kind": "scenario",
                "apply": apply.value,
            }
        )
        assert env.apply is apply
        assert env.to_data()["apply"] == apply.value
        assert json.loads(env.to_json())["apply"] == apply.value
        assert _Revision3Envelope.from_yaml(env.to_yaml()).apply is apply


@pytest.mark.parametrize(
    "bad_kind",
    [
        "",
        "SCENARIO",
        "BLOG",
        "Presentation",
        "VIDEO_DEMO",
        "video-demo",
        "video",
        "deck",
        "pptx",
        "article",
        "unknown",
        123,
        None,
    ],
)
def test_knowledge_kind_rejects_unknown_values(bad_kind: Any) -> None:
    if isinstance(bad_kind, str):
        with pytest.raises(ValueError):
            KnowledgeKind(bad_kind)
    with pytest.raises(ValidationError):
        TypeAdapter(KnowledgeKind).validate_python(bad_kind)
    with pytest.raises(DomainValidationError):
        _Revision3Envelope.parse(
            {
                "platform_id": "vpl_000001",
                "change_id": "stg_000001",
                "kind": bad_kind,
                "apply": "live",
            }
        )


@pytest.mark.parametrize(
    "bad_apply",
    [
        "",
        "LIVE",
        "RESTART",
        "DEPLOYMENT",
        "Live",
        "hot_reload",
        "runtime",
        "env_only",
        "unknown",
        123,
        None,
    ],
)
def test_setting_apply_rejects_unknown_values(bad_apply: Any) -> None:
    if isinstance(bad_apply, str):
        with pytest.raises(ValueError):
            SettingApply(bad_apply)
    with pytest.raises(ValidationError):
        TypeAdapter(SettingApply).validate_python(bad_apply)
    with pytest.raises(DomainValidationError):
        _Revision3Envelope.parse(
            {
                "platform_id": "vpl_000001",
                "change_id": "stg_000001",
                "kind": "scenario",
                "apply": bad_apply,
            }
        )


def test_validation_errors_never_echo_planted_secret_markers() -> None:
    """Invariants 8 and 13: malformed inputs carrying secret values never leak into errors."""
    marker = "MARKER_SECRET_T68_DO_NOT_ECHO_9f8e7d"
    for field_name in ("platform_id", "change_id", "kind", "apply"):
        payload = {
            "platform_id": "vpl_000001",
            "change_id": "stg_000001",
            "kind": "scenario",
            "apply": "live",
            field_name: marker,
        }
        with pytest.raises(DomainValidationError) as exc_info:
            _Revision3Envelope.parse(payload)
        assert marker not in str(exc_info.value)
        assert marker not in json.dumps(exc_info.value.to_dict())


# --------------------------------------------------------------- criterion 3: backwards compat


def test_existing_public_surface_and_audit_subject_type_unchanged() -> None:
    current = frozenset(domain.__all__)
    assert current >= GOLDEN_PRE_T68_EXPORTS
    assert current - GOLDEN_PRE_T68_EXPORTS == frozenset(
        {
            "KnowledgeKind",
            "SettingApply",
            "SettingChangeId",
            "VirtualizationPlatformId",
        }
    )
    # AuditEvent.new signature is unchanged and accepts free-form Revision 3 subject types.
    sig = inspect.signature(AuditEvent.new)
    assert list(sig.parameters) == [
        "clock",
        "ids",
        "actor",
        "action",
        "subject_type",
        "subject_id",
        "tenant",
        "correlation_id",
        "outcome",
        "details",
    ]
    clock, ids = FixedClock(), SequentialIdFactory()
    for subject_type, prefix in (
        ("virtualization_platform", IdPrefix.VIRTUALIZATION_PLATFORM),
        ("platform_setting", IdPrefix.SETTING_CHANGE),
    ):
        evt = AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="admin",
            action=f"{subject_type}.update",
            subject_type=subject_type,
            subject_id=ids.new_id(prefix),
            tenant="platform",
            correlation_id=ids.new_id(IdPrefix.CORRELATION),
        )
        assert evt.subject_type == subject_type


# --------------------------------------------------------------- criterion 4: documentation


def test_docs_domain_md_documents_revision3_additions() -> None:
    text = DOC.read_text()
    for required in (
        "`VirtualizationPlatformId`",
        "`SettingChangeId`",
        "`KnowledgeKind`",
        "`SettingApply`",
        "`vpl`",
        "`stg`",
        "`scenario`",
        "`blog`",
        "`presentation`",
        "`video_demo`",
        "`live`",
        "`restart`",
        "`deployment`",
    ):
        assert required in text, f"missing {required} in docs/domain.md"
