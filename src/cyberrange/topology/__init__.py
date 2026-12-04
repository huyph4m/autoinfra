"""Topology validation, immutable revisions and graph diff (task T04; plan §4.1, §4.2).

Public surface (import from ``cyberrange.topology``):

* Validation - :func:`validate_topology`, :func:`validate_data`, :class:`TopologyValidator`,
  :class:`ValidationReport`, :class:`Diagnostic` (with the node ``field`` it applies to),
  :class:`Severity`, node definition pins checked through a ``DefinitionLookup`` (T44:
  :func:`check_node`, :data:`DEFINITION_CODES`),
  :data:`DIAGNOSTIC_CODES`; approvals via the :class:`ApprovalLookup` protocol
  (implemented by the catalog, T09) and :class:`StaticApprovalLookup`.
* Connection rules for drag-time checks - :func:`connection_problems`,
  :func:`is_compatible`, :func:`compatible_link_types`, :data:`LINK_PORT_TYPES`,
  :data:`PORT_PLANES`.
* Graph queries - :class:`TopologyGraph` (flow paths, coverage, broadcast domains).
* Revisions - :class:`RevisionService` over a :class:`RevisionStore`
  (:class:`InMemoryRevisionStore`, :class:`SqliteRevisionStore`);
  :class:`TopologyRevision`, :class:`RevisionStatus`, YAML export/import.
* Diff - :func:`diff_topologies`, :class:`TopologyDiff`, :class:`Change`.
"""

from cyberrange.topology.approvals import (
    ApprovalLookup,
    ApprovalSource,
    ApprovalState,
    StaticApprovalLookup,
    approvals_for,
)
from cyberrange.topology.budget import (
    VALIDATION_BUDGET,
    ValidationBudgetError,
    check_validation_budget,
)
from cyberrange.topology.compat import (
    LINK_PORT_TYPES,
    PORT_PLANES,
    compatible_link_types,
    connection_problems,
    is_compatible,
)
from cyberrange.topology.definitions import (
    DEFINITION_CODES,
    DefinitionIssue,
    DefinitionSource,
    NodeCheck,
    check_against_schema,
    check_node,
    effective_parameters,
    lookup_for,
    to_plain,
)
from cyberrange.topology.diagnostics import (
    Diagnostic,
    Severity,
    ValidationReport,
    sort_diagnostics,
)
from cyberrange.topology.diff import (
    Change,
    ChangeKind,
    EntityKind,
    TopologyDiff,
    diff_topologies,
)
from cyberrange.topology.graph import (
    TopologyGraph,
    is_bypass_link,
    is_external,
    is_flow_link,
    is_forwarding_link,
    is_mirror_source,
    is_transit,
)
from cyberrange.topology.revisions import (
    RevisionStatus,
    TopologyRevision,
    revision_from_data,
    revision_from_yaml,
    revision_to_data,
    revision_to_yaml,
)
from cyberrange.topology.service import RevisionService
from cyberrange.topology.store import InMemoryRevisionStore, RevisionStore, SqliteRevisionStore
from cyberrange.topology.validation import (
    DEFAULT_MIN_PREFIXLEN,
    DIAGNOSTIC_CODES,
    TopologyValidator,
    check_min_prefixlen,
    validate_data,
    validate_topology,
)

__all__ = [
    "DEFAULT_MIN_PREFIXLEN",
    "DEFINITION_CODES",
    "DIAGNOSTIC_CODES",
    "LINK_PORT_TYPES",
    "PORT_PLANES",
    "VALIDATION_BUDGET",
    "ApprovalLookup",
    "ApprovalSource",
    "ApprovalState",
    "Change",
    "ChangeKind",
    "DefinitionIssue",
    "DefinitionSource",
    "Diagnostic",
    "EntityKind",
    "InMemoryRevisionStore",
    "NodeCheck",
    "RevisionService",
    "RevisionStatus",
    "RevisionStore",
    "Severity",
    "SqliteRevisionStore",
    "StaticApprovalLookup",
    "TopologyDiff",
    "TopologyGraph",
    "TopologyRevision",
    "TopologyValidator",
    "ValidationBudgetError",
    "ValidationReport",
    "approvals_for",
    "check_against_schema",
    "check_min_prefixlen",
    "check_node",
    "check_validation_budget",
    "compatible_link_types",
    "connection_problems",
    "diff_topologies",
    "effective_parameters",
    "is_bypass_link",
    "is_compatible",
    "is_external",
    "is_flow_link",
    "is_forwarding_link",
    "is_mirror_source",
    "is_transit",
    "lookup_for",
    "revision_from_data",
    "revision_from_yaml",
    "revision_to_data",
    "revision_to_yaml",
    "sort_diagnostics",
    "to_plain",
    "validate_data",
    "validate_topology",
]
