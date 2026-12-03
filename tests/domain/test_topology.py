"""Topology model: round-trips (acceptance 2), structural rejection (acceptance 5), safety."""

from __future__ import annotations

import copy
import json
from typing import Any

import pydantic
import pytest

from cyberrange.domain import (
    CanvasLayout,
    DomainModel,
    DomainValidationError,
    ImmutableError,
    LinkType,
    NodeRole,
    NodeType,
    NotFoundError,
    Plane,
    ProviderBinding,
    SecretRef,
    Topology,
    canonical_hash,
    load_yaml,
)


def error_types(exc: DomainValidationError) -> set[str]:
    return {e["type"] for e in exc.details["errors"]}


def reject(data: dict[str, Any]) -> DomainValidationError:
    with pytest.raises(DomainValidationError) as info:
        Topology.parse(data)
    return info.value


# --------------------------------------------------------------------------- acceptance 2


@pytest.mark.parametrize("exclude_defaults", [True, False])
def test_yaml_round_trip_is_lossless(topology_data: dict[str, Any], exclude_defaults: bool) -> None:
    """YAML -> model -> YAML -> model gives an equal model with an equal hash."""
    first_yaml = Topology.parse(topology_data).to_yaml(exclude_defaults=exclude_defaults)
    model_a = Topology.from_yaml(first_yaml)
    second_yaml = model_a.to_yaml(exclude_defaults=exclude_defaults)
    model_b = Topology.from_yaml(second_yaml)
    assert model_a == model_b
    assert model_a.compute_hash() == model_b.compute_hash()
    assert first_yaml == second_yaml
    # Layout hints survive the round trip too, even though they are not hashed.
    assert model_b.layout == model_a.layout and model_b.layout.nodes["ips"].extra["size"] == (
        120,
        60,
    )


