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
"""

from cyberrange.catalog.components import (
    CatalogImage,
    Component,
    ComponentCatalog,
    ComponentCategory,
    LicenceSpec,
)
from cyberrange.catalog.errors import (
    CatalogLoadError,
    ComponentNotFoundError,
    TemplateError,
    TemplateNotFoundError,
    VariableError,
)
from cyberrange.catalog.params import ParamSpec
from cyberrange.catalog.templates import Template, TemplateCatalog, TemplateCategory

__all__ = [
    "CatalogImage",
    "CatalogLoadError",
    "Component",
    "ComponentCatalog",
    "ComponentCategory",
    "ComponentNotFoundError",
    "LicenceSpec",
    "ParamSpec",
    "Template",
    "TemplateCatalog",
    "TemplateCategory",
    "TemplateError",
    "TemplateNotFoundError",
    "VariableError",
]
