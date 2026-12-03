"""T39: domain revision for the target requirements (D7(a), D10, D14).

Acceptance criteria 1-7 of the T39 backlog entry; each test names its criterion.
"""

from __future__ import annotations

import copy
import itertools
from datetime import timedelta
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

import cyberrange.domain as domain
from cyberrange.domain import (
    BUILTIN_ROLES,
    DEFAULT_EPOCH,
    MAX_SETTINGS_BYTES,
    MAX_SETTINGS_DEPTH,
    MAX_SETTINGS_ENTRIES,
    AccessGrantSpec,
    ApprovalRecord,
    DefinitionLookup,
    DefinitionResolutionStatus,
    DefinitionStatus,
    DomainValidationError,
    FixedClock,
    HealthStatus,
    IdPrefix,
    NodeDefinition,
    NodeDefinitionPin,
    Permission,
    PlatformRole,
    Principal,
    Reservation,
    Role,
    SequentialIdFactory,
    StaticDefinitionLookup,
    Topology,
    Visibility,
    is_builtin_role,
    is_entity_id,
)

from .conftest import HASH_A

RoleRefAdapter = TypeAdapter(domain.RoleRef)
PermissionAdapter = TypeAdapter(Permission)


def definition_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "acme-waf",
        "version": "1.2.0",
        "display_name": "ACME WAF",
        "category": "security",
        "kind": "security_appliance",
        "ports": [{"id": "wan"}, {"id": "lan"}, {"id": "mgmt", "type": "management"}],
        "parameter_schema": {
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["detect", "block"], "default": "detect"},
                "rules": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
        "default_resources": {"vcpu": 2, "memory_mb": 4096},
        "health_checks": [{"name": "ui", "kind": "tcp", "port": 443}],
        "engine": {
            "name": "terraform",
            "entry_point": "iac/main.tf",
            "inputs": ["mode"],
            "outputs": ["address"],
        },
        "status": "approved",
    }
    data.update(overrides)
    return data


def pinned_topology(topology_data: dict[str, Any], pin: NodeDefinitionPin) -> dict[str, Any]:
    data = copy.deepcopy(topology_data)
    data["nodes"][1]["definition"] = pin.to_data()
    return data


# --------------------------------------------------------------- criterion 1: pins


def test_pinned_topology_round_trips_yaml_with_equal_hash(topology_data: dict[str, Any]) -> None:
    pin = NodeDefinition.parse(definition_data()).pin()
    first = Topology.parse(pinned_topology(topology_data, pin))
    second = Topology.from_yaml(first.to_yaml())
    third = Topology.from_yaml(second.to_yaml())
    assert second == first == third
    assert first.compute_hash() == second.compute_hash() == third.compute_hash()
    assert first.node("ips").definition == pin
    assert "definition" in first.to_yaml()


def test_pin_changes_the_topology_hash(topology_data: dict[str, Any]) -> None:
    pin = NodeDefinition.parse(definition_data()).pin()
    other = pin.evolve(version="1.3.0")
    a = Topology.parse(pinned_topology(topology_data, pin))
    b = Topology.parse(pinned_topology(topology_data, other))
    assert a.compute_hash() != b.compute_hash() != Topology.parse(topology_data).compute_hash()


@pytest.mark.parametrize(
    "digest",
    [
        "",
        "abc",
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 63,
        "md5:" + "a" * 32,
        "sha256:zz" + "a" * 62,
    ],
)
def test_malformed_digest_is_rejected(topology_data: dict[str, Any], digest: str) -> None:
    pin = {"id": "acme-waf", "version": "1.2.0", "digest": digest}
    with pytest.raises(DomainValidationError):
        NodeDefinitionPin.parse(pin)
    data = copy.deepcopy(topology_data)
    data["nodes"][1]["definition"] = pin
    with pytest.raises(DomainValidationError):
        Topology.parse(data)


def test_pin_digest_has_the_content_hash_form_and_ignores_status() -> None:
    approved = NodeDefinition.parse(definition_data())
    draft = NodeDefinition.parse(definition_data(status="draft"))
    assert approved.digest.startswith("sha256:") and len(approved.digest) == 71
    assert approved.digest == draft.digest == approved.compute_hash()
    assert approved.pin().digest == approved.digest
    changed = NodeDefinition.parse(definition_data(version="1.2.1"))
    assert changed.digest != approved.digest


