"""Base model, immutable containers and shared field types."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, Any, ClassVar, NoReturn, Self

import pydantic
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    StringConstraints,
)

from cyberrange.domain.common.clock import ensure_utc
from cyberrange.domain.common.errors import ImmutableError
from cyberrange.domain.common.hashing import canonical_hash, canonical_json
from cyberrange.domain.common.serialization import (
    dump_yaml,
    load_json,
    load_yaml,
    validation_error_from_pydantic,
)


class FrozenDict(dict[Any, Any]):
    """A ``dict`` whose contents cannot be changed after construction.

    Used for mapping fields of frozen models so ``model.field["k"] = v`` raises too.
    It is still a ``dict`` for serialization, equality and ``isinstance`` checks.
    """

    def _immutable(self, *_: Any, **__: Any) -> NoReturn:
        raise ImmutableError("FrozenDict is immutable", code="immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    __ior__ = _immutable  # type: ignore[assignment]
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable

    def __hash__(self) -> int:  # type: ignore[override]
        return hash(frozenset(self.items()))

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (dict(self),))

    def __copy__(self) -> FrozenDict:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> FrozenDict:
        return type(self)({copy.deepcopy(k, memo): copy.deepcopy(v, memo) for k, v in self.items()})

    def __repr__(self) -> str:
        return f"FrozenDict({dict.__repr__(self)})"


def freeze(value: Any) -> Any:
    """Recursively convert dicts to :class:`FrozenDict` and lists to tuples."""
    if isinstance(value, Mapping):
        return FrozenDict({k: freeze(v) for k, v in value.items()})
    if isinstance(value, list | tuple):
        return tuple(freeze(v) for v in value)
    return value


def _freeze_mapping(value: Mapping[Any, Any]) -> FrozenDict:
    return FrozenDict({k: freeze(v) for k, v in value.items()})


type FrozenMap[K, V] = Annotated[dict[K, V], AfterValidator(_freeze_mapping)]
"""A ``dict[K, V]`` field stored as a (deeply) frozen mapping."""

MAX_SAFE_INTEGER = 2**53 - 1
"""Largest integer a JavaScript number holds exactly (``Number.MAX_SAFE_INTEGER``)."""

SafeInt = Annotated[StrictInt, Field(ge=-MAX_SAFE_INTEGER, le=MAX_SAFE_INTEGER)]
"""A strict int that survives a round-trip through the TypeScript designer unchanged."""


def _reject_int(value: Any) -> Any:
    if isinstance(value, int) and not isinstance(value, bool):
        raise ValueError(
            f"integer outside the JavaScript-safe range +/-{MAX_SAFE_INTEGER} "
            "(it would not survive the TypeScript designer unchanged)"
        )
    return value


FloatOnly = Annotated[StrictFloat, BeforeValidator(_reject_int)]
"""A float that never silently absorbs an (out-of-range) int."""

type JsonData = (
    StrictStr
    | SafeInt
    | FloatOnly
    | StrictBool
    | tuple[JsonData, ...]
    | FrozenMap[str, JsonData]
    | None
)
"""Immutable JSON-like data: scalars, tuples (from lists) and frozen string-keyed maps."""

UtcDatetime = Annotated[AwareDatetime, AfterValidator(ensure_utc)]
"""A timezone-aware datetime, normalised to UTC. Naive datetimes are rejected."""

NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$"
Name = Annotated[str, StringConstraints(pattern=NAME_PATTERN)]
"""A short identifier chosen by people: node/link IDs, tenants, sites, principals."""

PORT_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,62}$"
PortName = Annotated[str, StringConstraints(pattern=PORT_NAME_PATTERN)]
"""A port/interface identifier; may contain ``/`` (e.g. ``Ethernet1/1``)."""

Text = Annotated[str, StringConstraints(max_length=4000)]
"""Free text (descriptions, reasons)."""

IdempotencyKey = Annotated[
    str, StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")
]
"""A caller- or plan-supplied idempotency key."""


class DomainModel(BaseModel):
    """Base for every domain model: immutable, strict about unknown fields.

    * ``frozen=True`` - attribute assignment raises; mapping fields use :class:`FrozenDict`
      and sequence fields are tuples, so contents are immutable too.
    * ``extra="forbid"`` - unknown fields are rejected (fail closed).
    * :meth:`compute_hash` - canonical content hash, honouring ``hash_exclude``. (Named
      so that subclasses remain free to declare a ``content_hash`` *field*.)
    * :meth:`evolve` - a re-validated copy with some fields changed.
    * ``parse`` / ``from_json`` / ``from_yaml`` raise ``DomainValidationError``.
    * ``model_copy(update=...)`` re-validates. ``model_construct`` is pydantic's explicit
      "trusted data" escape hatch and must not be used on domain models.
    * Instances are hashable (usable in sets / as dict keys).
    """

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)

    hash_exclude: ClassVar[frozenset[str]] = frozenset()

    def compute_hash(self) -> str:
        """``sha256:<hex>`` over the canonical form of the model's content."""
        return canonical_hash(self)

    def to_canonical_json(self) -> str:
        """The canonical JSON text that :meth:`compute_hash` digests."""
        return canonical_json(self)

    def evolve(self, **changes: Any) -> Self:
        """Return a new, fully re-validated instance with ``changes`` applied."""
        data = {name: getattr(self, name) for name in type(self).model_fields}
        data.update(changes)
        return type(self).parse(data)

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        """Copy; with ``update`` the result is fully re-validated (same as :meth:`evolve`).

        Pydantic's own ``model_copy(update=...)`` skips validation, which would let a frozen
        record change without its invariants (e.g. approval-hash binding) being checked.
        """
        if update:
            return self.evolve(**dict(update))
        return super().model_copy(deep=deep)

    @classmethod
    def parse(cls, data: Any) -> Self:
        """Validate ``data``; failures raise ``DomainValidationError`` with error details."""
        try:
            return cls.model_validate(data)
        except pydantic.ValidationError as exc:
            raise validation_error_from_pydantic(exc, model=cls.__name__) from exc

    @classmethod
    def from_json(cls, text: str | bytes) -> Self:
        return cls.parse(load_json(text))

    @classmethod
    def from_yaml(cls, text: str) -> Self:
        return cls.parse(load_yaml(text))

    def to_data(self, *, exclude_defaults: bool = False) -> dict[str, Any]:
        """Plain JSON-compatible data (what ``to_json``/``to_yaml`` serialise)."""
        return self.model_dump(mode="json", exclude_defaults=exclude_defaults)

    def to_json(self, *, exclude_defaults: bool = False) -> str:
        return self.model_dump_json(indent=2, exclude_defaults=exclude_defaults)

    def to_yaml(self, *, exclude_defaults: bool = False) -> str:
        return dump_yaml(self.to_data(exclude_defaults=exclude_defaults))


def utc_iso(value: datetime) -> str:
    """ISO-8601 UTC text for a datetime, matching the canonical-JSON format."""
    return ensure_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
