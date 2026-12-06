"""Starter scenario templates (T51): built on starter definitions, validated, deterministic."""

from __future__ import annotations

import copy
import ipaddress
from typing import Any

import pytest
import yaml

from cyberrange.catalog import (
    STARTER_IDS,
    CatalogLoadError,
    ComponentCatalog,
    DefinitionRegistry,
    TemplateCatalog,
    TemplateCategory,
    TemplateDeprecatedError,
    TemplateError,
    TemplateNotFoundError,
    VariableError,
    install_starters,
)
from cyberrange.domain import (
    DomainValidationError,
    FixedClock,
    NodeRole,
    NodeType,
    PlatformRole,
    Principal,
    RecordingAuditSink,
    SequentialIdFactory,
)

TENANT = "tenant-a"
STARTERS = {"single-vm-sandbox", "web-app-waf-proxy", "segmented-network"}
LEGACY = {"trainee-sandbox", "inline-dut", "passive-ids", "edr", "database-firewall"}


def _registry(*, install: bool = True) -> DefinitionRegistry:
    registry = DefinitionRegistry(
        clock=FixedClock(), ids=SequentialIdFactory(), audit=RecordingAuditSink()
    )
    if install:
        install_starters(registry)
    return registry


@pytest.fixture(scope="module")
def registry() -> DefinitionRegistry:
    return _registry()


@pytest.fixture(scope="module")
def components() -> ComponentCatalog:
    return ComponentCatalog.load_default()


@pytest.fixture(scope="module")
def catalog(components: ComponentCatalog, registry: DefinitionRegistry) -> TemplateCatalog:
    return TemplateCatalog.load_default(components, starters=True, definitions=registry.lookup)


def _starter_cases() -> list[tuple[str, str]]:
    found = []
    base = TemplateCatalog.load_default(starters=True)
    for template in base.templates():
        if template.id not in STARTERS:
            continue
        for case in template.boundary_cases():
            found.append((template.id, ",".join(f"{k}={v}" for k, v in case.items()) or "defaults"))
    return found


def _case(template_id: str, case_id: str) -> dict[str, Any]:
    if case_id == "defaults":
        return {}
    template = TemplateCatalog.load_default(starters=True).template(template_id)
    for case in template.boundary_cases():
        if ",".join(f"{k}={v}" for k, v in case.items()) == case_id:
            return case
    raise AssertionError(case_id)


def _text(**overrides: Any) -> str:
    """A minimal valid starter template file (one switch), with ``overrides`` applied."""
    data: dict[str, Any] = {
        "schema_version": 1,
        "id": "mini",
        "version": 1,
        "display_name": "Mini",
        "category": "starter",
        "icon": "sandbox",
        "description": "Minimal starter.",
        "safety_class": "standard_training",
        "variables": {"count": {"type": "integer", "min": 1, "max": 3, "default": 1}},
        "topology": {
            "name": "Mini",
            "nodes": [
                {
                    "id": "sw",
                    "definition": "switch",
                    "role": "forwarding",
                    "config": {"hostname": "sw"},
                    "ports": [{"id": "eth0", "type": "data"}],
                }
            ],
        },
    }
    data.update(overrides)
    return yaml.safe_dump(copy.deepcopy(data))


def _load(components: ComponentCatalog, text: str) -> TemplateCatalog:
    return TemplateCatalog.from_yaml_texts(components, {"mini.yaml": text})


# ------------------------------------------------------------------ what ships


def test_the_starters_ship_beside_the_unchanged_evaluation_templates(
    catalog: TemplateCatalog, components: ComponentCatalog
) -> None:
    assert {t.id for t in catalog.templates()} == STARTERS | LEGACY
    assert {t.id for t in TemplateCatalog.load_default(components).templates()} == LEGACY
    for template_id in STARTERS:
        entry = catalog.template(template_id).gallery_entry()
        assert entry["category"] == TemplateCategory.STARTER.value
        assert entry["definitions"]
    assert not catalog.template("trainee-sandbox").gallery_entry()["definitions"]


def test_starter_nodes_pin_only_starter_definitions_and_carry_no_iac(
    catalog: TemplateCatalog, registry: DefinitionRegistry
) -> None:
    lookup = registry.lookup(tenant=TENANT)
    for template_id in sorted(STARTERS):
        topology = catalog.instantiate(template_id, tenant=TENANT)
        assert topology.nodes
        for node in topology.nodes:
            assert node.component is None and node.image is None
            assert node.definition is not None and node.definition.id in STARTER_IDS
            assert lookup.resolve(node.definition).usable
            assert node.type in set(NodeType)
        text = topology.to_json()
        for forbidden in ("main.sim", "local-exec", "provisioner", "entry_point"):
            assert forbidden not in text


