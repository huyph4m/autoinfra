"""Catalog and template errors (all carry a stable machine-readable ``code``)."""

from __future__ import annotations

from cyberrange.domain import (
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    InvariantViolationError,
    NotFoundError,
    PolicyDeniedError,
)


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


class TemplateDeprecatedError(ConflictError):
    """A retired platform template cannot be instantiated or deprecated twice."""

    default_code = "template_deprecated"


class TemplateError(CyberRangeError):
    """A template cannot be instantiated (bad variable, broken body)."""

    default_code = "template_error"


class VariableError(TemplateError):
    """A variable value is unknown, wrongly typed, out of range or not allowed."""

    default_code = "variable_invalid"


# ---------------------------------------------------------------- definition registry


class DefinitionNotFoundError(NotFoundError):
    """No definition the caller may see (missing, or another tenant's - the same answer)."""

    default_code = "definition_not_found"


class PackageRejectedError(DomainValidationError):
    """A definition package failed screening. The ``code`` names the rule; ``details`` carries
    the file ``path``, a ``line`` or a ``limit`` where relevant - never a file's content."""

    default_code = "package_invalid"


class DefinitionVersionConflictError(ConflictError):
    """The ID and version exist with different content: versions are immutable."""

    default_code = "definition_version_immutable"


class DefinitionStateError(ConflictError):
    """The transition is not allowed from the version's current state."""

    default_code = "definition_state_invalid"


class DefinitionPermissionError(PolicyDeniedError):
    """The caller lacks the permission the operation needs."""

    default_code = "definition_permission_denied"


class SelfApprovalError(PolicyDeniedError):
    """The approver is the author (or the submitter) of the definition."""

    default_code = "definition_self_approval"


class DefinitionIntegrityError(InvariantViolationError):
    """Stored package content no longer matches its recorded digest (tampering or a bug)."""

    default_code = "definition_integrity_failed"
