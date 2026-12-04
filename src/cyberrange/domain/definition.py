"""Node definitions (decision D7(a)): versioned, approved packages that define a node kind.

A :class:`NodeDefinition` is the *manifest* of a definition package: identity, version,
display name, category, the coarse :class:`~cyberrange.domain.enums.NodeType` kind that
validation rules use, declared ports, a parameter schema in a small documented JSON Schema
subset, default resources, health checks and an engine descriptor naming the IaC engine and
its entry point. It is metadata only - it can express neither commands nor credentials.

A topology node refers to a definition by a :class:`NodeDefinitionPin` (ID, version, content
digest). Resolution is a :class:`DefinitionLookup`; the result is always an explicit
:class:`DefinitionResolution` (approved, unknown, unapproved, deprecated or digest
mismatch), never ``None`` and never a silently substituted definition.

Parameter schema subset (everything else is rejected with ``unsupported_schema_keyword``):
``type`` (``string``, ``integer``, ``number``, ``boolean``, ``array``, ``object``), ``title``,
``description``, ``default``, ``enum``, ``const``, ``minimum``, ``maximum``, ``minLength``,
``maxLength``, ``pattern``, ``format`` (``ipv4``, ``ipv6``, ``cidr``, ``hostname``, ``uri``),
``properties``, ``required``, ``additionalProperties`` (boolean only), ``items`` (one
schema), ``minItems``, ``maxItems``. Nesting is limited to ``MAX_SCHEMA_DEPTH`` levels and
string values to the free-form length limit; strings that look like key material are refused.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Protocol, runtime_checkable

from pydantic import (
    AfterValidator,
    Field,
    PositiveInt,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from cyberrange.domain.common import (
    MAX_FREEFORM_STRING_LENGTH,
    DomainModel,
    DomainValidationError,
    FrozenMap,
    JsonData,
    Name,
    PortName,
    Text,
    looks_like_secret_value,
)
from cyberrange.domain.definition_ref import DefinitionVersion, NodeDefinitionPin
from cyberrange.domain.enums import NodeType, PortType
from cyberrange.domain.topology import DisplayName, HealthCheck


def _no_dot_segments(path: str) -> str:
    if any(segment in {".", ".."} for segment in path.split("/")):
        raise ValueError("entry point must not contain '.' or '..' segments")
    return path


EntryPoint = Annotated[
    str,
    StringConstraints(pattern=r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$", max_length=200),
    AfterValidator(_no_dot_segments),
]
"""A relative path inside the definition package (no leading ``/``, no ``.``/``..``)."""

MAX_SCHEMA_DEPTH = 6
MAX_SCHEMA_PATTERN_LENGTH = 200
"""Maximum length of a schema ``pattern``. Patterns are regular expressions supplied by
authors: whoever *evaluates* a parameter schema must use a safe matcher (linear-time or
with a timeout), never a backtracking engine on untrusted input; the domain only bounds the
pattern's size and checks that it compiles."""
MAX_SCHEMA_PROPERTIES = 100

SUPPORTED_SCHEMA_KEYWORDS: frozenset[str] = frozenset(
    {
        "type",
        "title",
        "description",
        "default",
        "enum",
        "const",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "minItems",
        "maxItems",
    }
)
SUPPORTED_SCHEMA_TYPES: frozenset[str] = frozenset(
    {"string", "integer", "number", "boolean", "array", "object"}
)
SUPPORTED_SCHEMA_FORMATS: frozenset[str] = frozenset({"ipv4", "ipv6", "cidr", "hostname", "uri"})


class DefinitionStatus(StrEnum):
    """Approval lifecycle of one definition version (D7: draft, in review, approved,
    deprecated). Only ``approved`` definitions may be used by a new topology."""

    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    DEPRECATED = "deprecated"


def _schema_error(code: str, message: str, path: str) -> PydanticCustomError:
    return PydanticCustomError(code, message + " at {path}", {"path": path or "<root>"})


