"""The curated component catalog (plan §4.1, §13) and its approval lookup.

A *component* is an approved node type the designer offers in its palette: what the node
is (type, role, plane, control class), which images or firmware versions it may run and
their approval status, licence needs, allowed port types, a config schema and health
checks. Images and firmware are *references* (name, version, kind, status); the catalog
holds no credentials, provider commands or image content.

:class:`ComponentCatalog` implements the T04 :class:`~cyberrange.topology.ApprovalLookup`
protocol. Anything it does not positively approve is ``unapproved`` or ``unknown``.
"""

from __future__ import annotations

import importlib.resources as resources
from collections.abc import Mapping
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import Field, StringConstraints, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.catalog.errors import CatalogLoadError, ComponentNotFoundError
from cyberrange.catalog.params import ParamSpec
from cyberrange.domain import (
    ApprovalStatus,
    ContentHash,
    ControlClass,
    DomainModel,
    DomainValidationError,
    FrozenMap,
    HealthCheck,
    ImageRef,
    Name,
    Node,
    NodeRole,
    NodeType,
    PlacementConstraints,
    Plane,
    Port,
    PortType,
    Text,
    check_no_secrets,
)
from cyberrange.topology import ApprovalState

CATALOG_SCHEMA_VERSION = 1
DATA_PACKAGE = "cyberrange.catalog.data"
COMPONENTS_FILE = "components.yaml"

DisplayName = Annotated[str, StringConstraints(min_length=1, max_length=100)]
IconKey = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,40}$")]
Version = Annotated[str, StringConstraints(min_length=1, max_length=100)]


class ComponentCategory(StrEnum):
    """Palette groups (the designer's node-creator panel renders one section each)."""

    NETWORK = "network"
    ENDPOINTS = "endpoints"
    TARGETS = "targets"
    SECURITY_CONTROLS = "security_controls"
    TRAFFIC_EMULATION = "traffic_emulation"
    ACCESS = "access"
    EVIDENCE = "evidence"
    EXTERNAL = "external"


class CatalogImage(DomainModel):
    """An image or firmware version a component may run, and whether it is approved."""

    name: Name
    version: Version
    kind: str = "image"
    status: ApprovalStatus
    checksum: ContentHash | None = None
    default: bool = False
    """The image a template puts on a node of this component (at most one)."""

    @field_validator("kind")
    @classmethod
    def _kind(cls, kind: str) -> str:
        if kind not in ("image", "container_image", "firmware"):
            raise PydanticCustomError(
                "invalid_image_kind", "kind must be image, container_image or firmware"
            )
        return kind

    def ref(self) -> ImageRef:
        return ImageRef(
            name=self.name,
            version=self.version,
            kind=self.kind,
            checksum=self.checksum,  # type: ignore[arg-type]
        )


class LicenceSpec(DomainModel):
    required: bool = False
    product: Name | None = None
    status: ApprovalStatus = ApprovalStatus.APPROVED

    @model_validator(mode="after")
    def _product(self) -> LicenceSpec:
        if self.required and self.product is None:
            raise PydanticCustomError(
                "licence_product_missing", "a required licence names its product"
            )
        return self