def test_the_three_demo_shapes(catalog: TemplateCatalog) -> None:
    def kinds(template_id: str, **variables: Any) -> list[str]:
        topology = catalog.instantiate(template_id, variables, tenant=TENANT)
        return sorted(n.definition.id for n in topology.nodes if n.definition)

    assert kinds("single-vm-sandbox") == ["switch", "vm"]
    assert kinds("web-app-waf-proxy") == ["docker-container", "proxy", "waf", "workstation"]
    segmented = kinds("segmented-network", workstation_count=2)
    assert segmented.count("router") == 1 and segmented.count("firewall") == 1
    assert segmented.count("workstation") == 2 and segmented.count("switch") >= 1


# ------------------------------------------------------------------- criterion 1


@pytest.mark.parametrize(("template_id", "case_id"), _starter_cases())
def test_every_starter_validates_clean_at_defaults_and_each_boundary(
    catalog: TemplateCatalog, template_id: str, case_id: str
) -> None:
    topology, report = catalog.instantiate_validated(
        template_id, _case(template_id, case_id), tenant=TENANT
    )
    assert not report.errors, [(d.code, d.message) for d in report.errors]
    assert not report.diagnostics, [(d.code, d.message) for d in report.diagnostics]
    assert report.topology_hash == topology.compute_hash()


def test_a_starter_is_refused_when_the_registry_does_not_hold_its_definitions(
    components: ComponentCatalog,
) -> None:
    bare = TemplateCatalog.load_default(
        components, starters=True, definitions=_registry(install=False).lookup
    )
    _, report = bare.instantiate_validated("single-vm-sandbox", {}, tenant=TENANT)
    assert {d.code for d in report.errors} == {"definition_unknown"}
    unconfigured = TemplateCatalog.load_default(components, starters=True)
    _, report = unconfigured.instantiate_validated("single-vm-sandbox", {}, tenant=TENANT)
    assert report.errors  # no registry at all: fail closed, never a default allow


# ------------------------------------------------------------------- criterion 2


@pytest.mark.parametrize(
    ("template_id", "variables", "code"),
    [
        ("segmented-network", {"workstation_count": 0}, "variable_out_of_range"),
        ("segmented-network", {"workstation_count": 51}, "variable_out_of_range"),
        ("segmented-network", {"workstation_count": -3}, "variable_out_of_range"),
        ("segmented-network", {"workstation_count": "3"}, "variable_type"),
        ("segmented-network", {"workstation_count": 2.0}, "variable_type"),
        ("segmented-network", {"workstation_count": True}, "variable_type"),
        ("segmented-network", {"workstation_count": None}, "variable_type"),
        ("segmented-network", {"firewall_default_action": "permit"}, "variable_not_allowed"),
        ("segmented-network", {"firewall_default_action": 1}, "variable_type"),
        ("single-vm-sandbox", {"vcpu": 9}, "variable_out_of_range"),
        ("single-vm-sandbox", {"memory_mb": 511}, "variable_out_of_range"),
        ("single-vm-sandbox", {"vm_image": "windows-xp"}, "variable_not_allowed"),
        ("web-app-waf-proxy", {"app_port": 0}, "variable_out_of_range"),
        ("web-app-waf-proxy", {"app_port": 65536}, "variable_out_of_range"),
        ("web-app-waf-proxy", {"waf_mode": "off"}, "variable_not_allowed"),
        ("web-app-waf-proxy", {"app_image": "evil/image:latest"}, "variable_not_allowed"),
        # undeclared: another template's variable, an invented one, an engine parameter
        ("web-app-waf-proxy", {"workstation_count": 2}, "variable_unknown"),
        ("single-vm-sandbox", {"hostname": "x"}, "variable_unknown"),
        ("single-vm-sandbox", {"vcpu": 2, "iac": "main.tf"}, "variable_unknown"),
    ],
)
def test_bad_variables_are_rejected(
    catalog: TemplateCatalog, template_id: str, variables: dict[str, Any], code: str
) -> None:
    with pytest.raises(VariableError) as err:
        catalog.instantiate(template_id, variables, tenant=TENANT)
    assert err.value.code == code
    assert "main.tf" not in str(err.value) or code == "variable_unknown"