def check_parameter_schema(schema: Any, path: str = "", depth: int = 1) -> None:
    """Raise ``PydanticCustomError`` unless ``schema`` stays inside the documented subset.

    Codes: ``unsupported_schema_keyword``, ``unsupported_schema_type``,
    ``unsupported_schema_format``, ``invalid_schema`` (malformed keyword value),
    ``schema_too_deep``, ``schema_too_large``. Values are never echoed.
    """
    if not isinstance(schema, Mapping):
        raise _schema_error("invalid_schema", "a schema must be an object", path)
    if depth > MAX_SCHEMA_DEPTH:
        raise _schema_error("schema_too_deep", "schema nests too deeply", path)
    for key in sorted(schema, key=str):
        here = f"{path}.{key}" if path else str(key)
        value = schema[key]
        if key not in SUPPORTED_SCHEMA_KEYWORDS:
            raise _schema_error("unsupported_schema_keyword", "unsupported schema keyword", here)
        if key == "type" and value not in SUPPORTED_SCHEMA_TYPES:
            raise _schema_error("unsupported_schema_type", "unsupported schema type", here)
        if key == "format" and value not in SUPPORTED_SCHEMA_FORMATS:
            raise _schema_error("unsupported_schema_format", "unsupported schema format", here)
        if key == "pattern":
            if not isinstance(value, str):
                raise _schema_error("invalid_schema", "pattern must be a string", here)
            if len(value) > MAX_SCHEMA_PATTERN_LENGTH:
                raise _schema_error("schema_too_large", "pattern is too long", here)
            try:
                re.compile(value)
            except re.error:
                raise _schema_error(
                    "invalid_schema", "pattern is not a valid regex", here
                ) from None
        if key == "properties":
            if not isinstance(value, Mapping):
                raise _schema_error("invalid_schema", "properties must be an object", here)
            if len(value) > MAX_SCHEMA_PROPERTIES:
                raise _schema_error("schema_too_large", "too many properties", here)
            for prop in sorted(value, key=str):
                check_parameter_schema(value[prop], f"{here}.{prop}", depth + 1)
        elif key == "items":
            check_parameter_schema(value, here, depth + 1)
        elif key == "required":
            if not isinstance(value, list | tuple) or not all(isinstance(v, str) for v in value):
                raise _schema_error("invalid_schema", "required must be a list of names", here)
        elif key == "additionalProperties":
            if not isinstance(value, bool):
                raise _schema_error(
                    "invalid_schema", "additionalProperties must be a boolean", here
                )
        elif key in {"default", "enum", "const"}:
            for text in _strings(value):
                if len(text) > MAX_FREEFORM_STRING_LENGTH:
                    raise _schema_error("value_too_long", "string value too long", here)
                if looks_like_secret_value(text):
                    raise _schema_error(
                        "secret_value_forbidden", "value looks like key material", here
                    )


def _strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _strings(v)


def _check_schema(value: Any) -> Any:
    check_parameter_schema(value)
    return value


ParameterSchema = Annotated[FrozenMap[str, JsonData], AfterValidator(_check_schema)]
"""A parameter schema in the documented JSON Schema subset (see module docstring)."""


class DefinitionPort(DomainModel):
    """A port a node of this definition declares."""

    id: PortName
    type: PortType = PortType.DATA
    description: Text = ""


class DefaultResources(DomainModel):
    """Resources a node of this definition asks for unless the node overrides them."""

    vcpu: PositiveInt | None = None
    memory_mb: PositiveInt | None = None
    storage_gb: PositiveInt | None = None