class Component(DomainModel):
    id: Name
    display_name: DisplayName
    category: ComponentCategory
    icon: IconKey
    description: Text
    node_type: NodeType
    role: NodeRole
    plane: Plane | None = None
    control_class: ControlClass | None = None
    os: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,40}$")] | None = None
    status: ApprovalStatus
    images: tuple[CatalogImage, ...] = ()
    licence: LicenceSpec = LicenceSpec()
    port_types: tuple[PortType, ...]
    default_ports: tuple[Port, ...] = ()
    config_schema: FrozenMap[Name, ParamSpec] = Field(default_factory=dict)
    health_checks: tuple[HealthCheck, ...] = ()
    placement: PlacementConstraints = PlacementConstraints()
    tags: tuple[Name, ...] = ()

    @model_validator(mode="after")
    def _consistent(self) -> Component:
        if not self.port_types:
            raise PydanticCustomError(
                "no_port_types", "a component declares its allowed port types"
            )
        stray = sorted(
            {p.type.value for p in self.default_ports} - {t.value for t in self.port_types}
        )
        if stray:
            raise PydanticCustomError(
                "default_port_type",
                "default port types {types} are not in port_types",
                {"types": stray},
            )
        seen = [(i.name, i.version, i.kind) for i in self.images]
        if len(set(seen)) != len(seen):
            raise PydanticCustomError("duplicate_image", "duplicate image (name, version, kind)")
        if sum(i.default for i in self.images) > 1:
            raise PydanticCustomError("multiple_default_images", "at most one default image")
        check_no_secrets({name: spec.default for name, spec in self.config_schema.items()})
        if self.images and not any(i.default for i in self.images):
            raise PydanticCustomError("no_default_image", "mark one image as default")
        compute = self.node_type in (NodeType.VM, NodeType.CONTAINER)
        if compute and not self.images:
            raise PydanticCustomError(
                "image_required", "a vm or container component needs an image"
            )
        return self

    @property
    def default_image(self) -> CatalogImage | None:
        return next((i for i in self.images if i.default), None)

    def palette_entry(self) -> dict[str, Any]:
        """Plain data for the designer's node palette."""
        return {
            "id": self.id,
            "display_name": self.display_name,
            "category": self.category.value,
            "icon": self.icon,
            "description": self.description,
            "node_type": self.node_type.value,
            "role": self.role.value,
            "control_class": self.control_class.value if self.control_class else None,
            "status": self.status.value,
            "selectable": self.status is ApprovalStatus.APPROVED,
            "port_types": [t.value for t in self.port_types],
            "default_ports": [p.to_data(exclude_defaults=True) for p in self.default_ports],
            "config_schema": {
                k: v.to_data(exclude_defaults=True) for k, v in self.config_schema.items()
            },
            "images": [
                {"name": i.name, "version": i.version, "kind": i.kind, "status": i.status.value}
                for i in self.images
            ],
            "licence_required": self.licence.required,
        }


class ComponentFile(DomainModel):
    schema_version: int
    components: tuple[Component, ...]

    @field_validator("schema_version")
    @classmethod
    def _version(cls, v: int) -> int:
        if v != CATALOG_SCHEMA_VERSION:
            raise PydanticCustomError("unsupported_schema_version", "schema_version must be 1")
        return v

    @field_validator("components")
    @classmethod
    def _unique(cls, items: tuple[Component, ...]) -> tuple[Component, ...]:
        ids = [c.id for c in items]
        if len(set(ids)) != len(ids):
            raise PydanticCustomError("duplicate_component_id", "component ids must be unique")
        return tuple(sorted(items, key=lambda c: c.id))


def parse_catalog_file(file: str, text: str, model: type[DomainModel]) -> Any:
    """Parse one data file, turning any failure into a :class:`CatalogLoadError` that names
    the file and each offending location."""
    try:
        return model.from_yaml(text)
    except DomainValidationError as exc:
        errors = list(
            exc.details.get("errors")
            or [{"loc": "<document>", "type": exc.code, "msg": exc.message}]
        )
        lines = "; ".join(f"{e.get('loc') or '<document>'}: {e.get('msg')}" for e in errors[:10])
        raise CatalogLoadError(
            f"{file}: {lines}", details={"file": file, "errors": errors}
        ) from exc


def _image_state(status: ApprovalStatus) -> ApprovalState:
    return ApprovalState.APPROVED if status is ApprovalStatus.APPROVED else ApprovalState.UNAPPROVED


