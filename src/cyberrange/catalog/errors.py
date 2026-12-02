"""Catalog and template errors (all carry a stable machine-readable ``code``)."""

from __future__ import annotations

from cyberrange.domain import CyberRangeError, DomainValidationError, NotFoundError


class CatalogLoadError(DomainValidationError):
    """A catalog or template file failed schema validation at load.

    ``details`` carries ``file`` and ``errors`` (a list of ``{loc, type, msg}``), so the
    message names the file and the precise location of each problem.
    """

    default_code = "catalog_file_invalid"


class ComponentNotFoundError(NotFoundError):
    default_code = "component_not_found"


class TemplateNotFoundError(NotFoundError):
    default_code = "template_not_found"


class TemplateError(CyberRangeError):
    """A template cannot be instantiated (bad variable, broken body)."""

    default_code = "template_error"


class VariableError(TemplateError):
    """A variable value is unknown, wrongly typed, out of range or not allowed."""

    default_code = "variable_invalid"
