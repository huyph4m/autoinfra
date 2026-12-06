"""Topology templates: a parameterised topology with a declared, bounded variable schema.

A template file is data: metadata for the designer's gallery, the variables it exposes
(the *only* approved change points: cohort size, duration, DUT mode, port speed, traffic
scale, ...), derived values chosen by an enum variable, and a topology body. The body is
expanded with a deliberately tiny language:

* ``"{{ name }}"`` - a variable, derived value or loop variable. A string that is exactly
  one placeholder keeps the value's type; embedded placeholders are formatted as text.
  An integer may be offset by a literal, ``"{{ i + 1 }}"`` or ``"{{ i - 1 }}"`` (nothing else:
  chains and address plans need "the next one" and "ten above").
* a list item ``{repeat: {var: i, count: cohort_size, start: 2}, when: {...}, item: {...}}``
  expands ``item`` once per ``i`` in ``start..count`` (``start`` defaults to 1; ``count``
  names an integer variable) and only when the ``when`` condition holds
  (``{var: x, equals: v}`` or ``{var: x, in: [...]}``).

A node names either a catalog ``component`` or, for the starter scenarios, a starter node
``definition`` (T43) by ID: the definition's current pin (ID, version, digest) is written
into the node, its kind becomes the node type, its health checks are copied and its ports
and parameters are checked against it; the template supplies the role, the ports used and
the parameter values and nothing else, so IaC never enters a template (invariant 10).

There is no other arithmetic, no code and no file access. Every node names a catalog component;
its type, role, plane, control class, image, placement, config schema and health checks
come from the catalog and cannot be overridden, so a template cannot smuggle in an
unapproved image or change what a component is. Instantiation yields a
:class:`~cyberrange.domain.Topology` that T04 then validates.
"""

from __future__ import annotations

import functools
import importlib.resources as resources
import re
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any, Self

from pydantic import Field, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.catalog.components import (
    DATA_PACKAGE,
    ComponentCatalog,
    DisplayName,
    IconKey,
    parse_catalog_file,
)
from cyberrange.catalog.errors import (
    CatalogLoadError,
    TemplateDeprecatedError,
    TemplateError,
    TemplateNotFoundError,
    VariableError,
)
from cyberrange.catalog.params import ParamSpec, ParamValue
from cyberrange.catalog.starters import STARTER_IDS, starter_packages
from cyberrange.domain import (
    ControlClass,
    CyberRangeError,
    DomainModel,
    DomainValidationError,
    FrozenMap,
    JsonData,
    Name,
    NodeDefinition,
    SafetyClass,
    Text,
    Topology,
    looks_like_secret_value,
)
from cyberrange.topology import DefinitionSource, ValidationReport, validate_topology
from cyberrange.topology.definitions import lookup_for

TEMPLATE_SCHEMA_VERSION = 1
TEMPLATES_DIR = "templates"
STARTERS_DIR = "starters"
"""Sub-folder of the templates folder holding the starter scenarios (built on definitions)."""
MAX_REPEAT = 250
"""Upper bound on any variable used as a repeat count (keeps instantiation bounded)."""

_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_][a-z0-9_]*)\s*(?:([+-])\s*([0-9]{1,4})\s*)?\}\}")
_WHOLE = re.compile(r"^\{\{\s*([a-z_][a-z0-9_]*)\s*(?:([+-])\s*([0-9]{1,4})\s*)?\}\}$")
_BODY_KEYS = frozenset({"name", "description", "nodes", "links", "expected_flows", "egress"})
_NODE_KEYS = frozenset({"id", "component", "label", "ports", "config", "range_owned", "tags"})
_DEFINITION_NODE_KEYS = (_NODE_KEYS - {"component"}) | {"definition", "role"}
_WRAPPER_KEYS = frozenset({"repeat", "when", "item"})


