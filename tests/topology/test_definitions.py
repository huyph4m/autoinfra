"""T44 acceptance 1, 2 and 5: nodes that pin a node definition are validated through a
``DefinitionLookup``; each failure has its own code and names the node and field or port."""

from __future__ import annotations

import time
from typing import Any

import pytest

from cyberrange.domain import (
    DefinitionStatus,
    NodeDefinition,
    NodeDefinitionPin,
    StaticDefinitionLookup,
    Topology,
)
from cyberrange.topology import (
    DEFINITION_CODES,
    StaticApprovalLookup,
    TopologyValidator,
    check_against_schema,
    validate_topology,
)
from cyberrange.topology.definitions import pattern_is_safe

MARKER = "hunter2-MARKER-9f3a"

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "hostname": {"type": "string", "format": "hostname", "maxLength": 20},
        "mtu": {"type": "integer", "minimum": 576, "maximum": 9216, "default": 1500},
        "mode": {"type": "string", "enum": ["static", "ospf"]},
        "admin_password": {"type": "string"},
    },
    "required": ["hostname"],
    "additionalProperties": False,
}


def definition(
    status: DefinitionStatus = DefinitionStatus.APPROVED, **overrides: Any
) -> NodeDefinition:
    data: dict[str, Any] = {
        "id": "acme-router",
        "version": "1.0.0",
        "display_name": "Acme router",
        "category": "network",
        "kind": "router",
        "ports": [{"id": "mgmt", "type": "management"}, {"id": "eth0", "type": "data"}],
        "parameter_schema": SCHEMA,
        "engine": {
            "name": "simulated",
            "entry_point": "iac/main.yaml",
            "inputs": ["hostname", "mtu"],
            "outputs": ["management_address"],
        },
        "status": status,
    }
    data.update(overrides)
    return NodeDefinition.parse(data)


def topo(pin: NodeDefinitionPin | None, **node_overrides: Any) -> Topology:
    node: dict[str, Any] = {
        "id": "r1",
        "type": "router",
        "role": "forwarding",
        "ports": [{"id": "mgmt", "type": "management"}, {"id": "eth0", "type": "data"}],
        "config": {"hostname": "r1"},
    }
    if pin is not None:
        node["definition"] = pin.to_data()
    node.update(node_overrides)
    return Topology.parse({"schema_version": 1, "name": "t", "tenant": "tenant-a", "nodes": [node]})


def report(topology: Topology, *defs: NodeDefinition):
    return validate_topology(
        topology, StaticApprovalLookup(), definitions=StaticDefinitionLookup(defs)
    )


def test_a_valid_pinned_node_has_no_diagnostics() -> None:
    d = definition()
    assert report(topo(d.pin()), d).diagnostics == ()


def test_topologies_without_pins_are_unaffected_by_definitions() -> None:
    plain = topo(None, component=None)
    # no registry configured and no pins: identical to before (no definition diagnostics)
    codes = validate_topology(plain, StaticApprovalLookup()).codes
    assert not set(codes) & set(DEFINITION_CODES)


def _unknown() -> tuple[Topology, list[NodeDefinition]]:
    return topo(definition().pin()), []


def _unapproved() -> tuple[Topology, list[NodeDefinition]]:
    d = definition(DefinitionStatus.IN_REVIEW)
    return topo(d.pin()), [d]


def _deprecated() -> tuple[Topology, list[NodeDefinition]]:
    d = definition(DefinitionStatus.DEPRECATED)
    return topo(d.pin()), [d]


def _digest() -> tuple[Topology, list[NodeDefinition]]:
    d = definition()
    pin = NodeDefinitionPin(id=d.id, version=d.version, digest="sha256:" + "0" * 64)
    return topo(pin), [d]


def _kind() -> tuple[Topology, list[NodeDefinition]]:
    d = definition()
    return topo(d.pin(), type="switch"), [d]


def _param() -> tuple[Topology, list[NodeDefinition]]:
    d = definition()
    return topo(d.pin(), config={"hostname": "r1", "mtu": 100}), [d]


def _port() -> tuple[Topology, list[NodeDefinition]]:
    d = definition()
    ports = [{"id": "mgmt", "type": "management"}, {"id": "eth9", "type": "data"}]
    return topo(d.pin(), ports=ports), [d]


def _port_type() -> tuple[Topology, list[NodeDefinition]]:
    d = definition()
    ports = [{"id": "mgmt", "type": "data"}]
    return topo(d.pin(), ports=ports), [d]


CASES = {
    "definition_unknown": (_unknown, "definition", None),
    "definition_unapproved": (_unapproved, "definition", None),
    "definition_deprecated": (_deprecated, "definition", None),
    "definition_digest_mismatch": (_digest, "definition", None),
    "definition_kind_mismatch": (_kind, "type", None),
    "definition_parameter_invalid": (_param, "config.mtu", None),
    "definition_port_undeclared": (_port, "ports.eth9", "r1:eth9"),
    "definition_port_type_mismatch": (_port_type, "ports.mgmt", "r1:mgmt"),
}


def test_every_definition_code_has_a_case() -> None:
    assert set(CASES) == set(DEFINITION_CODES)


@pytest.mark.parametrize("code", sorted(CASES))
def test_each_failure_has_its_own_code_and_names_node_and_field(code: str) -> None:
    build, field, port = CASES[code]
    topology, defs = build()
    found = report(topology, *defs).with_code(code)
    assert len(found) == 1, code
    diag = found[0]
    assert diag.nodes == ("r1",)
    assert diag.field == field
    assert diag.ports == ((port,) if port else ())
    assert diag.severity.value == "error"
    assert MARKER not in diag.render()