def test_a_rejected_value_is_never_echoed(catalog: TemplateCatalog) -> None:
    marker = "marker-secret-9d41"
    with pytest.raises(VariableError) as err:
        catalog.instantiate("single-vm-sandbox", {"vm_image": marker}, tenant=TENANT)
    assert marker not in str(err.value) and marker not in repr(err.value.details)


# ------------------------------------------------------------------- criterion 3


def _workstations(catalog: TemplateCatalog, count: int) -> Any:
    return catalog.instantiate("segmented-network", {"workstation_count": count}, tenant=TENANT)


@pytest.mark.parametrize("count", [1, 2, 3, 10, 49, 50])
def test_the_workstation_count_makes_that_many_workstations(
    catalog: TemplateCatalog, count: int
) -> None:
    topology = _workstations(catalog, count)
    workstations = [n for n in topology.nodes if n.definition and n.definition.id == "workstation"]
    assert len(workstations) == count
    assert all(n.role is NodeRole.ENDPOINT for n in workstations)
    assert topology.variables["workstation_count"] == count
    # every workstation is reachable: it has exactly one link, to an access switch
    for node in workstations:
        links = [lk for lk in topology.links if lk.touches(node.id)]
        assert len(links) == 1


@pytest.mark.parametrize("count", [1, 2, 7, 50])
def test_workstation_addressing_does_not_overlap(catalog: TemplateCatalog, count: int) -> None:
    topology = _workstations(catalog, count)
    addresses = [
        ipaddress.ip_interface(str(p.address))
        for n in topology.nodes
        for p in n.ports
        if p.address is not None
    ]
    assert len({a.ip for a in addresses}) == len(addresses)  # no address used twice
    lan = ipaddress.ip_network("10.80.1.0/24")
    ws_ips = [
        ipaddress.ip_interface(str(p.address)).ip
        for n in topology.nodes
        if n.definition and n.definition.id == "workstation"
        for p in n.ports
        if p.address
    ]
    assert len(set(ws_ips)) == count and all(ip in lan for ip in ws_ips)
    firewall_inside = ipaddress.ip_interface("10.80.1.1/24").ip
    assert firewall_inside not in ws_ips
    _, report = catalog.instantiate_validated(
        "segmented-network", {"workstation_count": count}, tenant=TENANT
    )
    assert not report.diagnostics


def test_the_workstation_chain_is_one_connected_segment(catalog: TemplateCatalog) -> None:
    topology = _workstations(catalog, 6)
    seen = {"firewall"}
    frontier = ["firewall"]
    while frontier:
        here = frontier.pop()
        for link in topology.links:
            if link.touches(here):
                other = link.other_end(here).node
                if other not in seen:
                    seen.add(other)
                    frontier.append(other)
    assert {n.id for n in topology.nodes} == seen


# ------------------------------------------------------------------- criterion 4


def test_instantiation_is_deterministic(
    components: ComponentCatalog, registry: DefinitionRegistry, catalog: TemplateCatalog
) -> None:
    other = TemplateCatalog.load_default(components, starters=True, definitions=registry.lookup)
    for template_id, case_id in _starter_cases():
        variables = _case(template_id, case_id)
        a = catalog.instantiate(template_id, variables, tenant=TENANT)
        b = catalog.instantiate(template_id, variables, tenant=TENANT)
        c = other.instantiate(template_id, dict(reversed(list(variables.items()))), tenant=TENANT)
        assert a.compute_hash() == b.compute_hash() == c.compute_hash()
        assert a.to_json() == b.to_json()


def test_different_variables_give_different_hashes_and_record_the_template(
    catalog: TemplateCatalog,
) -> None:
    a = _workstations(catalog, 3)
    b = _workstations(catalog, 4)
    assert a.compute_hash() != b.compute_hash()
    assert a.variables["template"] == "segmented-network"
    assert a.variables["template_version"] == catalog.template("segmented-network").version


def test_the_name_does_not_leak_between_tenants(catalog: TemplateCatalog) -> None:
    a = catalog.instantiate("single-vm-sandbox", tenant="tenant-a")
    b = catalog.instantiate("single-vm-sandbox", tenant="tenant-b")
    assert a.tenant == "tenant-a" and b.tenant == "tenant-b"
    assert a.nodes == b.nodes