class EngineDescriptor(DomainModel):
    """Which IaC engine realises the definition and what it consumes and produces.

    ``entry_point`` is a relative path inside the package; ``inputs`` and ``outputs`` are
    the names the engine declares (inputs are fed from the node's parameters). No command
    text, ever.
    """

    name: Name
    entry_point: EntryPoint
    inputs: tuple[Name, ...] = ()
    outputs: tuple[Name, ...] = ()

    @field_validator("inputs", "outputs")
    @classmethod
    def _sorted_unique(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_engine_name", "engine names must be unique")
        return tuple(sorted(names))


class NodeDefinition(DomainModel):
    """The manifest of a node definition version.

    ``id`` is a stable human-chosen slug (``switch``, ``acme-waf``); registry record IDs
    (``ndf_...``) belong to ``cyberrange.catalog``. ``kind`` is the coarse
    :class:`NodeType` that validation rules use; the label users see comes from
    ``display_name`` (and ``category``). :attr:`digest` covers everything except ``status``,
    so approving or deprecating a version never changes the digest topologies pin.
    """

    hash_exclude: ClassVar[frozenset[str]] = frozenset({"status"})

    id: Name
    version: DefinitionVersion
    display_name: DisplayName
    category: Name
    kind: NodeType
    description: Text = ""
    ports: tuple[DefinitionPort, ...] = ()
    parameter_schema: ParameterSchema = Field(default_factory=dict)
    default_resources: DefaultResources = DefaultResources()
    health_checks: tuple[HealthCheck, ...] = ()
    engine: EngineDescriptor
    status: DefinitionStatus = DefinitionStatus.DRAFT

    @field_validator("ports")
    @classmethod
    def _ports(cls, ports: tuple[DefinitionPort, ...]) -> tuple[DefinitionPort, ...]:
        ids = [p.id for p in ports]
        if len(set(ids)) != len(ids):
            raise PydanticCustomError("duplicate_port_id", "definition port ids must be unique")
        return tuple(sorted(ports, key=lambda p: p.id))

    @field_validator("health_checks")
    @classmethod
    def _health(cls, checks: tuple[HealthCheck, ...]) -> tuple[HealthCheck, ...]:
        names = [c.name for c in checks]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_health_check", "health check names must be unique")
        return tuple(sorted(checks, key=lambda c: c.name))

    @property
    def digest(self) -> str:
        return self.compute_hash()

    def pin(self) -> NodeDefinitionPin:
        """The pin that refers to exactly this definition version and content."""
        return NodeDefinitionPin(id=self.id, version=self.version, digest=self.digest)

    def has_port(self, port_id: str) -> bool:
        return any(p.id == port_id for p in self.ports)


class DefinitionResolutionStatus(StrEnum):
    APPROVED = "approved"
    UNKNOWN = "unknown"
    UNAPPROVED = "unapproved"
    """Found, but draft or in review."""
    DEPRECATED = "deprecated"
    DIGEST_MISMATCH = "digest_mismatch"
    """Found under that ID and version, but the content differs from the pinned digest."""


class DefinitionResolution(DomainModel):
    """The explicit outcome of resolving a pin. ``definition`` is present unless unknown.

    Only :attr:`usable` (status ``approved``) resolutions may drive a new topology; every
    other status is a diagnostic for the caller, and nothing is substituted.
    """

    pin: NodeDefinitionPin
    status: DefinitionResolutionStatus
    definition: NodeDefinition | None = None

    @model_validator(mode="after")
    def _consistent(self) -> DefinitionResolution:
        unknown = self.status is DefinitionResolutionStatus.UNKNOWN
        if unknown != (self.definition is None) or self.status is not resolution_status(
            self.pin, self.definition
        ):
            raise PydanticCustomError(
                "inconsistent_resolution",
                "resolution status {status} contradicts the pin and definition",
                {"status": self.status.value},
            )
        return self

    @property
    def usable(self) -> bool:
        return self.status is DefinitionResolutionStatus.APPROVED


@runtime_checkable
class DefinitionLookup(Protocol):
    """Resolves a pin to a definition. Never returns ``None`` and never substitutes."""

    def resolve(self, pin: NodeDefinitionPin) -> DefinitionResolution: ...


def resolution_status(
    pin: NodeDefinitionPin, definition: NodeDefinition | None
) -> DefinitionResolutionStatus:
    """The one status that is consistent with ``pin`` and what a store holds (or ``None``)."""
    if definition is None or (definition.id, definition.version) != (pin.id, pin.version):
        return DefinitionResolutionStatus.UNKNOWN
    if definition.digest != pin.digest:
        return DefinitionResolutionStatus.DIGEST_MISMATCH
    if definition.status is DefinitionStatus.APPROVED:
        return DefinitionResolutionStatus.APPROVED
    if definition.status is DefinitionStatus.DEPRECATED:
        return DefinitionResolutionStatus.DEPRECATED
    return DefinitionResolutionStatus.UNAPPROVED


def classify_definition(
    pin: NodeDefinitionPin, definition: NodeDefinition | None
) -> DefinitionResolution:
    """Build the :class:`DefinitionResolution` for ``pin`` given what a store holds under the
    pin's ID and version (``None`` if nothing). Shared by every ``DefinitionLookup``."""
    status = resolution_status(pin, definition)
    if status is DefinitionResolutionStatus.UNKNOWN:
        definition = None  # a definition under another ID/version is not this pin's
    return DefinitionResolution(pin=pin, status=status, definition=definition)


class StaticDefinitionLookup:
    """An in-memory :class:`DefinitionLookup` over a fixed set of definitions.

    For tests and for packages that carry built-in definitions; the registry in
    ``cyberrange.catalog`` provides the durable implementation.
    """

    def __init__(self, definitions: Iterable[NodeDefinition] = ()) -> None:
        self._by_key: dict[tuple[str, str], NodeDefinition] = {}
        for definition in definitions:
            key = (definition.id, definition.version)
            if key in self._by_key:
                raise DomainValidationError(
                    f"duplicate definition {definition.id!r} version {definition.version!r}",
                    code="duplicate_definition",
                )
            self._by_key[key] = definition

    def resolve(self, pin: NodeDefinitionPin) -> DefinitionResolution:
        return classify_definition(pin, self._by_key.get((pin.id, pin.version)))