class TemplateCategory(StrEnum):
    TRAINEE_SANDBOX = "trainee_sandbox"
    INLINE_CONTROL = "inline_control"
    PASSIVE_IDS = "passive_ids"
    EDR = "edr"
    DATABASE_FIREWALL = "database_firewall"
    LIVE_FIRE_POC = "live_fire_poc"
    STARTER = "starter"
    """Demo starter scenarios built only from the starter node definitions (T51)."""


class DerivedSpec(DomainModel):
    """A value chosen by an enum variable: ``map`` has exactly one entry per allowed value."""

    source: Name
    map: FrozenMap[str, JsonData]


# ----------------------------------------------------------------- body walking


def _is_wrapper(item: Any) -> bool:
    return isinstance(item, Mapping) and "item" in item


def _scan(
    value: Any, names: frozenset[str], where: str, problems: list[str], counts: set[str]
) -> None:
    """Static check of placeholders, loop wrappers and conditions against declared names."""
    if isinstance(value, str):
        for name, _sign, _amount in _PLACEHOLDER.findall(value):
            if name not in names:
                problems.append(f"{where}: unknown placeholder {name!r}")
        if "{{" in _PLACEHOLDER.sub("", value) or "}}" in _PLACEHOLDER.sub("", value):
            problems.append(f"{where}: malformed placeholder")
    elif isinstance(value, Mapping):
        for key, inner in value.items():
            _scan(inner, names, f"{where}.{key}", problems, counts)
    elif isinstance(value, Sequence):
        for index, item in enumerate(value):
            here = f"{where}[{index}]"
            if not _is_wrapper(item):
                _scan(item, names, here, problems, counts)
                continue
            extra = sorted(set(item) - _WRAPPER_KEYS)
            if extra:
                problems.append(f"{here}: wrapper has unknown key(s) {extra}")
            inner_names = names
            repeat = item.get("repeat")
            if repeat is not None:
                if not isinstance(repeat, Mapping) or not {"var", "count"} <= set(repeat) <= {
                    "var",
                    "count",
                    "start",
                }:
                    problems.append(f"{here}.repeat: needs var and count, and may add start")
                else:
                    var, count = repeat["var"], repeat["count"]
                    start = repeat.get("start", 1)
                    if (
                        isinstance(start, bool)
                        or not isinstance(start, int)
                        or not 1 <= start <= MAX_REPEAT
                    ):
                        problems.append(f"{here}.repeat.start: must be an integer 1..{MAX_REPEAT}")
                    if not isinstance(var, str) or not re.fullmatch(r"[a-z_][a-z0-9_]*", var):
                        problems.append(f"{here}.repeat.var: invalid loop variable name")
                    elif var in names:
                        problems.append(f"{here}.repeat.var: {var!r} shadows an existing name")
                    else:
                        inner_names = names | {var}
                    if not isinstance(count, str) or count not in names:
                        problems.append(
                            f"{here}.repeat.count: must name a declared integer variable"
                        )
                    else:
                        counts.add(count)
            when = item.get("when")
            if when is not None:
                keys = set(when) if isinstance(when, Mapping) else set()
                if "var" not in keys or keys - {"var", "equals", "in"} or len(keys) != 2:
                    problems.append(f"{here}.when: needs var and exactly one of equals / in")
                elif when["var"] not in names:
                    problems.append(f"{here}.when.var: unknown name {when['var']!r}")
                elif "in" in when and not isinstance(when["in"], Sequence | tuple):
                    problems.append(f"{here}.when.in: must be a list")
            _scan(item["item"], inner_names, f"{here}.item", problems, counts)


def _node_entries(items: Any) -> Iterator[Any]:
    """The node mappings of a ``nodes`` list, looking through loop wrappers."""
    if isinstance(items, Sequence) and not isinstance(items, str):
        for item in items:
            yield item["item"] if _is_wrapper(item) else item