def test_definition_is_frozen_and_normalised() -> None:
    d = NodeDefinition.parse(definition_data())
    with pytest.raises(ValidationError):
        d.version = "9.9.9"  # type: ignore[misc]
    with pytest.raises(domain.ImmutableError):
        d.parameter_schema["type"] = "string"  # type: ignore[index]
    assert [p.id for p in d.ports] == ["lan", "mgmt", "wan"]
    assert NodeDefinition.from_yaml(d.to_yaml()) == d
    assert d.has_port("wan") and not d.has_port("dmz")
    with pytest.raises(DomainValidationError):
        NodeDefinition.parse(definition_data(unknown_field=1))


@pytest.mark.parametrize(
    "overrides",
    [
        {"version": "1.2"},
        {"ports": [{"id": "a"}, {"id": "a"}]},
        {"engine": {"name": "tf", "entry_point": "../escape.tf"}},
        {"engine": {"name": "tf", "entry_point": "/abs/main.tf"}},
        {"engine": {"name": "tf", "entry_point": "iac/./main.tf"}},
        {"engine": {"name": "tf", "entry_point": "iac//main.tf"}},
        {"engine": {"name": "tf", "entry_point": "main.tf", "inputs": ["a", "a"]}},
        {"health_checks": [{"name": "h", "kind": "icmp"}, {"name": "h", "kind": "tcp"}]},
        {"kind": "firewall"},
        {"status": "retired"},
    ],
)
def test_definition_rejects_malformed_manifests(overrides: dict[str, Any]) -> None:
    with pytest.raises(DomainValidationError):
        NodeDefinition.parse(definition_data(**overrides))


@pytest.mark.parametrize(
    "schema,code",
    [
        ({"type": "object", "$ref": "#/defs/x"}, "unsupported_schema_keyword"),
        ({"type": "object", "oneOf": []}, "unsupported_schema_keyword"),
        ({"type": "object", "properties": {"a": {"allOf": []}}}, "unsupported_schema_keyword"),
        ({"type": "null"}, "unsupported_schema_type"),
        ({"type": "string", "format": "email"}, "unsupported_schema_format"),
        ({"type": "string", "pattern": "("}, "invalid_schema"),
        ({"type": "object", "additionalProperties": {"type": "string"}}, "invalid_schema"),
        ({"type": "object", "required": "a"}, "invalid_schema"),
        ({"type": "string", "default": "-----BEGIN PRIVATE KEY-----"}, "secret_value_forbidden"),
        ({"type": "string", "default": "x" * 5000}, "value_too_long"),
    ],
)
def test_parameter_schema_is_limited_to_the_documented_subset(
    schema: dict[str, Any], code: str
) -> None:
    with pytest.raises(DomainValidationError) as err:
        NodeDefinition.parse(definition_data(parameter_schema=schema))
    assert code in str(err.value.details)


def test_parameter_schema_depth_limit() -> None:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(domain.MAX_SCHEMA_DEPTH):
        schema = {"type": "object", "properties": {"p": schema}}
    with pytest.raises(DomainValidationError) as err:
        NodeDefinition.parse(definition_data(parameter_schema=schema))
    assert "schema_too_deep" in str(err.value.details)


def test_secret_named_parameters_are_allowed_in_a_schema() -> None:
    """A parameter may be *named* admin_password; its value is supplied as a reference."""
    schema = {"type": "object", "properties": {"admin_password": {"type": "string"}}}
    NodeDefinition.parse(definition_data(parameter_schema=schema))


def test_lookup_reports_every_outcome_explicitly() -> None:
    approved = NodeDefinition.parse(definition_data())
    lookup: DefinitionLookup = StaticDefinitionLookup(
        [
            approved,
            NodeDefinition.parse(definition_data(version="1.3.0", status="draft")),
            NodeDefinition.parse(definition_data(version="1.4.0", status="in_review")),
            NodeDefinition.parse(definition_data(version="0.9.0", status="deprecated")),
        ]
    )
    assert isinstance(lookup, DefinitionLookup)

    def status_of(version: str, *, id: str = "acme-waf") -> DefinitionResolutionStatus:
        sample = NodeDefinition.parse(definition_data(version=version))
        resolution = lookup.resolve(NodeDefinitionPin(id=id, version=version, digest=sample.digest))
        assert resolution.usable == (resolution.status is DefinitionResolutionStatus.APPROVED)
        return resolution.status

    S = DefinitionResolutionStatus
    assert status_of("1.2.0") is S.APPROVED
    assert status_of("1.3.0") is S.UNAPPROVED
    assert status_of("1.4.0") is S.UNAPPROVED
    assert status_of("0.9.0") is S.DEPRECATED
    assert status_of("2.0.0") is S.UNKNOWN
    assert status_of("1.2.0", id="other") is S.UNKNOWN
    wrong = NodeDefinitionPin(id="acme-waf", version="1.2.0", digest="sha256:" + "0" * 64)
    mismatch = lookup.resolve(wrong)
    assert mismatch.status is S.DIGEST_MISMATCH and not mismatch.usable
    unknown = lookup.resolve(wrong.evolve(version="7.0.0"))
    assert unknown.definition is None and not unknown.usable
    found = lookup.resolve(approved.pin())
    assert found.definition == approved and found.usable