def test_codes_are_distinct_per_failure() -> None:
    seen = set()
    for code, (build, _, _) in CASES.items():
        topology, defs = build()
        codes = set(report(topology, *defs).codes) & set(DEFINITION_CODES)
        assert codes == {code}, (code, codes)
        seen |= codes
    assert seen == set(DEFINITION_CODES)


def test_no_registry_fails_closed() -> None:
    d = definition()
    result = validate_topology(topo(d.pin()), StaticApprovalLookup())
    assert result.codes == ("definition_unknown",)


def test_definition_node_needs_no_image_or_component() -> None:
    d = definition(kind="vm", ports=[{"id": "mgmt", "type": "management"}])
    topology = topo(d.pin(), type="vm", ports=[{"id": "mgmt", "type": "management"}])
    assert report(topology, d).diagnostics == ()


def test_lookup_may_be_a_per_tenant_factory() -> None:
    d = definition()
    tenants: list[str] = []

    def factory(tenant: str) -> StaticDefinitionLookup:
        tenants.append(tenant)
        return StaticDefinitionLookup([d] if tenant == "tenant-a" else [])

    validator = TopologyValidator(StaticApprovalLookup(), definitions=factory)
    assert validator.validate(topo(d.pin())).ok
    assert tenants == ["tenant-a"]


def test_a_secret_value_is_never_echoed_in_a_diagnostic() -> None:
    d = definition()
    topology = topo(d.pin(), config={"hostname": "r1", "mode": MARKER})
    result = report(topology, d)
    assert result.with_code("definition_parameter_invalid")
    assert MARKER not in result.render()
    assert MARKER not in str([x.to_data() for x in result.diagnostics])


def test_secret_reference_satisfies_a_string_parameter() -> None:
    d = definition()
    config = {"hostname": "r1", "admin_password": {"ref": "secret://tenant-a/r1/admin"}}
    assert report(topo(d.pin(), config=config), d).diagnostics == ()


# ------------------------------------------------------------- schema evaluator


def issues(schema: dict[str, Any], value: Any) -> list[str]:
    return [i.path for i in check_against_schema(schema, value, "v")]


def test_schema_evaluator_covers_the_documented_subset() -> None:
    assert issues({"type": "integer"}, True) == ["v"]
    assert issues({"type": "integer"}, 3.0) == []
    assert issues({"type": "number", "minimum": 1}, 0.5) == ["v"]
    assert issues({"type": "string", "minLength": 3}, "ab") == ["v"]
    assert issues({"type": "string", "pattern": "^a+$"}, "aab") == ["v"]
    assert issues({"type": "string", "format": "cidr"}, "10.0.0.0/8") == []
    assert issues({"type": "string", "format": "ipv4"}, "999.1.1.1") == ["v"]
    assert issues({"type": "string", "format": "uri"}, "not a uri") == ["v"]
    assert issues({"enum": [1, 2]}, True) == ["v"]
    assert issues({"const": "x"}, "x") == []
    assert issues({"type": "array", "items": {"type": "string"}, "maxItems": 2}, ["a", 1]) == [
        "v[1]"
    ]
    nested = {"type": "object", "properties": {"a": {"type": "object", "required": ["b"]}}}
    assert issues(nested, {"a": {}}) == ["v.a.b"]


def test_unsafe_patterns_are_refused_not_run() -> None:
    assert not pattern_is_safe("(a+)+$")
    assert not pattern_is_safe("(a|aa)*")
    assert not pattern_is_safe(r"(a)\1")
    assert not pattern_is_safe("(?=a)a")
    assert not pattern_is_safe("a*a*a*a*")
    assert not pattern_is_safe("a++")
    assert not pattern_is_safe("^*")
    assert pattern_is_safe("^[a-z0-9-]+$")
    assert pattern_is_safe("^[a-z][a-z0-9_-]*$")  # the T43 starter pattern
    assert pattern_is_safe("^a+$")
    assert not pattern_is_safe(r"^\d{1,3}(\.\d{1,3}){3}$")  # quantified group
    assert issues({"type": "string", "pattern": "(a+)+$"}, "a" * 40 + "!") == ["v"]


REGRESSIONS = {
    "bounded": ("a{1,1000}a{1,1000}a{1,1000}a{1,1000}b", "a" * 1000),
    "empty_braces": ("a{,}a{,}a{,}a{,}b", "a" * 300),
    "optionals": ("a?" * 25 + "a" * 25, "a" * 25),
}


@pytest.mark.parametrize("name", sorted(REGRESSIONS))
def test_catastrophic_patterns_are_refused_quickly(name: str) -> None:
    """Review round 1: bounded and optional quantifiers used to slip through the screen."""
    pattern, value = REGRESSIONS[name]
    started = time.monotonic()
    assert not pattern_is_safe(pattern)
    assert issues({"type": "string", "pattern": pattern}, value) == ["v"]
    assert time.monotonic() - started < 0.5


def test_a_safe_pattern_on_a_long_value_is_refused_by_the_input_cap() -> None:
    started = time.monotonic()
    assert issues({"type": "string", "pattern": "^[a-z]+$"}, "a" * 5000) == ["v"]
    assert issues({"type": "string", "pattern": "^[a-z]+$"}, "a" * 200) == []
    assert time.monotonic() - started < 0.5