def _check_definition_nodes(items: Any, problems: list[str]) -> None:
    """Static rules for nodes that name a starter definition: the ID is a literal that is
    one of the starter definitions, ``component`` is absent and ``role`` is present."""
    for index, node in enumerate(_node_entries(items)):
        if not isinstance(node, Mapping):
            continue
        where = f"topology.nodes[{index}]"
        if "definition" not in node:
            if "role" in node:
                problems.append(f"{where}: role is only set on a node that names a definition")
            continue
        if "component" in node:
            problems.append(f"{where}: names both a component and a definition")
        ident = node["definition"]
        if not isinstance(ident, str) or ident not in STARTER_IDS:
            problems.append(f"{where}.definition: must be one of the starter definitions")
        if "role" not in node:
            problems.append(f"{where}: a node that names a definition must set its role")


class Template(DomainModel):
    schema_version: int
    id: Name
    version: int = 1
    display_name: DisplayName
    category: TemplateCategory
    icon: IconKey
    description: Text
    control_class: ControlClass | None = None
    safety_class: SafetyClass
    variables: FrozenMap[Name, ParamSpec]
    derived: FrozenMap[Name, DerivedSpec] = Field(default_factory=dict)
    topology: FrozenMap[str, JsonData]

    @field_validator("schema_version")
    @classmethod
    def _schema(cls, v: int) -> int:
        if v != TEMPLATE_SCHEMA_VERSION:
            raise PydanticCustomError("unsupported_schema_version", "schema_version must be 1")
        return v

    @field_validator("version")
    @classmethod
    def _version(cls, v: int) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise PydanticCustomError("invalid_version", "version must be a positive integer")
        return v

    @field_validator("safety_class")
    @classmethod
    def _safety(cls, v: SafetyClass) -> SafetyClass:
        if v is SafetyClass.PROHIBITED:
            raise PydanticCustomError(
                "prohibited_safety_class", "a template cannot be prohibited content"
            )
        return v

    @model_validator(mode="after")
    def _static(self) -> Template:
        problems: list[str] = []
        clash = sorted(set(self.variables) & set(self.derived))
        if clash:
            problems.append(f"names both variable and derived: {clash}")
        for name, spec in self.derived.items():
            source = self.variables.get(spec.source)
            if source is None or source.type != "enum":
                problems.append(f"derived.{name}: source {spec.source!r} must be an enum variable")
            elif set(spec.map) != set(source.allowed or ()):
                problems.append(
                    f"derived.{name}: map keys must be exactly {list(source.allowed or ())}"
                )
        unknown = sorted(set(self.topology) - _BODY_KEYS)
        if unknown:
            problems.append(f"topology: unknown section(s) {unknown}")
        if "name" not in self.topology or "nodes" not in self.topology:
            problems.append("topology: name and nodes are required")
        counts: set[str] = set()
        names = frozenset(self.variables) | frozenset(self.derived)
        _scan(self.topology, names, "topology", problems, counts)
        _check_definition_nodes(self.topology.get("nodes"), problems)
        for count in sorted(counts):
            spec = self.variables.get(count)
            if spec is None or spec.type != "integer" or (spec.max or 0) > MAX_REPEAT:
                problems.append(
                    f"repeat count {count!r} must be an integer variable with max <= {MAX_REPEAT}"
                )
        if problems:
            raise PydanticCustomError(
                "invalid_template",
                "invalid template: {problems}",
                {"problems": "; ".join(problems)},
            )
        return self

    # ------------------------------------------------------------- variables

    def resolve_variables(self, given: Mapping[str, Any] | None) -> dict[str, ParamValue]:
        """Defaults overlaid with ``given``; unknown names and bad values are rejected."""
        given = dict(given or {})
        unknown = sorted(set(given) - set(self.variables))
        if unknown:
            # The names are caller input and may hold a secret: counted, never echoed.
            declared = sorted(self.variables)
            raise VariableError(
                f"template {self.id!r} does not declare {len(unknown)} of the variable(s) given; "
                f"it declares {declared}",
                code="variable_unknown",
                details={
                    "template": self.id,
                    "unknown_count": len(unknown),
                    "declared": declared,
                },
            )
        resolved: dict[str, ParamValue] = {}
        for name in sorted(self.variables):
            spec = self.variables[name]
            resolved[name] = spec.check(name, given[name]) if name in given else spec.default
        return resolved

    def definition_ids(self) -> list[str]:
        """The starter definitions this template's nodes use (empty for component templates)."""
        found = {
            n["definition"]
            for n in _node_entries(self.topology.get("nodes"))
            if isinstance(n, Mapping) and isinstance(n.get("definition"), str)
        }
        return sorted(found)

    def boundary_cases(self) -> Iterator[dict[str, ParamValue]]:
        """The defaults, then each variable at each of its boundary values (others default)."""
        yield {}
        for name in sorted(self.variables):
            for value in self.variables[name].boundary_values():
                yield {name: value}

    def gallery_entry(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "version": self.version,
            "display_name": self.display_name,
            "category": self.category.value,
            "icon": self.icon,
            "description": self.description,
            "control_class": self.control_class.value if self.control_class else None,
            "safety_class": self.safety_class.value,
            "definitions": self.definition_ids(),
            "variables": {
                k: v.to_data(exclude_defaults=True) for k, v in sorted(self.variables.items())
            },
        }