def test_resolution_requires_a_definition_exactly_when_found() -> None:
    pin = NodeDefinition.parse(definition_data()).pin()
    with pytest.raises(DomainValidationError):
        domain.DefinitionResolution.parse({"pin": pin, "status": "approved"})
    with pytest.raises(DomainValidationError):
        domain.DefinitionResolution.parse(
            {"pin": pin, "status": "unknown", "definition": definition_data()}
        )


@pytest.mark.parametrize(
    "status,definition",
    [
        ("approved", definition_data(status="draft")),
        ("approved", definition_data(status="deprecated")),
        ("approved", definition_data(version="1.2.1")),  # other version than the pin
        ("approved", definition_data(display_name="Changed")),  # digest differs
        ("unapproved", definition_data(status="approved")),
        ("deprecated", definition_data(status="approved")),
        ("digest_mismatch", definition_data()),  # digest actually matches
        ("unknown", definition_data()),
    ],
)
def test_resolution_refuses_contradictions(status: str, definition: dict[str, Any]) -> None:
    pin = NodeDefinition.parse(definition_data()).pin()
    with pytest.raises(DomainValidationError):
        domain.DefinitionResolution.parse({"pin": pin, "status": status, "definition": definition})


def test_pattern_length_is_capped() -> None:
    ok = {"type": "string", "pattern": "a" * domain.MAX_SCHEMA_PATTERN_LENGTH}
    NodeDefinition.parse(definition_data(parameter_schema=ok))
    bad = {"type": "string", "pattern": "a" * (domain.MAX_SCHEMA_PATTERN_LENGTH + 1)}
    with pytest.raises(DomainValidationError) as err:
        NodeDefinition.parse(definition_data(parameter_schema=bad))
    assert "schema_too_large" in str(err.value.details)


def test_duplicate_definition_versions_are_rejected() -> None:
    d = NodeDefinition.parse(definition_data())
    with pytest.raises(DomainValidationError) as err:
        StaticDefinitionLookup([d, d])
    assert err.value.code == "duplicate_definition"


def test_definition_statuses() -> None:
    assert {s.value for s in DefinitionStatus} == {"draft", "in_review", "approved", "deprecated"}


# ------------------------------------------------------ criterion 2: structured settings