# ------------------------------------------------------------------- criterion 5


def test_a_well_formed_starter_file_loads(components: ComponentCatalog) -> None:
    assert _load(components, _text()).template("mini").definition_ids() == ["switch"]


@pytest.mark.parametrize(
    ("override", "needle"),
    [
        ({"schema_version": 2}, "schema_version"),
        ({"category": "demo"}, "category"),
        ({"surprise": 1}, "surprise"),
        ({"safety_class": "prohibited"}, "prohibited"),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [
                        {
                            "id": "a",
                            "definition": "not-a-starter",
                            "role": "forwarding",
                            "ports": [],
                        }
                    ],
                }
            },
            "starter definitions",
        ),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [{"id": "a", "definition": "switch", "ports": []}],
                }
            },
            "must set its role",
        ),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [
                        {
                            "id": "a",
                            "definition": "switch",
                            "component": "generic-vm",
                            "role": "forwarding",
                        }
                    ],
                }
            },
            "both a component and a definition",
        ),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [{"id": "a", "component": "generic-vm", "role": "endpoint"}],
                }
            },
            "role is only set",
        ),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [
                        {
                            "id": "a-{{missing}}",
                            "definition": "switch",
                            "role": "forwarding",
                        }
                    ],
                }
            },
            "unknown placeholder",
        ),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [
                        {
                            "item": {"id": "a{{i}}", "definition": "switch", "role": "forwarding"},
                            "repeat": {"var": "i", "count": "count", "start": 0},
                        }
                    ],
                }
            },
            "repeat.start",
        ),
        (
            {
                "topology": {
                    "name": "x",
                    "nodes": [
                        {
                            "item": {
                                "id": "a{{i * 2}}",
                                "definition": "switch",
                                "role": "forwarding",
                            },
                            "repeat": {"var": "i", "count": "count"},
                        }
                    ],
                }
            },
            "malformed placeholder",
        ),
    ],
)
def test_malformed_files_fail_at_load_with_a_precise_error(
    components: ComponentCatalog, override: dict[str, Any], needle: str
) -> None:
    with pytest.raises(CatalogLoadError) as err:
        _load(components, _text(**override))
    assert err.value.details["file"] == "mini.yaml"
    assert needle in str(err.value.details["errors"]) or needle in str(err.value)


@pytest.mark.parametrize(
    ("node", "needle"),
    [
        ({"id": "a", "definition": "switch", "role": "forwarding", "image": "x"}, "image"),
        (
            {
                "id": "a",
                "definition": "switch",
                "role": "forwarding",
                "ports": [{"id": "nope", "type": "data"}],
            },
            "template_port_type",
        ),
        (
            {
                "id": "a",
                "definition": "switch",
                "role": "forwarding",
                "ports": [{"id": "mgmt", "type": "data"}],
            },
            "template_port_type",
        ),
        ({"id": "a", "definition": "switch", "role": "wizard"}, "template_topology_invalid"),
    ],
)
def test_a_definition_node_cannot_override_or_misuse_its_definition(
    components: ComponentCatalog, node: dict[str, Any], needle: str
) -> None:
    text = _text(topology={"name": "x", "nodes": [node]})
    with pytest.raises(CatalogLoadError) as err:
        _load(components, text)
    assert needle in str(err.value.details) or needle in str(err.value)


def test_offsetting_a_non_integer_placeholder_is_refused(components: ComponentCatalog) -> None:
    text = _text(
        variables={"flavour": {"type": "enum", "allowed": ["a"], "default": "a"}},
        topology={
            "name": "x",
            "nodes": [{"id": "n{{ flavour + 1 }}", "definition": "switch", "role": "forwarding"}],
        },
    )
    with pytest.raises(CatalogLoadError) as err:
        _load(components, text)
    assert "template_placeholder_type" in str(err.value.details)


def test_the_shipped_starter_files_load_with_zero_errors(components: ComponentCatalog) -> None:
    assert len(TemplateCatalog.load_default(components, starters=True)) == len(STARTERS | LEGACY)


# ----------------------------------------------------------------- the language


