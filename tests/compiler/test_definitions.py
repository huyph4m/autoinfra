"""T44 acceptance 3, 4 and 6: definition-backed node steps, teardown through the same
engine, refusal before any side effect, and the expiry policy of compiled reservations."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from cyberrange.catalog import (
    ChainedApprovalLookup,
    ComponentCatalog,
    DefinitionRegistry,
    install_starters,
    starter_packages,
)
from cyberrange.compiler import (
    DEFAULT_EXPIRY_POLICY,
    CompilationError,
    TopologyCompiler,
)
from cyberrange.domain import (
    DefinitionStatus,
    ExpiryPolicy,
    NodeDefinition,
    NodeDefinitionPin,
    PolicyDeniedError,
    StaticDefinitionLookup,
    Topology,
)
from cyberrange.topology import (
    InMemoryRevisionStore,
    RevisionService,
)

from .conftest import BASE, Env, StoreFactory, make_env, window
from .topologies import approved

MARKER = "hunter2-MARKER-9f3a"
SECRET_REF = "secret://tenant-a/app/admin"

VM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "hostname": {"type": "string", "format": "hostname"},
        "vcpu": {"type": "integer", "minimum": 1, "maximum": 8, "default": 2},
        "admin_password": {"type": "string"},
    },
    "required": ["hostname"],
    "additionalProperties": False,
}


def definition(
    def_id: str = "acme-vm",
    kind: str = "vm",
    status: DefinitionStatus = DefinitionStatus.APPROVED,
    version: str = "1.0.0",
    schema: dict[str, Any] | None = None,
    ports: list[dict[str, str]] | None = None,
) -> NodeDefinition:
    return NodeDefinition.parse(
        {
            "id": def_id,
            "version": version,
            "display_name": def_id,
            "category": "lab",
            "kind": kind,
            "ports": ports or [{"id": "eth0", "type": "data"}],
            "parameter_schema": schema if schema is not None else VM_SCHEMA,
            "engine": {
                "name": "simulated",
                "entry_point": "iac/main.yaml",
                "inputs": ["hostname"],
                "outputs": ["console_reference", "management_address"],
            },
            "status": status,
        }
    )


VM = definition()
SWITCH = definition(
    "acme-switch",
    "switch",
    schema={"type": "object", "properties": {}, "additionalProperties": False},
    ports=[{"id": "a", "type": "data"}, {"id": "b", "type": "data"}],
)


def topology(
    vm_pin: NodeDefinitionPin, switch_pin: NodeDefinitionPin, *, linked: bool = True, **vm: Any
) -> Topology:
    app: dict[str, Any] = {
        "id": "app",
        "type": "vm",
        "role": "endpoint",
        "definition": vm_pin.to_data(),
        "config": {"hostname": "app", "admin_password": {"ref": SECRET_REF}},
        "ports": [{"id": "eth0", "type": "data", "address": "10.10.0.5/24"}],
    }
    app.update(vm)
    return Topology.parse(
        {
            "schema_version": 1,
            "name": "defs",
            "tenant": "tenant-a",
            "nodes": [
                app,
                {
                    "id": "lan",
                    "type": "switch",
                    "role": "forwarding",
                    "definition": switch_pin.to_data(),
                    "ports": [{"id": "a", "type": "data"}, {"id": "b", "type": "data"}],
                },
            ],
            "links": (
                [{"id": "l1", "type": "l2_segment", "endpoints": ["app:eth0", "lan:a"]}]
                if linked
                else []
            ),
        }
    )


def compiler_for(env: Env, *defs: NodeDefinition, **kwargs: Any) -> TopologyCompiler:
    return TopologyCompiler(
        inventory=env.inventory,
        reservations=env.reservations,
        allocations=env.allocations,
        registry=env.registry,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        definitions=StaticDefinitionLookup(defs),
        **kwargs,
    )


def compile_ok(env: Env, **kwargs: Any):
    revision = approved(topology(VM.pin(), SWITCH.pin()))
    return compiler_for(env, VM, SWITCH).compile(revision, window=window(), actor="alice", **kwargs)


# ------------------------------------------------------------------ acceptance 3


def test_node_steps_name_definition_engine_and_inputs(env: Env) -> None:
    result = compile_ok(env, connection="conn-lab")
    bound = {s.realisation.node: s for s in result.plan.steps if s.realisation}
    assert set(bound) == {"app", "lan"}
    app = bound["app"]
    assert app.operation == "compute.vm.clone"
    r = app.realisation
    assert r.definition == VM.pin()
    assert (r.engine, r.entry_point) == ("simulated", "iac/main.yaml")
    # validated parameters, schema default filled in, credential only as a reference
    assert dict(r.parameters) == {
        "hostname": "app",
        "vcpu": 2,
        "admin_password": SECRET_REF,
    }
    ctx = json.loads(json.dumps(r.context, default=dict))
    assert ctx["names"]["node"] == "app"
    assert ctx["connection"] == "conn-lab"
    assert ctx["attachments"][0]["port"] == "eth0"
    assert ctx["attachments"][0]["segment"] == "lan"
    assert ctx["addresses"][0]["address"] == "10.10.0.5/24"
    assert ctx["addresses"][0]["subnet"]  # the allocated subnet of the segment
    assert bound["lan"].operation == "network.segment.create"
    assert bound["lan"].realisation.definition == SWITCH.pin()


def test_the_plan_never_carries_a_secret_value(env: Env) -> None:
    result = compile_ok(env)
    assert MARKER not in result.plan.model_dump_json()


def test_plan_compiled_earlier_is_unaffected_by_a_later_version(env: Env) -> None:
    result = compile_ok(env)
    before = result.plan.compute_hash()
    v2 = definition(version="2.0.0", schema={"type": "object", "properties": {}})
    old = definition(status=DefinitionStatus.DEPRECATED)
    later = StaticDefinitionLookup([old, v2, SWITCH])
    assert later.resolve(VM.pin()).status.value == "deprecated"
    assert result.plan.compute_hash() == before
    assert result.plan.step(next(s.id for s in result.plan.steps if s.realisation)).realisation
    pins = {s.realisation.definition for s in result.plan.steps if s.realisation}
    assert VM.pin() in pins and v2.pin() not in pins


# ------------------------------------------------------------------ acceptance 4


def test_expected_results_list_declared_outputs(env: Env) -> None:
    result = compile_ok(env)
    got = {e.node: e for e in result.plan.expected_results}
    assert set(got) == {"app", "lan"}
    assert got["app"].outputs == ("console_reference", "management_address")
    assert got["app"].definition == VM.pin() and got["app"].engine == "simulated"


def test_teardown_removes_every_node_through_the_creating_engine(env: Env) -> None:
    result = compile_ok(env)
    removal = {s.realisation.node: s for s in result.teardown.steps if s.realisation}
    assert set(removal) == {"app", "lan"}
    assert removal["app"].operation == "compute.workload.delete"
    assert removal["lan"].operation == "network.segment.delete"
    for node, pin in (("app", VM.pin()), ("lan", SWITCH.pin())):
        r = removal[node].realisation
        assert (r.definition, r.engine, r.entry_point) == (pin, "simulated", "iac/main.yaml")
        assert dict(r.parameters) == {}


# ------------------------------------------------------- acceptance 1 at compile time


def _pins(vm: NodeDefinition, sw: NodeDefinition = SWITCH) -> tuple[NodeDefinitionPin, ...]:
    return vm.pin(), sw.pin()


REFUSALS = {
    "definition_unknown": (lambda: (definition("other").pin(), SWITCH.pin()), [VM, SWITCH], {}),
    "definition_unapproved": (
        lambda: _pins(definition(status=DefinitionStatus.IN_REVIEW)),
        [definition(status=DefinitionStatus.IN_REVIEW), SWITCH],
        {},
    ),
    "definition_deprecated": (
        lambda: _pins(definition(status=DefinitionStatus.DEPRECATED)),
        [definition(status=DefinitionStatus.DEPRECATED), SWITCH],
        {},
    ),
    "definition_digest_mismatch": (
        lambda: (
            NodeDefinitionPin(id="acme-vm", version="1.0.0", digest="sha256:" + "1" * 64),
            SWITCH.pin(),
        ),
        [VM, SWITCH],
        {},
    ),
    "definition_parameter_invalid": (
        lambda: _pins(VM),
        [VM, SWITCH],
        {"config": {"hostname": "app", "vcpu": 99}},
    ),
    "definition_port_undeclared": (
        lambda: _pins(VM),
        [VM, SWITCH],
        {"ports": [{"id": "eth7", "type": "data"}], "linked": False},
    ),
}


@pytest.mark.parametrize("code", sorted(REFUSALS))
def test_bad_definitions_are_refused_before_any_side_effect(env: Env, code: str) -> None:
    pins, defs, overrides = REFUSALS[code]
    vm_pin, sw_pin = pins()
    overrides = dict(overrides)
    revision = approved(topology(vm_pin, sw_pin, **overrides))
    with pytest.raises(CompilationError) as info:
        compiler_for(env, *defs).compile(revision, window=window(), actor="alice")
    assert info.value.code == code
    finding = info.value.details["findings"][0]
    assert finding["node"] == "app" and finding["field"]
    assert env.reservations.list(tenant="tenant-a") == ()
    assert env.allocations.list() == ()
    failures = [
        e for e in env.audit.find(action="compiler.compile") if e.outcome.value != "success"
    ]
    assert failures and failures[-1].details["error"] == code


def test_pins_without_a_registry_fail_closed(env: Env) -> None:
    revision = approved(topology(VM.pin(), SWITCH.pin()))
    with pytest.raises(CompilationError) as info:
        env.compiler.compile(revision, window=window(), actor="alice")
    assert info.value.code == "definition_lookup_unavailable"
    assert env.reservations.list(tenant="tenant-a") == ()


def test_several_distinct_problems_give_definition_invalid(env: Env) -> None:
    revision = approved(topology(VM.pin(), SWITCH.pin(), config={"hostname": "app", "vcpu": 99}))
    with pytest.raises(CompilationError) as info:
        compiler_for(env, VM).compile(revision, window=window(), actor="alice")
    assert info.value.code == "definition_invalid"
    codes = {f["code"] for f in info.value.details["findings"]}
    assert codes == {"definition_unknown", "definition_parameter_invalid"}


def test_a_definition_node_without_image_is_refused_on_a_vcenter_site() -> None:
    """No engine realises definitions on vCenter yet (T52): refused at compile time, in the
    pre-reservation operation check, not by cloning a template that does not exist."""
    from cyberrange.compiler import planner
    from cyberrange.compiler.placement import select_site
    from cyberrange.inventory import Inventory
    from cyberrange.inventory.accounting import availability

    from .esxi import build_esxi_registry, esxi_site_dict

    inventory = Inventory.parse({"sites": [esxi_site_dict("esxi-1")]})
    site = inventory.site("esxi-1")
    topo = topology(VM.pin(), SWITCH.pin())
    placement = select_site(topo, inventory, {"esxi-1": availability(site, window(), [])})
    with pytest.raises(CompilationError) as info:
        planner.unsupported_operations(topo, site, placement, build_esxi_registry("esxi-1"))
    assert info.value.code == "definition_not_realisable"


# ------------------------------------------------------------------ acceptance 5


def test_topologies_without_pins_ignore_the_definition_lookup(store_factory: StoreFactory) -> None:
    from .topologies import inline_topology

    env = make_env(store_factory())
    revision = approved(inline_topology())
    plain = env.compiler.compile(revision, window=window(), actor="a")
    with_lookup = compiler_for(make_env(store_factory())).compile(
        revision, window=window(), actor="a"
    )
    assert plain.plan.compute_hash() == with_lookup.plan.compute_hash()
    assert not plain.plan.expected_results
    assert all(s.realisation is None for s in plain.plan.steps)


# ------------------------------------------------------------------ acceptance 6


def test_compiled_reservation_carries_the_default_expiry_policy(env: Env) -> None:
    result = compile_ok(env)
    assert result.reservation.reservation.expiry == DEFAULT_EXPIRY_POLICY
    assert DEFAULT_EXPIRY_POLICY.max_extensions > 0


def test_an_extension_within_the_allowance_succeeds_end_to_end(env: Env) -> None:
    result = compile_ok(env)
    rid = result.reservation.id
    extended = env.reservations.extend(rid, new_end=BASE + timedelta(hours=6), actor="alice")
    assert extended.extensions == 1
    assert extended.reservation.window.end == BASE + timedelta(hours=6)
    for hours in (7, 8):
        env.reservations.extend(rid, new_end=BASE + timedelta(hours=hours), actor="alice")
    with pytest.raises(PolicyDeniedError) as info:  # the allowance is still enforced
        env.reservations.extend(rid, new_end=BASE + timedelta(hours=9), actor="alice")
    assert info.value.code == "extension_limit"


def test_expiry_comes_from_the_request_then_the_site_then_the_default(env: Env) -> None:
    explicit = ExpiryPolicy(grace_seconds=600, max_extensions=0)
    revision = approved(topology(VM.pin(), SWITCH.pin()))
    result = compiler_for(env, VM, SWITCH).compile(
        revision, window=window(), actor="alice", expiry=explicit
    )
    assert result.reservation.reservation.expiry == explicit
    with pytest.raises(PolicyDeniedError) as info:
        env.reservations.extend(
            result.reservation.id, new_end=BASE + timedelta(hours=6), actor="alice"
        )
    assert info.value.code == "extension_limit"
    site_policy = ExpiryPolicy(max_extensions=5)
    site = compiler_for(env, VM, SWITCH, site_expiry={"lab-1": site_policy}).compile(
        revision, window=window(), actor="alice"
    )
    assert site.reservation.reservation.expiry == site_policy


# ----------------------------------- wiring: registry + ChainedApprovalLookup + service


def test_registry_lookup_drives_validation_approval_and_compile(env: Env) -> None:
    registry = DefinitionRegistry(clock=env.clock, ids=env.ids, audit=env.audit)
    install_starters(registry)
    pins = {p.manifest.id: p.manifest.pin() for p in starter_packages()}
    pin = pins["vm"]
    scoped = registry.lookup(tenant="tenant-a")
    service = RevisionService(
        store=InMemoryRevisionStore(),
        approvals=ChainedApprovalLookup(ComponentCatalog.load_default(), scoped),
        definitions=registry.lookup,  # per-tenant factory: tenant-scoped reads
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
    )
    topo = Topology.parse(
        {
            "schema_version": 1,
            "name": "starter",
            "tenant": "tenant-a",
            "nodes": [
                {
                    "id": "box",
                    "type": "vm",
                    "role": "endpoint",
                    "definition": pin.to_data(),
                    "config": {"hostname": "box", "template": "base-image"},
                    "ports": [{"id": "eth0", "type": "data"}],
                },
                {
                    "id": "sw",
                    "type": "switch",
                    "role": "forwarding",
                    "definition": pins["switch"].to_data(),
                    "config": {"hostname": "sw"},
                    "ports": [{"id": "eth0", "type": "data"}],
                },
            ],
            "links": [{"id": "l1", "type": "l2_segment", "endpoints": ["box:eth0", "sw:eth0"]}],
        }
    )
    assert service.validate(topo).ok, service.validate(topo).render()
    draft = service.submit(topo, actor="author")
    revision = service.approve(draft.id, actor="approver")
    compiler = TopologyCompiler(
        inventory=env.inventory,
        reservations=env.reservations,
        allocations=env.allocations,
        registry=env.registry,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        definitions=registry.lookup,
    )
    result = compiler.compile(revision, window=window(), actor="alice")
    step = next(s for s in result.plan.steps if s.realisation.node == "box")
    assert step.realisation.definition == pin
    assert step.realisation.parameters["vcpu"] == 2  # starter default
    assert {e.node for e in result.plan.expected_results} == {"box", "sw"}
    assert "console_reference" in result.plan.expected_results[0].outputs
    # platform built-ins are visible to every tenant; the lookup is built per tenant
    assert service.validate(topo.evolve(tenant="tenant-b")).ok