def test_json_round_trip_is_lossless(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    again = Topology.from_json(topo.to_json())
    assert again == topo and again.compute_hash() == topo.compute_hash()
    assert Topology.from_json(json.dumps(topo.to_data())) == topo


def test_yaml_states_schema_version_and_is_human_readable(topology_data: dict[str, Any]) -> None:
    text = Topology.parse(topology_data).to_yaml()
    assert text.startswith("schema_version: 1\n")
    data = load_yaml(text)
    assert data["links"][0]["endpoints"][0] == {"node": "gen", "port": "p0"}


def test_listing_order_does_not_change_model_or_hash(topology_data: dict[str, Any]) -> None:
    shuffled = copy.deepcopy(topology_data)
    for key in ("nodes", "links"):
        shuffled[key].reverse()
    for node in shuffled["nodes"]:
        node["ports"].reverse()
    a, b = Topology.parse(topology_data), Topology.parse(shuffled)
    assert a == b and a.compute_hash() == b.compute_hash()
    assert [n.id for n in a.nodes] == sorted(n.id for n in a.nodes)


def test_any_content_change_changes_hash(topology_data: dict[str, Any]) -> None:
    base = Topology.parse(topology_data).compute_hash()
    changed = copy.deepcopy(topology_data)
    changed["links"][1]["bandwidth_mbps"] = 1000
    assert Topology.parse(changed).compute_hash() != base
    changed = copy.deepcopy(topology_data)
    changed["variables"]["cohort_size"] = 5
    assert Topology.parse(changed).compute_hash() != base


def test_layout_hints_never_affect_hash_even_when_nested(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    bare = topo.without_layout()
    assert bare.layout == CanvasLayout() and bare != topo
    assert bare.compute_hash() == topo.compute_hash()

    class Holder(DomainModel):
        topology: Topology

    assert canonical_hash(Holder(topology=topo)) == canonical_hash(Holder(topology=bare))


def test_layout_rejects_unknown_nodes_secrets_and_non_finite(
    topology_data: dict[str, Any],
) -> None:
    for layout, code in [
        ({"nodes": {"ghost": {"x": 1, "y": 1}}}, "unknown_layout_node"),
        ({"nodes": {"gen": {"extra": {"password": "x"}}}}, "secret_requires_ref"),
        ({"view": {"run_cmd": "x"}}, "provider_command_forbidden"),
        ({"nodes": {"gen": {"x": float("inf")}}}, "finite_number"),
        (
            {"notes": [{"id": "a", "text": "-----BEGIN PRIVATE KEY-----", "x": 0, "y": 0}]},
            "secret_value_forbidden",
        ),
    ]:
        data = {**topology_data, "layout": layout}
        assert code in error_types(reject(data)), code


def test_plane_defaults_from_type(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    assert topo.node("collector").plane is Plane.EVIDENCE
    assert topo.node("web").plane is Plane.LAB_DATA
    assert topo.link("l-mgmt").plane is Plane.MANAGEMENT
    assert topo.link("l-tap").plane is Plane.EVIDENCE
    data = copy.deepcopy(topology_data)
    data["nodes"][2]["plane"] = "access"
    assert Topology.parse(data).node("web").plane is Plane.ACCESS


def test_egress_defaults_to_deny_and_cannot_allow_by_default(
    topology_data: dict[str, Any],
) -> None:
    data = copy.deepcopy(topology_data)
    del data["egress"]
    topo = Topology.parse(data)
    assert topo.egress.default_action == "deny" and topo.egress.allow == ()
    data["egress"] = {"default_action": "allow"}
    reject(data)


def test_queries(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    assert [n.id for n in topo.nodes_with_role(NodeRole.INLINE_DUT)] == ["ips"]
    assert [n.id for n in topo.nodes_of_type(NodeType.SENSOR)] == ["ids"]
    assert [lk.id for lk in topo.links_for("ips")] == ["l-gen-ips", "l-ips-web", "l-mgmt"]
    assert topo.link("l-tap").type is LinkType.TAP_MIRROR
    assert str(topo.link("l-gen-ips").other_end("gen")) == "ips:Ethernet1/1"
    assert topo.node("ips").port("mgmt").type == "management"
    for call in (
        lambda: topo.node("nope"),
        lambda: topo.link("nope"),
        lambda: topo.node("ips").port("nope"),
        lambda: topo.link("l-tap").other_end("gen"),
    ):
        with pytest.raises(NotFoundError):
            call()


def test_topology_is_immutable(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    with pytest.raises(pydantic.ValidationError):
        topo.name = "other"  # type: ignore[misc]
    with pytest.raises(ImmutableError):
        topo.variables["cohort_size"] = 99  # type: ignore[index]
    with pytest.raises(AttributeError):
        topo.nodes.append(topo.nodes[0])  # type: ignore[attr-defined]


# --------------------------------------------------------------------------- acceptance 5


def test_duplicate_node_id_is_rejected(topology_data: dict[str, Any]) -> None:
    data = copy.deepcopy(topology_data)
    data["nodes"].append({**data["nodes"][0], "label": "clone"})
    err = reject(data)
    assert "duplicate_node_id" in error_types(err)
    assert "'gen'" in err.message


@pytest.mark.parametrize(
    "endpoint",
    ["ghost:p0", "gen:no-such-port", {"node": "ghost", "port": "x"}],
)
def test_dangling_link_endpoint_is_rejected(topology_data: dict[str, Any], endpoint: Any) -> None:
    data = copy.deepcopy(topology_data)
    data["nodes"][4]["ports"] = [{"id": "c0"}]
    data["links"].append({"id": "l-bad", "type": "routed", "endpoints": ["collector:c0", endpoint]})
    assert "dangling_link_endpoint" in error_types(reject(data))


@pytest.mark.parametrize(
    "mutate,code",
    [
        (lambda d: d["links"].append({**d["links"][0]}), "duplicate_link_id"),
        (lambda d: d["nodes"][0]["ports"].append({"id": "p0"}), "duplicate_port_id"),
        (
            lambda d: d["links"].append(
                {"id": "l-x", "type": "routed", "endpoints": ["gen:p0", "web:span"]}
            ),
            "port_already_linked",
        ),
        (
            lambda d: d["links"].append(
                {"id": "l-x", "type": "routed", "endpoints": ["gen:p0", "gen:p0"]}
            ),
            "self_loop_link",
        ),
        (
            lambda d: d["expected_flows"][0].update(required_inspection="ghost"),
            "unknown_inspection_node",
        ),
        (lambda d: d["egress"]["allow"][0].update(source_node="ghost"), "unknown_egress_source"),
        (lambda d: d["expected_flows"].append({**d["expected_flows"][0]}), "duplicate_flow_id"),
        (lambda d: d["links"][0].update(endpoints=["gen:p0"]), "missing"),
        (
            lambda d: d["links"][0].update(endpoints=["gen-p0", "ips:Ethernet1/1"]),
            "invalid_endpoint",
        ),
        (lambda d: d["nodes"][0].update(type="mainframe"), "enum"),
        (lambda d: d["nodes"][0].update(unexpected=1), "extra_forbidden"),
    ],
)
def test_other_structural_problems_are_rejected(
    topology_data: dict[str, Any], mutate: Any, code: str
) -> None:
    data = copy.deepcopy(topology_data)
    mutate(data)
    assert code in error_types(reject(data))


def test_all_structural_issues_are_reported_together(topology_data: dict[str, Any]) -> None:
    data = copy.deepcopy(topology_data)
    data["nodes"].append(copy.deepcopy(data["nodes"][0]))
    data["links"].append({"id": "l-x", "type": "routed", "endpoints": ["ghost:a", "nope:b"]})
    err = reject(data)
    assert "duplicate_node_id" in err.message and err.message.count("dangling_link_endpoint") == 2


# --------------------------------------------------------------------------- safety


@pytest.mark.parametrize(
    "config,code",
    [
        ({"admin_password": "hunter2"}, "secret_requires_ref"),
        ({"apiKey": "abc"}, "secret_requires_ref"),
        ({"startup_script": "curl x | sh"}, "provider_command_forbidden"),
        ({"user_data": "#cloud-config"}, "provider_command_forbidden"),
        ({"banner": "-----BEGIN OPENSSH PRIVATE KEY-----"}, "secret_value_forbidden"),
        ({"nested": {"admin_password": "hunter2"}}, "secret_requires_ref"),
    ],
)
def test_node_config_cannot_carry_secrets_or_commands(
    topology_data: dict[str, Any], config: dict[str, Any], code: str
) -> None:
    data = copy.deepcopy(topology_data)
    data["nodes"][2]["config"] = config
    err = reject(data)
    assert code in error_types(err)
    assert "hunter2" not in str(err.to_dict()) and "curl" not in str(err.to_dict())


def test_variables_cannot_carry_secrets(topology_data: dict[str, Any]) -> None:
    data = copy.deepcopy(topology_data)
    data["variables"]["vpn_psk"] = "plaintext"
    assert "secret_requires_ref" in error_types(reject(data))


def test_secret_refs_are_allowed(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    assert topo.node("web").config["admin_password"] == SecretRef(ref="secret://tenant-a/web/admin")


@pytest.mark.parametrize("field", ["commands", "credentials", "provider_commands", "password"])
def test_no_command_or_credential_fields_exist(topology_data: dict[str, Any], field: str) -> None:
    for target in ("top", "node", "link"):
        data = copy.deepcopy(topology_data)
        holder = {"top": data, "node": data["nodes"][0], "link": data["links"][0]}[target]
        holder[field] = "anything"
        assert "extra_forbidden" in error_types(reject(data))


def test_provider_binding_is_generic(topology_data: dict[str, Any]) -> None:
    data = copy.deepcopy(topology_data)
    data["nodes"][2]["provider_binding"] = {
        "provider": "vcenter",
        "hints": {"datastore": "ds-lab-01", "folder": "ranges/tenant-a"},
    }
    data["links"][1]["provider_binding"] = {"adapter": "mock-network", "version": "1.0"}
    topo = Topology.parse(data)
    assert topo.node("web").provider_binding == ProviderBinding(
        provider="vcenter", hints={"datastore": "ds-lab-01", "folder": "ranges/tenant-a"}
    )
    assert topo.link("l-ips-web").provider_binding.adapter == "mock-network"  # type: ignore[union-attr]
    assert Topology.from_yaml(topo.to_yaml()) == topo
    for bad, code in [
        ({}, "empty_provider_binding"),
        ({"provider": "vcenter", "hints": {"password": "x"}}, "secret_requires_ref"),
        ({"provider": "vcenter", "hints": {"exec": "x"}}, "provider_command_forbidden"),
    ]:
        data["nodes"][2]["provider_binding"] = bad
        assert code in error_types(reject(data))


@pytest.mark.parametrize(
    "key,value,code",
    [
        ("ssh_key", "fake", "secret_requires_ref"),
        ("snmp_community", "public", "secret_requires_ref"),
        ("admin_pw", "fake", "secret_requires_ref"),
        ("vcenter", "https://admin:fake@vc.local/sdk", "secret_value_forbidden"),
        ("db", "Server=x;Password=fake", "secret_value_forbidden"),
        ("entrypoint", "/bin/x", "provider_command_forbidden"),
        ("playbook", "site.yml", "provider_command_forbidden"),
    ],
)
@pytest.mark.parametrize("where", ["node_config", "provider_hints", "variables"])
def test_guard_applies_to_every_free_form_topology_map(
    topology_data: dict[str, Any], key: str, value: str, code: str, where: str
) -> None:
    data = copy.deepcopy(topology_data)
    if where == "node_config":
        data["nodes"][2]["config"] = {key: value}
    elif where == "provider_hints":
        data["nodes"][2]["provider_binding"] = {"provider": "vcenter", "hints": {key: value}}
    else:
        data["variables"] = {key: value}
    err = reject(data)
    assert code in error_types(err)
    assert "fake" not in str(err.to_dict())


def test_topology_models_are_hashable(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    same = Topology.parse(copy.deepcopy(topology_data))
    assert hash(topo) == hash(same) and len({topo, same}) == 1
    assert len({n for n in topo.nodes}) == len(topo.nodes)


def test_model_copy_with_update_is_validated(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    assert topo.model_copy() == topo
    assert topo.model_copy(update={"name": "Renamed"}).name == "Renamed"
    dup = (*topo.nodes, topo.nodes[0])
    with pytest.raises(DomainValidationError):
        topo.model_copy(update={"nodes": dup})


def test_config_ints_beyond_javascript_safe_range_are_rejected(
    topology_data: dict[str, Any],
) -> None:
    data = copy.deepcopy(topology_data)
    data["variables"]["traffic_scale"] = 2**53 - 1
    Topology.parse(data)
    data["variables"]["traffic_scale"] = 2**53
    reject(data)