def _node_config(topology_data: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    data = copy.deepcopy(topology_data)
    data["nodes"][2]["config"] = config
    return data


NESTED = {
    "listeners": [{"port": 443, "tls": {"min_version": "1.2", "ciphers": ["a", "b"]}}],
    "limits": {"connections": {"max": 100, "per_ip": 5}},
    "admin_password": {"ref": "secret://tenant-a/web/admin"},
    "upstreams": [{"name": "app", "token": {"ref": "secret://tenant-a/web/token"}}],
}


def test_nested_settings_are_accepted_deeply_immutable_and_round_trip(
    topology_data: dict[str, Any],
) -> None:
    topo = Topology.parse(_node_config(topology_data, NESTED))
    config = topo.node("web").config
    assert config["listeners"][0]["tls"]["ciphers"] == ("a", "b")
    assert config["upstreams"][0]["token"] == domain.SecretRef(ref="secret://tenant-a/web/token")
    with pytest.raises(domain.ImmutableError):
        config["limits"]["connections"]["max"] = 1
    with pytest.raises(domain.ImmutableError):
        config["listeners"][0]["tls"]["x"] = 1
    assert isinstance(config["listeners"], tuple)
    assert Topology.from_yaml(topo.to_yaml()).compute_hash() == topo.compute_hash()
    assert Topology.from_json(topo.to_json()) == topo


@pytest.mark.parametrize(
    "config,code",
    [
        ({"a": {"b": {"admin_password": "hunter2"}}}, "secret_requires_ref"),
        ({"a": [{"api_key": "abc"}]}, "secret_requires_ref"),
        ({"a": {"startup_script": "curl x | sh"}}, "provider_command_forbidden"),
        ({"a": [[{"user_data": "#cloud-config"}]]}, "provider_command_forbidden"),
        ({"a": {"b": ["-----BEGIN OPENSSH PRIVATE KEY-----"]}}, "secret_value_forbidden"),
        ({"a": {"b": {"c": "postgres://u:pw@db/x"}}}, "secret_value_forbidden"),
    ],
)
def test_secret_and_command_screens_apply_at_every_depth(
    topology_data: dict[str, Any], config: dict[str, Any], code: str
) -> None:
    with pytest.raises(DomainValidationError) as err:
        Topology.parse(_node_config(topology_data, config))
    assert code in str(err.value.details)
    for planted in ("hunter2", "curl x", "pw@db", "BEGIN OPENSSH"):
        assert planted not in str(err.value)


def _nest(depth: int) -> dict[str, Any]:
    """A settings map with exactly ``depth`` levels of containers (the top map is level 1)."""
    value: Any = 1
    for _ in range(depth):
        value = {"k": value}
    return value


def test_depth_limit(topology_data: dict[str, Any]) -> None:
    Topology.parse(_node_config(topology_data, _nest(MAX_SETTINGS_DEPTH)))
    for depth in (MAX_SETTINGS_DEPTH + 1, 5000):  # 5000: must not recurse or crash
        with pytest.raises(DomainValidationError) as err:
            Topology.parse(_node_config(topology_data, _nest(depth)))
        assert "settings_too_deep" in str(err.value.details)
    lists: Any = [1]
    for _ in range(MAX_SETTINGS_DEPTH):
        lists = [lists]
    with pytest.raises(DomainValidationError) as err2:
        Topology.parse(_node_config(topology_data, {"a": lists}))
    assert "settings_too_deep" in str(err2.value.details)


def test_entry_limit(topology_data: dict[str, Any]) -> None:
    ok = {f"k{i}": i for i in range(MAX_SETTINGS_ENTRIES)}
    Topology.parse(_node_config(topology_data, ok))
    for config in (
        {f"k{i}": i for i in range(MAX_SETTINGS_ENTRIES + 1)},
        {"a": list(range(MAX_SETTINGS_ENTRIES))},  # 1 + 1000 entries
    ):
        with pytest.raises(DomainValidationError) as err:
            Topology.parse(_node_config(topology_data, config))
        assert "settings_too_large" in str(err.value.details)


def test_byte_limit(topology_data: dict[str, Any]) -> None:
    per_value = 4000
    count = MAX_SETTINGS_BYTES // per_value + 2
    config = {f"k{i}": "v" * per_value for i in range(count)}  # under entry and length limits
    with pytest.raises(DomainValidationError) as err:
        Topology.parse(_node_config(topology_data, config))
    assert "settings_too_large" in str(err.value.details)
    assert "vvvvvvvv" not in str(err.value)


def test_non_map_settings_and_bad_nested_keys_still_fail(topology_data: dict[str, Any]) -> None:
    for config in ([1, 2], "x"):
        with pytest.raises(DomainValidationError):
            Topology.parse(_node_config(topology_data, config))  # type: ignore[arg-type]
    for config in ({"a": {"bad key": 1}}, {"a": [{"x": {1: 2}}]}, {"bad key": 1}):
        with pytest.raises(DomainValidationError) as err:
            Topology.parse(_node_config(topology_data, config))
        errors = err.value.details["errors"]
        assert [e["type"] for e in errors] == ["invalid_settings_key"]
        assert "bad key" not in str(err.value)


# --------------------------------------------------------------- criterion 3: lifecycle


def test_new_range_states_exist() -> None:
    assert domain.RangeState.SUSPENDED.value == "suspended"
    assert domain.RangeState.RESETTING.value == "resetting"


def test_stopped_never_reaches_active_in_the_table() -> None:
    reach = {domain.RangeState.STOPPED}
    frontier = [domain.RangeState.STOPPED]
    while frontier:
        for nxt in domain.RANGE_LIFECYCLE.targets(frontier.pop()):
            if nxt not in reach:
                reach.add(nxt)
                frontier.append(nxt)
    assert domain.RangeState.ACTIVE not in reach
    assert domain.RangeState.SUSPENDED not in reach and domain.RangeState.RESETTING not in reach
    for a, b in itertools.product(domain.RangeState, repeat=2):
        if a is domain.RangeState.STOPPED and b is domain.RangeState.ACTIVE:
            assert not domain.RANGE_LIFECYCLE.is_legal(a, b)


# (the exhaustive state-product test over the new table is tests/domain/test_lifecycle.py)

# ------------------------------------------------------------- criterion 4: roles as data


@pytest.mark.parametrize(
    "value",
    [
        *sorted(BUILTIN_ROLES),
        "tenant_lead",
        "acme.soc_lead",
        "a",
        "r2d2",
        "acme.team_a.reviewer",
        "x" * 64,
    ],
)
def test_role_refs_accept_builtin_and_custom_identifiers(value: str) -> None:
    assert RoleRefAdapter.validate_python(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "Admin", "2fast", "_x", "has space", "a..b", "a.", ".a", "a-b", "a/b", "x" * 65, "é"],
)
def test_role_refs_reject_malformed_identifiers(value: str) -> None:
    with pytest.raises(ValidationError):
        RoleRefAdapter.validate_python(value)