# ------------------------------------------------------------------- expansion


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _resolve(match: re.Match[str], scope: Mapping[str, Any]) -> Any:
    value = scope[match.group(1)]
    sign, amount = match.group(2), match.group(3)
    if sign is None:
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        raise TemplateError(
            f"placeholder {match.group(1)!r} is not an integer, so it cannot be offset",
            code="template_placeholder_type",
        )
    return value + int(amount) if sign == "+" else value - int(amount)


def _interpolate(text: str, scope: Mapping[str, Any]) -> Any:
    whole = _WHOLE.match(text)
    if whole:
        return _resolve(whole, scope)

    def sub(match: re.Match[str]) -> str:
        value = _resolve(match, scope)
        if value is None or isinstance(value, bool):
            raise TemplateError(
                f"placeholder {match.group(1)!r} cannot be embedded in text",
                code="template_placeholder_type",
            )
        return str(value)

    return _PLACEHOLDER.sub(sub, text)


def _holds(when: Mapping[str, Any], scope: Mapping[str, Any]) -> bool:
    value = scope[when["var"]]
    if "equals" in when:
        return bool(value == when["equals"])
    return value in list(when["in"])


def _expand(value: Any, scope: Mapping[str, Any]) -> Any:
    if isinstance(value, str):
        return _interpolate(value, scope)
    if isinstance(value, Mapping):
        return {k: _expand(v, scope) for k, v in value.items()}
    if isinstance(value, list | tuple):
        out: list[Any] = []
        for item in value:
            if not _is_wrapper(item):
                out.append(_expand(item, scope))
                continue
            when = item.get("when")
            if when is not None and not _holds(when, scope):
                continue
            repeat = item.get("repeat")
            if repeat is None:
                out.append(_expand(item["item"], scope))
                continue
            for index in range(repeat.get("start", 1), scope[repeat["count"]] + 1):
                out.append(_expand(item["item"], {**scope, repeat["var"]: index}))
        return out
    return value


@functools.cache
def _starter_definitions() -> Mapping[str, NodeDefinition]:
    """The starter definition manifests by ID: what a starter template pins. They are the
    exact manifests ``install_starters`` registers, so the pins resolve to the approved
    platform definitions (and to nothing if one was deprecated or replaced: fail closed)."""
    return {p.manifest.id: p.manifest for p in starter_packages()}


# ------------------------------------------------------------------- catalog