def test_offsets_and_start_build_chains(components: ComponentCatalog) -> None:
    text = _text(
        variables={"count": {"type": "integer", "min": 1, "max": 5, "default": 4}},
        topology={
            "name": "chain",
            "nodes": [
                {
                    "item": {
                        "id": "s{{i}}",
                        "definition": "switch",
                        "role": "forwarding",
                        "config": {"hostname": "s{{i}}"},
                        "ports": [{"id": "eth0", "type": "data"}, {"id": "eth1", "type": "data"}],
                    },
                    "repeat": {"var": "i", "count": "count"},
                }
            ],
            "links": [
                {
                    "item": {
                        "id": "l{{i}}",
                        "type": "l2_segment",
                        "endpoints": ["s{{ i - 1 }}:eth1", "s{{i}}:eth0"],
                    },
                    "repeat": {"var": "i", "count": "count", "start": 2},
                }
            ],
        },
    )
    cat = _load(components, text)
    topology = cat.instantiate("mini", tenant=TENANT)
    assert [link.id for link in topology.links] == ["l2", "l3", "l4"]
    assert str(topology.links[0].endpoints[0]) == "s1:eth1"
    one = cat.instantiate("mini", {"count": 1}, tenant=TENANT)
    assert one.links == ()  # start beyond count expands to nothing


def test_unknown_template_is_not_found(catalog: TemplateCatalog) -> None:
    with pytest.raises(TemplateNotFoundError):
        catalog.instantiate("nope", tenant=TENANT)


def test_a_starter_expansion_error_is_a_template_error(catalog: TemplateCatalog) -> None:
    with pytest.raises(TemplateError):
        catalog.instantiate("single-vm-sandbox", {"vcpu": "many"}, tenant=TENANT)


def test_a_deprecated_starter_definition_fails_validation_and_nothing_is_substituted(
    components: ComponentCatalog,
) -> None:
    from cyberrange.domain import DefinitionStatus

    registry = _registry()
    admin = Principal(id="ops", tenant=TENANT, roles=(PlatformRole.PLATFORM_ADMIN.value,))
    switch = next(r for r in registry.list(admin) if r.definition_id == "switch")
    retired = registry.deprecate(admin, switch.id, reason="retired in test")
    assert retired.status is DefinitionStatus.DEPRECATED
    catalog = TemplateCatalog.load_default(components, starters=True, definitions=registry.lookup)
    _, report = catalog.instantiate_validated("single-vm-sandbox", {}, tenant=TENANT)
    bad = [d for d in report.errors if d.code == "definition_deprecated"]
    assert bad and all("switch" in d.message for d in bad)
    assert {d.code for d in report.errors} == {"definition_deprecated"}  # vm is untouched
    # the other starters still validate; the deprecated one is never swapped for another
    _, other = catalog.instantiate_validated("web-app-waf-proxy", {}, tenant=TENANT)
    assert not other.errors


def test_deprecating_a_platform_template_hides_it_and_refuses_instantiation(
    components: ComponentCatalog, registry: DefinitionRegistry
) -> None:
    clock = FixedClock()
    cat = TemplateCatalog.load_default(components, starters=True, definitions=registry.lookup)
    assert not cat.is_deprecated("single-vm-sandbox")
    assert cat.entry("single-vm-sandbox")["status"] == "approved"

    with pytest.raises(DomainValidationError) as secret_err:
        cat.deprecate(
            "single-vm-sandbox",
            actor="admin-1",
            at=clock.now(),
            reason="password=marker-secret-991",
        )
    assert secret_err.value.code == "secret_value_forbidden"
    assert not cat.is_deprecated("single-vm-sandbox")

    retired = cat.deprecate(
        "single-vm-sandbox",
        actor="admin-1",
        at=clock.now(),
        reason="Replaced by segmented-network",
    )
    assert retired["status"] == "deprecated"
    assert retired["deprecated_by"] == "admin-1"
    assert retired["deprecation_reason"] == "Replaced by segmented-network"
    assert cat.is_deprecated("single-vm-sandbox")

    assert "single-vm-sandbox" not in {e["id"] for e in cat.gallery()}
    assert "single-vm-sandbox" not in {e["id"] for e in cat.entries()}
    assert "single-vm-sandbox" in {e["id"] for e in cat.entries(include_deprecated=True)}

    with pytest.raises(TemplateDeprecatedError) as err:
        cat.instantiate("single-vm-sandbox", tenant=TENANT)
    assert err.value.code == "template_deprecated"

    with pytest.raises(TemplateDeprecatedError):
        cat.instantiate_validated("single-vm-sandbox", {}, tenant=TENANT)

    with pytest.raises(TemplateDeprecatedError):
        cat.deprecate("single-vm-sandbox", actor="admin-1", at=clock.now(), reason="again")