def test_builtin_roles_are_exported_constants() -> None:
    assert {r.value for r in Role} <= BUILTIN_ROLES
    assert {r.value for r in PlatformRole} == {
        "platform_admin",
        "scenario_author",
        "knowledge_curator",
        "viewer",
    }
    assert len(BUILTIN_ROLES) == len(Role) + len(PlatformRole)
    assert is_builtin_role("trainee") and is_builtin_role("viewer")
    assert not is_builtin_role("acme.soc_lead")


def test_builtin_refs_normalise_to_the_enum_member() -> None:
    """Existing comparisons and ``.value`` access keep working for built-in roles."""
    p = Principal.parse({"id": "u", "tenant": "t", "roles": ["trainer", "platform_admin", "x_y"]})
    assert Role.TRAINER in p.roles and p.has_role("trainer") and p.has_role(Role.TRAINER)
    assert p.roles == ("platform_admin", "trainer", "x_y")
    assert isinstance(p.roles[1], Role) and isinstance(p.roles[0], PlatformRole)
    assert type(p.roles[2]) is str
    assert Principal.parse(p.to_data()) == p


def _grant(role: str) -> dict[str, Any]:
    return {
        "principal": "alice",
        "role": role,
        "kind": "jump_host",
        "targets": ["jump-1"],
    }


def test_access_grant_round_trips_with_a_custom_role() -> None:
    grant = AccessGrantSpec.parse(_grant("acme.soc_lead"))
    assert grant.role == "acme.soc_lead"
    assert AccessGrantSpec.from_json(grant.to_json()) == grant
    assert AccessGrantSpec.from_yaml(grant.to_yaml()) == grant
    with pytest.raises(DomainValidationError):
        AccessGrantSpec.parse(_grant("Not A Role"))
    assert AccessGrantSpec.parse(_grant("trainee")).role is Role.TRAINEE


def test_approval_record_round_trips_with_a_custom_role() -> None:
    ids = SequentialIdFactory()
    data = {
        "approval_id": ids.new_id(IdPrefix.APPROVAL),
        "approver": "olga",
        "approver_role": "acme.release_manager",
        "decided_at": DEFAULT_EPOCH,
        "subject_hash": HASH_A,
    }
    record = ApprovalRecord.parse(data)
    assert record.approver_role == "acme.release_manager"
    assert ApprovalRecord.from_json(record.to_json()) == record
    assert record.compute_hash() == ApprovalRecord.from_yaml(record.to_yaml()).compute_hash()
    with pytest.raises(DomainValidationError):
        ApprovalRecord.parse({**data, "approver_role": "Release Manager"})


@pytest.mark.parametrize(
    "value", ["definition.approve", "reservation.create", "scenario.version.publish", "a.b1_c"]
)
def test_permission_identifiers_have_the_audit_action_shape(value: str) -> None:
    assert PermissionAdapter.validate_python(value) == value
    assert domain.AuditEvent  # same shape as AuditAction
    assert TypeAdapter(domain.AuditAction).validate_python(value) == value


@pytest.mark.parametrize("value", ["", "approve", "Definition.Approve", "a.", ".a", "a b.c", "a.1"])
def test_permission_identifiers_reject_other_shapes(value: str) -> None:
    with pytest.raises(ValidationError):
        PermissionAdapter.validate_python(value)