class TemplateCatalog:
    """Templates over a component catalog. Loading instantiates every template with its
    defaults, so a template that references a missing component, uses a bad port type or
    yields a structurally invalid topology fails at load, naming the template."""

    def __init__(
        self,
        components: ComponentCatalog,
        templates: Sequence[Template],
        *,
        definitions: DefinitionSource | None = None,
    ) -> None:
        ids = [t.id for t in templates]
        if len(set(ids)) != len(ids):
            raise CatalogLoadError("duplicate template ids", code="duplicate_template_id")
        self.components = components
        self.definitions = definitions
        """Where :meth:`instantiate_validated` resolves node definition pins (per tenant)."""
        self._templates = {t.id: t for t in sorted(templates, key=lambda t: t.id)}
        self._deprecated: dict[str, dict[str, Any]] = {}
        for template in self._templates.values():
            try:
                self.instantiate(template.id, tenant="catalog-check")
            except CyberRangeError as exc:
                raise CatalogLoadError(
                    f"template {template.id!r} does not instantiate with its defaults: {exc}",
                    details={
                        "file": template.id,
                        "errors": [{"loc": "<defaults>", "type": exc.code, "msg": str(exc)}],
                    },
                ) from exc

    # ---------------------------------------------------------------- loading

    @classmethod
    def from_yaml_texts(
        cls,
        components: ComponentCatalog,
        texts: Mapping[str, str],
        *,
        definitions: DefinitionSource | None = None,
    ) -> Self:
        return cls(
            components,
            [parse_catalog_file(f, texts[f], Template) for f in sorted(texts)],
            definitions=definitions,
        )

    @classmethod
    def load_default(
        cls,
        components: ComponentCatalog | None = None,
        *,
        starters: bool = False,
        definitions: DefinitionSource | None = None,
    ) -> Self:
        """The shipped evaluation templates; with ``starters`` also the starter scenarios
        (built on the starter node definitions). ``definitions`` is where pins are checked."""
        components = components if components is not None else ComponentCatalog.load_default()
        folder = resources.files(DATA_PACKAGE).joinpath(TEMPLATES_DIR)
        folders = [folder] + ([folder.joinpath(STARTERS_DIR)] if starters else [])
        texts = {
            entry.name: entry.read_text(encoding="utf-8")
            for one in folders
            for entry in sorted(one.iterdir(), key=lambda e: e.name)
            if entry.name.endswith(".yaml")
        }
        return cls.from_yaml_texts(components, texts, definitions=definitions)

    # ---------------------------------------------------------------- queries

    def __len__(self) -> int:
        return len(self._templates)

    def templates(self) -> tuple[Template, ...]:
        return tuple(self._templates.values())

    def template(self, template_id: str) -> Template:
        try:
            return self._templates[template_id]
        except KeyError:
            raise TemplateNotFoundError(
                f"no template {template_id!r}", details={"template": template_id}
            ) from None

    def entry(self, template_id: str) -> dict[str, Any]:
        """Gallery representation of one template, including deprecation metadata."""
        template = self.template(template_id)
        base = template.gallery_entry()
        dep = self._deprecated.get(template_id)
        if dep is not None:
            return {
                **base,
                "status": "deprecated",
                "deprecated_by": dep["deprecated_by"],
                "deprecated_at": dep["deprecated_at"],
                "deprecation_reason": dep["deprecation_reason"],
            }
        return {
            **base,
            "status": "approved",
            "deprecated_by": None,
            "deprecated_at": None,
            "deprecation_reason": "",
        }

    def is_deprecated(self, template_id: str) -> bool:
        self.template(template_id)
        return template_id in self._deprecated

    def deprecate(
        self, template_id: str, *, actor: str, at: datetime, reason: str = ""
    ) -> dict[str, Any]:
        """Retire a platform template in memory for the catalog's lifetime so no new scenario
        can be instantiated from it."""
        self.template(template_id)
        if looks_like_secret_value(reason):
            raise DomainValidationError(
                "the reason looks like a credential", code="secret_value_forbidden"
            )
        if template_id in self._deprecated:
            raise TemplateDeprecatedError(
                f"template {template_id!r} is already deprecated",
                details={"template": template_id},
            )
        self._deprecated[template_id] = {
            "deprecated_by": actor,
            "deprecated_at": at.isoformat(),
            "deprecation_reason": reason[:500],
        }
        return self.entry(template_id)

    def entries(self, *, include_deprecated: bool = False) -> tuple[dict[str, Any], ...]:
        """Template entries including deprecation status fields for ``/api/v1/templates``."""
        ordered = sorted(self._templates.values(), key=lambda t: t.id)
        return tuple(
            self.entry(t.id) for t in ordered if include_deprecated or t.id not in self._deprecated
        )

    def gallery(self) -> tuple[dict[str, Any], ...]:
        """Gallery entries for the legacy ``/catalog/templates`` contract, sorted by ID."""
        ordered = sorted(self._templates.values(), key=lambda t: t.id)
        return tuple(t.gallery_entry() for t in ordered if t.id not in self._deprecated)

    # ---------------------------------------------------------- instantiation

    def instantiate(
        self,
        template_id: str,
        variables: Mapping[str, Any] | None = None,
        *,
        tenant: str,
        name: str | None = None,
    ) -> Topology:
        """Expand a template into a :class:`Topology` (not yet validated by T04).

        Raises :class:`VariableError` for unknown, wrongly typed, out-of-range or
        disallowed variables, and :class:`TemplateError` if the expansion is not a valid
        topology.
        """
        template = self.template(template_id)
        if template_id in self._deprecated:
            raise TemplateDeprecatedError(
                f"template {template_id!r} is deprecated and cannot be instantiated",
                details={"template": template_id},
            )
        values = template.resolve_variables(variables)
        scope: dict[str, Any] = dict(values)
        for dname in sorted(template.derived):
            spec = template.derived[dname]
            scope[dname] = _plain(spec.map[str(values[spec.source])])
        body = _expand(_plain(dict(template.topology)), scope)
        nodes = [self._node(template, raw) for raw in body["nodes"]]
        data: dict[str, Any] = {
            "name": name if name is not None else body["name"],
            "tenant": tenant,
            "description": body.get("description", template.description),
            "nodes": nodes,
            "links": body.get("links", []),
            "expected_flows": body.get("expected_flows", []),
            "egress": body.get("egress", {}),
            "variables": {
                "template": template.id,
                "template_version": template.version,
                **values,
            },
        }
        try:
            return Topology.parse(data)
        except DomainValidationError as exc:
            raise TemplateError(
                f"template {template.id!r} expanded to an invalid topology: {exc.message}",
                code="template_topology_invalid",
                details={"template": template.id, "errors": exc.details.get("errors", [])},
            ) from exc

    def instantiate_validated(
        self,
        template_id: str,
        variables: Mapping[str, Any] | None = None,
        *,
        tenant: str,
        name: str | None = None,
    ) -> tuple[Topology, ValidationReport]:
        """:meth:`instantiate` then T04 validation against this catalog's approvals."""
        topology = self.instantiate(template_id, variables, tenant=tenant, name=name)
        definitions = self.definitions
        if definitions is None:
            return topology, validate_topology(topology, self.components)
        # Components answer first, the registry only for names they do not know, as seen by
        # the topology's own tenant; pins resolve through the same tenant-scoped registry.
        from cyberrange.catalog.registry import ChainedApprovalLookup

        return topology, validate_topology(
            topology,
            lambda *, tenant: ChainedApprovalLookup(
                self.components, lookup_for(definitions, tenant)
            ),
            definitions=definitions,
        )

    def _definition_node(self, template: Template, raw: Mapping[str, Any]) -> dict[str, Any]:
        node_id = raw.get("id", "?")
        stray = sorted(set(raw) - _DEFINITION_NODE_KEYS)
        if stray:
            raise TemplateError(
                f"template {template.id!r} node {node_id!r} sets {stray}; these come from the "
                f"node definition and cannot be overridden",
                code="template_component_override",
                details={"template": template.id, "node": node_id, "fields": stray},
            )
        definition = _starter_definitions().get(str(raw["definition"]))
        if definition is None:
            raise TemplateError(
                f"template {template.id!r} node {node_id!r} names no starter definition",
                code="template_definition_unknown",
                details={"template": template.id, "node": node_id},
            )
        if "role" not in raw:
            raise TemplateError(
                f"template {template.id!r} node {node_id!r} sets no role",
                code="template_role_missing",
                details={"template": template.id, "node": node_id},
            )
        declared = {p.id: p.type.value for p in definition.ports}
        for port in raw.get("ports", []):
            if declared.get(port.get("id")) != port.get("type", "data"):
                raise TemplateError(
                    f"template {template.id!r} node {node_id!r} port {port.get('id')!r} is not a "
                    f"port of definition {definition.id!r} with that type",
                    code="template_port_type",
                    details={"template": template.id, "node": node_id, "ports": sorted(declared)},
                )
        node: dict[str, Any] = {
            "id": raw["id"],
            "type": definition.kind.value,
            "role": raw["role"],
            "definition": definition.pin().to_data(),
            "label": raw.get("label", definition.display_name),
            "ports": raw.get("ports", []),
            "health_checks": [h.to_data(exclude_defaults=True) for h in definition.health_checks],
            "config": raw.get("config", {}),
        }
        for key in ("range_owned", "tags"):
            if key in raw:
                node[key] = raw[key]
        return node

    def _node(self, template: Template, raw: Mapping[str, Any]) -> dict[str, Any]:
        node_id = raw.get("id", "?")
        if "definition" in raw:
            return self._definition_node(template, raw)
        stray = sorted(set(raw) - _NODE_KEYS)
        if stray:
            raise TemplateError(
                f"template {template.id!r} node {node_id!r} sets {stray}; these come from the "
                f"catalog component and cannot be overridden",
                code="template_component_override",
                details={"template": template.id, "node": node_id, "fields": stray},
            )
        if "component" not in raw:
            raise TemplateError(
                f"template {template.id!r} node {node_id!r} names no catalog component",
                code="template_component_missing",
                details={"template": template.id, "node": node_id},
            )
        comp = self.components.component(raw["component"])
        allowed = {t.value for t in comp.port_types}
        for port in raw.get("ports", []):
            if port.get("type", "data") not in allowed:
                raise TemplateError(
                    f"template {template.id!r} node {node_id!r} port {port.get('id')!r} has a type "
                    f"component {comp.id!r} does not allow",
                    code="template_port_type",
                    details={"template": template.id, "node": node_id, "allowed": sorted(allowed)},
                )
        node: dict[str, Any] = {
            "id": raw["id"],
            "type": comp.node_type.value,
            "role": comp.role.value,
            "component": comp.id,
            "label": raw.get("label", comp.display_name),
            "ports": raw.get("ports", []),
            "placement": comp.placement.to_data(exclude_defaults=True),
            "health_checks": [h.to_data(exclude_defaults=True) for h in comp.health_checks],
            "config": self.components.config_for(comp.id, raw.get("config")),
        }
        if comp.plane is not None:
            node["plane"] = comp.plane.value
        if comp.control_class is not None:
            node["control_class"] = comp.control_class.value
        if comp.os is not None:
            node["os"] = comp.os
        if comp.config_schema:
            node["config_schema"] = comp.id
        image = comp.default_image
        if image is not None:
            node["image"] = image.ref().to_data(exclude_defaults=True)
        if "range_owned" in raw:
            node["range_owned"] = raw["range_owned"]
        if "tags" in raw:
            node["tags"] = raw["tags"]
        return node
