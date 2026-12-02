"""Component catalog: palette metadata, ApprovalLookup (AC5) and load-time schema (AC6)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from cyberrange.catalog import (
    CatalogLoadError,
    ComponentCatalog,
    ComponentCategory,
    ComponentNotFoundError,
    VariableError,
)
from cyberrange.domain import ImageRef, Node, NodeRole, NodeType, Topology
from cyberrange.topology import ApprovalLookup, ApprovalState, validate_topology

from .conftest import component_data, components_yaml


def test_default_catalog_is_curated_and_loads(components: ComponentCatalog) -> None:
    assert len(components) >= 20
    assert isinstance(components, ApprovalLookup)
    cats = {c.category for c in components.components()}
    assert cats == set(ComponentCategory)


def test_every_component_has_palette_metadata(components: ComponentCatalog) -> None:
    palette = components.palette()
    assert len(palette) == len(components)
    for entry in palette:
        for key in ("display_name", "category", "icon", "description"):
            assert entry[key], (entry["id"], key)
        assert entry["port_types"]
    json.dumps(palette)  # plain data for the designer
    order = [(e["category"], e["display_name"], e["id"]) for e in palette]
    assert order == sorted(order)


def test_shipped_images_are_references_with_status_only(components: ComponentCatalog) -> None:
    for comp in components.components():
        for image in comp.images:
            assert image.status.value in {"approved", "pending"}
        if comp.node_type in (NodeType.VM, NodeType.CONTAINER):
            assert comp.default_image is not None


def test_pending_component_is_listed_but_not_selectable(components: ComponentCatalog) -> None:
    entry = next(e for e in components.palette() if e["id"] == "vendor-ips-appliance-pending")
    assert entry["status"] == "pending" and entry["selectable"] is False


def test_unknown_component_lookup_raises_stable_code(components: ComponentCatalog) -> None:
    with pytest.raises(ComponentNotFoundError) as err:
        components.component("nope")
    assert err.value.code == "component_not_found"


def test_config_for_applies_defaults_and_rejects_bad_values(components: ComponentCatalog) -> None:
    assert components.config_for("ips-appliance-virtual", {}) == {
        "mode": "routed",
        "fail_mode": "closed",
    }
    assert components.config_for("ips-appliance-virtual", {"mode": "transparent"})["mode"] == (
        "transparent"
    )
    with pytest.raises(VariableError) as err:
        components.config_for("ips-appliance-virtual", {"mode": "bridge"})
    assert err.value.code == "variable_not_allowed"
    with pytest.raises(VariableError) as err:
        components.config_for("ips-appliance-virtual", {"colour": "red"})
    assert err.value.code == "config_field_unknown"


# ------------------------------------------------------------- AC5: approvals


def test_component_states(components: ComponentCatalog) -> None:
    assert components.component_state("web-target") is ApprovalState.APPROVED
    assert components.component_state("vendor-ips-appliance-pending") is ApprovalState.UNAPPROVED
    assert components.component_state("not-in-catalog") is ApprovalState.UNKNOWN


def test_image_states(components: ComponentCatalog) -> None:
    approved = ImageRef(name="vendor-ips-vm", version="9.1")
    assert components.image_state(approved) is ApprovalState.APPROVED
    pending = ImageRef(name="candidate-ips-vm", version="2.0")
    assert components.image_state(pending) is ApprovalState.UNAPPROVED
    assert components.image_state(ImageRef(name="vendor-ips-vm", version="9.2")) is (
        ApprovalState.UNKNOWN
    )
    assert components.image_state(ImageRef(name="mystery", version="1")) is ApprovalState.UNKNOWN
    # Right name and version but the wrong kind is not the approved artifact.
    assert components.image_state(
        ImageRef(name="vendor-ips-vm", version="9.1", kind="firmware")
    ) is (ApprovalState.UNAPPROVED)


def test_checksum_must_match_when_catalog_pins_one_and_unverifiable_otherwise() -> None:
    digest = "sha256:" + "a" * 64
    other = "sha256:" + "b" * 64
    image = {
        "name": "img",
        "version": "1",
        "status": "approved",
        "default": True,
        "checksum": digest,
    }
    catalog = ComponentCatalog.from_yaml(components_yaml(component_data(images=[image])))
    assert catalog.image_state(ImageRef(name="img", version="1", checksum=digest)) is (
        ApprovalState.APPROVED
    )
    assert catalog.image_state(ImageRef(name="img", version="1", checksum=other)) is (
        ApprovalState.UNAPPROVED
    )
    assert catalog.image_state(ImageRef(name="img", version="1")) is ApprovalState.UNAPPROVED
    plain = ComponentCatalog.from_yaml(components_yaml(component_data()))
    assert plain.image_state(ImageRef(name="img", version="1", checksum=digest)) is (
        ApprovalState.UNAPPROVED
    )


def test_licence_states() -> None:
    catalog = ComponentCatalog.from_yaml(
        components_yaml(
            component_data(id="free"),
            component_data(
                id="licensed",
                images=[{"name": "lic", "version": "1", "status": "approved", "default": True}],
                licence={"required": True, "product": "prod", "status": "approved"},
            ),
            component_data(
                id="expired",
                images=[{"name": "exp", "version": "1", "status": "approved", "default": True}],
                licence={"required": True, "product": "prod2", "status": "expired"},
            ),
        )
    )

    def node(component: str | None, image: str | None = None) -> Node:
        return Node(
            id="n",
            type=NodeType.VM,
            role=NodeRole.ENDPOINT,
            component=component,
            image=ImageRef(name=image, version="1") if image else None,
        )

    assert catalog.licence_state(node("free")) is ApprovalState.APPROVED
    assert catalog.licence_state(node("licensed")) is ApprovalState.APPROVED
    assert catalog.licence_state(node("expired")) is ApprovalState.UNAPPROVED
    assert catalog.licence_state(node(None, "exp")) is ApprovalState.UNAPPROVED
    assert catalog.licence_state(node("missing")) is ApprovalState.UNKNOWN
    assert catalog.licence_state(node(None, "ghost")) is ApprovalState.UNKNOWN


def _topology_with(component: str | None, image: ImageRef | None) -> Topology:
    return Topology(
        name="t",
        tenant="tenant-a",
        nodes=(
            Node(
                id="vm",
                type=NodeType.VM,
                role=NodeRole.ENDPOINT,
                component=component,
                image=image,
            ),
        ),
    )


@pytest.mark.parametrize(
    ("component", "image", "code"),
    [
        ("ghost", ImageRef(name="ubuntu-server", version="22.04"), "component_unknown"),
        (
            "vendor-ips-appliance-pending",
            ImageRef(name="ubuntu-server", version="22.04"),
            "component_unapproved",
        ),
        ("generic-vm", ImageRef(name="ghost-image", version="1"), "image_unknown"),
        ("generic-vm", ImageRef(name="candidate-ips-vm", version="2.0"), "image_unapproved"),
        (None, ImageRef(name="ghost-image", version="1"), "image_unknown"),
        (None, None, "image_unspecified"),
    ],
)
def test_unapproved_or_unknown_content_is_reported_through_the_lookup(
    components: ComponentCatalog, component: str | None, image: ImageRef | None, code: str
) -> None:
    report = validate_topology(_topology_with(component, image), components)
    assert code in {d.code for d in report.errors}


def test_licence_unapproved_is_reported_by_validation() -> None:
    catalog = ComponentCatalog.from_yaml(
        components_yaml(
            component_data(licence={"required": True, "product": "p", "status": "pending"})
        )
    )
    topology = _topology_with("test-vm", ImageRef(name="img", version="1"))
    assert "licence_unapproved" in {d.code for d in validate_topology(topology, catalog).errors}


def test_approved_component_and_image_pass(components: ComponentCatalog) -> None:
    topology = _topology_with("generic-vm", ImageRef(name="ubuntu-server", version="22.04"))
    assert not validate_topology(topology, components).errors


# ------------------------------------------------------------ AC6: schema at load


def _mutated(**changes: Any) -> str:
    return components_yaml(component_data(**changes))


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("components: [", "components.yaml"),
        ("schema_version: 1\ncomponents: 5\n", "components"),
        (_mutated(category="plumbing"), "components.0.category"),
        (_mutated(surprise=1), "components.0.surprise"),
        (_mutated(status="maybe"), "components.0.status"),
        (_mutated(icon="Bad Icon!"), "components.0.icon"),
        (_mutated(images=[]), "image_required"),
        (
            _mutated(images=[{"name": "i", "version": "1", "status": "approved"}]),
            "no_default_image",
        ),
        (_mutated(port_types=[]), "no_port_types"),
        (
            _mutated(default_ports=[{"id": "p", "type": "mirror"}]),
            "default_port_type",
        ),
        (
            _mutated(licence={"required": True}),
            "licence_product_missing",
        ),
        (
            _mutated(config_schema={"n": {"type": "integer", "default": 1}}),
            "unbounded_integer",
        ),
        (
            _mutated(config_schema={"n": {"type": "integer", "min": 1, "max": 3, "default": 9}}),
            "default_out_of_range",
        ),
        (
            _mutated(
                images=[
                    {"name": "i", "version": "1", "status": "approved", "default": True},
                    {"name": "i", "version": "1", "status": "pending"},
                ]
            ),
            "duplicate_image",
        ),
        (
            _mutated(
                config_schema={"api_password": {"type": "enum", "allowed": ["x"], "default": "x"}}
            ),
            "api_password",
        ),
    ],
)
def test_malformed_catalog_fails_with_a_precise_error(text: str, fragment: str) -> None:
    with pytest.raises(CatalogLoadError) as err:
        ComponentCatalog.from_yaml(text)
    assert err.value.details["file"] == "components.yaml"
    assert "components.yaml" in str(err.value)
    blob = str(err.value) + json.dumps(err.value.details["errors"])
    assert fragment in blob


def test_duplicate_component_ids_are_rejected() -> None:
    with pytest.raises(CatalogLoadError) as err:
        ComponentCatalog.from_yaml(components_yaml(component_data(), component_data()))
    assert "duplicate_component_id" in json.dumps(err.value.details["errors"]) or (
        err.value.code == "duplicate_component_id"
    )
