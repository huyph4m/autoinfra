"""Component catalog and topology templates (task T09; plan §4.1, §7, §13; amendment A2).

Public surface (import from ``cyberrange.catalog``):

* :class:`ComponentCatalog` - curated approved node types (YAML in the package, schema
  validated at load). It is also the T04 ``ApprovalLookup`` (``component_state``,
  ``image_state``, ``licence_state``) and serves the designer palette (``palette()``).
* :class:`TemplateCatalog` - parameterised topologies with declared, bounded variables.
  ``instantiate(template_id, variables, tenant=...)`` returns a ``Topology``;
  ``instantiate_validated`` also runs T04 validation against the catalog's approvals;
  ``gallery()`` serves the designer's templates page.
* Errors - :class:`CatalogLoadError`, :class:`ComponentNotFoundError`,
  :class:`TemplateNotFoundError`, :class:`TemplateError`, :class:`VariableError`.
* Node definition registry (T43) - :class:`DefinitionRegistry` over a
  :class:`DefinitionStore` (in-memory or sqlite + filesystem blobs), packages
  (:class:`DefinitionPackage`, :class:`PackageRule`), the eight starter definitions
  (``install_starters``) and tenant-scoped lookups (:class:`ScopedLookup` is a
  ``DefinitionLookup`` and an ``ApprovalLookup``; :class:`ChainedApprovalLookup` combines it
  with the component catalog). Components and definitions coexist: see ``docs/domain.md``.
"""

from cyberrange.catalog.components import (
    CatalogImage,
    Component,
    ComponentCatalog,
    ComponentCategory,
    LicenceSpec,
)
from cyberrange.catalog.definition_store import (
    BlobStore,
    DefinitionRecord,
    DefinitionStore,
    FileEntry,
    FilesystemBlobStore,
    InMemoryBlobStore,
    InMemoryDefinitionStore,
    SqliteDefinitionStore,
)
from cyberrange.catalog.errors import (
    CatalogLoadError,
    ComponentNotFoundError,
    DefinitionIntegrityError,
    DefinitionNotFoundError,
    DefinitionPermissionError,
    DefinitionStateError,
    DefinitionVersionConflictError,
    PackageRejectedError,
    SelfApprovalError,
    TemplateDeprecatedError,
    TemplateError,
    TemplateNotFoundError,
    VariableError,
)
from cyberrange.catalog.package import (
    DEFAULT_LIMITS,
    DefinitionPackage,
    PackageLimits,
    PackageRule,
    RuleFinding,
)
from cyberrange.catalog.params import ParamSpec
from cyberrange.catalog.registry import (
    PERMISSION_APPROVE,
    PERMISSION_MANAGE,
    ChainedApprovalLookup,
    DefinitionPermissions,
    DefinitionRegistry,
    RolePermissions,
    ScopedLookup,
    palette_entry,
    record_view,
)
from cyberrange.catalog.starters import STARTER_IDS, install_starters, starter_packages
from cyberrange.catalog.templates import Template, TemplateCatalog, TemplateCategory

__all__ = [
    "DEFAULT_LIMITS",
    "PERMISSION_APPROVE",
    "PERMISSION_MANAGE",
    "STARTER_IDS",
    "BlobStore",
    "CatalogImage",
    "CatalogLoadError",
    "ChainedApprovalLookup",
    "Component",
    "ComponentCatalog",
    "ComponentCategory",
    "ComponentNotFoundError",
    "DefinitionIntegrityError",
    "DefinitionNotFoundError",
    "DefinitionPackage",
    "DefinitionPermissionError",
    "DefinitionPermissions",
    "DefinitionRecord",
    "DefinitionRegistry",
    "DefinitionStateError",
    "DefinitionStore",
    "DefinitionVersionConflictError",
    "FileEntry",
    "FilesystemBlobStore",
    "InMemoryBlobStore",
    "InMemoryDefinitionStore",
    "LicenceSpec",
    "PackageLimits",
    "PackageRejectedError",
    "PackageRule",
    "ParamSpec",
    "RolePermissions",
    "RuleFinding",
    "ScopedLookup",
    "SelfApprovalError",
    "SqliteDefinitionStore",
    "Template",
    "TemplateCatalog",
    "TemplateCategory",
    "TemplateDeprecatedError",
    "TemplateError",
    "TemplateNotFoundError",
    "VariableError",
    "install_starters",
    "palette_entry",
    "record_view",
    "starter_packages",
]