# ------------------------------------------------------ criterion 5: reservation extension


def _reservation(clock: FixedClock, ids: SequentialIdFactory, **extra: Any) -> Reservation:
    start = clock.now() + timedelta(hours=1)
    return Reservation.parse(
        {
            "id": ids.new_id(IdPrefix.RESERVATION),
            "tenant": "tenant-a",
            "owner": "alice",
            "window": {"start": start, "end": start + timedelta(hours=2)},
            "locks": [
                {
                    "kind": "license",
                    "resource_id": "lic-1",
                    "window": {"start": start, "end": start + timedelta(hours=1)},
                }
            ],
            "correlation_id": ids.new_id(IdPrefix.CORRELATION),
            "idempotency_key": "key-1",
            "created_at": clock.now(),
            **extra,
        }
    )


def test_extending_returns_a_new_reservation_with_the_same_identity() -> None:
    clock, ids = FixedClock(), SequentialIdFactory()
    original = _reservation(clock, ids)
    later = original.window.end + timedelta(hours=3)
    extended = original.extend_to(later)
    assert extended is not original
    assert extended.window.end == later and extended.window.start == original.window.start
    assert extended.id == original.id and extended.correlation_id == original.correlation_id
    assert extended.idempotency_key == original.idempotency_key
    assert extended.locks == original.locks and extended.quota == original.quota
    assert original.window.end == later - timedelta(hours=3)  # original unchanged
    with pytest.raises(ValidationError):
        extended.window = original.window  # type: ignore[misc]
    assert extended.expires_at == later + timedelta(seconds=extended.expiry.grace_seconds)


def test_extension_must_be_strictly_later() -> None:
    clock, ids = FixedClock(), SequentialIdFactory()
    original = _reservation(clock, ids)
    for bad in (
        original.window.end,
        original.window.end - timedelta(seconds=1),
        original.window.start,
    ):
        with pytest.raises(DomainValidationError) as err:
            original.extend_to(bad)
        assert err.value.code == "reservation_extension_not_later"
    with pytest.raises(Exception):  # noqa: B017 - naive datetimes are rejected too
        original.extend_to(original.window.end.replace(tzinfo=None) + timedelta(hours=1))
    extended = original.extend_to(original.window.end + timedelta(minutes=1))
    assert extended.extend_to(extended.window.end + timedelta(minutes=1)).window.end > (
        extended.window.end
    )


# ------------------------------------------------------ criterion 6: shared vocabulary


def test_new_id_prefixes_and_enums() -> None:
    expected = {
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
    assert {name: IdPrefix[name].value for name in expected} == expected
    values = [p.value for p in IdPrefix]
    assert len(values) == len(set(values))
    ids = SequentialIdFactory()
    typed = {
        "SCENARIO": domain.ScenarioId,
        "INSTANCE": domain.InstanceId,
        "NODE_DEFINITION": domain.NodeDefinitionId,
        "CONNECTION": domain.ConnectionId,
        "LIBRARY_ENTRY": domain.LibraryEntryId,
        "ASSET": domain.AssetId,
        "USER": domain.UserId,
        "SESSION": domain.SessionId,
        "ROLE": domain.RoleId,
    }
    for name, annotation in typed.items():
        value = ids.new_id(IdPrefix[name])
        assert is_entity_id(value, IdPrefix[name])
        adapter = TypeAdapter(annotation)
        assert adapter.validate_python(value) == value
        with pytest.raises(ValidationError):
            adapter.validate_python(ids.new_id(IdPrefix.RUN))
    assert [v.value for v in Visibility] == ["private", "shared", "tenant", "platform"]
    assert [v.value for v in HealthStatus] == ["healthy", "degraded", "down", "unknown"]


def test_definition_kind_mapping_uses_existing_node_types() -> None:
    """Firewall, WAF, proxy and workstation map onto existing coarse kinds (docs/domain.md)."""
    mapping = {
        "firewall": domain.NodeType.SECURITY_APPLIANCE,
        "waf": domain.NodeType.SECURITY_APPLIANCE,
        "proxy": domain.NodeType.SECURITY_APPLIANCE,
        "workstation": domain.NodeType.ENDPOINT,
    }
    for name, kind in mapping.items():
        d = NodeDefinition.parse(definition_data(id=name, kind=kind.value))
        assert d.kind is kind
    assert not {"firewall", "waf", "proxy", "workstation"} & {t.value for t in domain.NodeType}
