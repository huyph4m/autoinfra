"""Bounded, typed parameters: template variables and component config fields.

A parameter is an ``integer`` with mandatory inclusive bounds (optionally restricted to a
set of allowed values), an ``enum`` over strings, or a ``boolean``. Every parameter has a
default that satisfies its own constraints (checked when the file loads).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import StrictBool, StrictInt, StrictStr, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.catalog.errors import VariableError
from cyberrange.domain import DomainModel, Text

ParamValue = int | str | bool


class ParamSpec(DomainModel):
    type: Literal["integer", "enum", "boolean"]
    default: StrictBool | StrictInt | StrictStr
    description: Text = ""
    unit: str | None = None
    min: StrictInt | None = None
    max: StrictInt | None = None
    allowed: tuple[StrictInt | StrictStr, ...] | None = None

    @model_validator(mode="after")
    def _consistent(self) -> ParamSpec:
        def bad(code: str, msg: str) -> PydanticCustomError:
            return PydanticCustomError(code, msg)

        if self.type == "integer":
            if self.min is None or self.max is None:
                raise bad("unbounded_integer", "an integer parameter needs both min and max")
            if self.min > self.max:
                raise bad("invalid_bounds", "min is greater than max")
            if isinstance(self.default, bool) or not isinstance(self.default, int):
                raise bad("default_type", "default must be an integer")
            if self.allowed is not None:
                if not self.allowed or not all(
                    isinstance(a, int) and not isinstance(a, bool) for a in self.allowed
                ):
                    raise bad("invalid_allowed", "allowed must be a non-empty list of integers")
                if len(set(self.allowed)) != len(self.allowed):
                    raise bad("invalid_allowed", "allowed values must be unique")
                if any(not self.min <= a <= self.max for a in self.allowed):  # type: ignore[operator]
                    raise bad("invalid_allowed", "an allowed value lies outside min..max")
        elif self.type == "enum":
            if self.min is not None or self.max is not None:
                raise bad("invalid_bounds", "an enum parameter takes allowed, not min/max")
            if not self.allowed or not all(isinstance(a, str) for a in self.allowed):
                raise bad("invalid_allowed", "an enum needs a non-empty list of string values")
            if len(set(self.allowed)) != len(self.allowed):
                raise bad("invalid_allowed", "allowed values must be unique")
            if not isinstance(self.default, str):
                raise bad("default_type", "default must be a string")
        else:
            if self.min is not None or self.max is not None or self.allowed is not None:
                raise bad("invalid_bounds", "a boolean parameter takes no bounds or allowed list")
            if not isinstance(self.default, bool):
                raise bad("default_type", "default must be a boolean")
        try:
            self.check("default", self.default)
        except VariableError as exc:
            raise bad(
                "default_out_of_range", f"default violates its own constraints: {exc}"
            ) from exc
        return self

    def check(self, name: str, value: Any) -> ParamValue:
        """Return ``value`` if it satisfies this spec, else raise :class:`VariableError`.

        Values are not echoed back (they come from user input); the error names the
        parameter and the constraint.
        """
        details = {"name": name}
        if self.type == "boolean":
            if not isinstance(value, bool):
                raise VariableError(
                    f"variable {name!r} must be a boolean", code="variable_type", details=details
                )
            return value
        if self.type == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise VariableError(
                    f"variable {name!r} must be an integer", code="variable_type", details=details
                )
            assert self.min is not None and self.max is not None
            if not self.min <= value <= self.max:
                raise VariableError(
                    f"variable {name!r} must be between {self.min} and {self.max}",
                    code="variable_out_of_range",
                    details={**details, "min": self.min, "max": self.max},
                )
            if self.allowed is not None and value not in self.allowed:
                raise VariableError(
                    f"variable {name!r} must be one of {list(self.allowed)}",
                    code="variable_not_allowed",
                    details={**details, "allowed": list(self.allowed)},
                )
            return value
        if not isinstance(value, str):
            raise VariableError(
                f"variable {name!r} must be a string", code="variable_type", details=details
            )
        assert self.allowed is not None
        if value not in self.allowed:
            raise VariableError(
                f"variable {name!r} must be one of {list(self.allowed)}",
                code="variable_not_allowed",
                details={**details, "allowed": list(self.allowed)},
            )
        return value

    def boundary_values(self) -> tuple[ParamValue, ...]:
        """Values worth testing: both bounds (or every allowed value), enum members, booleans."""
        if self.type == "boolean":
            return (False, True)
        if self.type == "enum":
            assert self.allowed is not None
            return tuple(self.allowed)  # type: ignore[arg-type]
        if self.allowed is not None:
            return tuple(sorted(self.allowed))  # type: ignore[type-var, arg-type]
        assert self.min is not None and self.max is not None
        return (self.min,) if self.min == self.max else (self.min, self.max)