class ComponentCatalog:
    """An immutable set of components; also the :class:`ApprovalLookup` for T04."""

    def __init__(self, components: tuple[Component, ...]) -> None:
        ids = [c.id for c in components]
        if len(set(ids)) != len(ids):
            raise CatalogLoadError("duplicate component ids", code="duplicate_component_id")
        self._components = {c.id: c for c in sorted(components, key=lambda c: c.id)}
        owners: dict[tuple[str, str], list[tuple[Component, CatalogImage]]] = {}
        for comp in self._components.values():
            for image in comp.images:
                owners.setdefault((image.name, image.version), []).append((comp, image))
        self._images = owners

    # ------------------------------------------------------------------ loading

    @classmethod
    def from_yaml(cls, text: str, *, file: str = COMPONENTS_FILE) -> Self:
        return cls(parse_catalog_file(file, text, ComponentFile).components)

    @classmethod
    def load_default(cls) -> Self:
        text = resources.files(DATA_PACKAGE).joinpath(COMPONENTS_FILE).read_text(encoding="utf-8")
        return cls.from_yaml(text)

    # ------------------------------------------------------------------ queries

    def __len__(self) -> int:
        return len(self._components)

    def __contains__(self, component_id: object) -> bool:
        return component_id in self._components

    def components(self) -> tuple[Component, ...]:
        return tuple(self._components.values())

    def component(self, component_id: str) -> Component:
        try:
            return self._components[component_id]
        except KeyError:
            raise ComponentNotFoundError(
                f"no catalog component {component_id!r}", details={"component": component_id}
            ) from None

    def by_category(self) -> dict[str, tuple[Component, ...]]:
        groups: dict[str, list[Component]] = {}
        for comp in self._components.values():
            groups.setdefault(comp.category.value, []).append(comp)
        return {k: tuple(v) for k, v in sorted(groups.items())}

    def palette(self) -> tuple[dict[str, Any], ...]:
        """Palette entries for the designer, sorted by category then display name."""
        ordered = sorted(
            self._components.values(), key=lambda c: (c.category.value, c.display_name, c.id)
        )
        return tuple(c.palette_entry() for c in ordered)

    # ----------------------------------------------------------- ApprovalLookup

    def component_state(self, component: str) -> ApprovalState:
        comp = self._components.get(component)
        if comp is None:
            return ApprovalState.UNKNOWN
        return _image_state(comp.status)

    def image_state(self, image: ImageRef) -> ApprovalState:
        """Approved only if a catalog image of this name, version and kind is approved and
        its checksum agrees (a node checksum the catalog cannot verify is not approved)."""
        entries = self._images.get((image.name, image.version))
        if not entries:
            return ApprovalState.UNKNOWN
        matching = [img for _, img in entries if img.kind == image.kind]
        if not matching:
            return ApprovalState.UNAPPROVED
        states = []
        for img in matching:
            if img.checksum != image.checksum:
                states.append(ApprovalState.UNAPPROVED)
            else:
                states.append(_image_state(img.status))
        return (
            ApprovalState.APPROVED if ApprovalState.APPROVED in states else ApprovalState.UNAPPROVED
        )

    def licence_state(self, node: Node) -> ApprovalState:
        owners: set[str] = set()
        if node.component is not None:
            if node.component not in self._components:
                return ApprovalState.UNKNOWN
            owners.add(node.component)
        if node.image is not None:
            owners |= {c.id for c, _ in self._images.get((node.image.name, node.image.version), [])}
        if not owners:
            return ApprovalState.UNKNOWN
        for comp_id in sorted(owners):
            spec = self._components[comp_id].licence
            if spec.required and spec.status is not ApprovalStatus.APPROVED:
                return ApprovalState.UNAPPROVED
        return ApprovalState.APPROVED

    # ---------------------------------------------------------------- nodes

    def config_for(self, component_id: str, given: Mapping[str, Any] | None) -> dict[str, Any]:
        """Defaults plus ``given``, every value checked against the component's schema."""
        comp = self.component(component_id)
        given = dict(given or {})
        unknown = sorted(set(given) - set(comp.config_schema))
        if unknown:
            from cyberrange.catalog.errors import VariableError

            raise VariableError(
                f"component {comp.id!r} has no config field(s) {unknown}",
                code="config_field_unknown",
                details={"component": comp.id, "fields": unknown},
            )
        merged = {name: spec.default for name, spec in comp.config_schema.items()}
        for name, value in given.items():
            merged[name] = comp.config_schema[name].check(name, value)
        return merged
