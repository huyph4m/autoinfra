"""Topology validation, immutable revisions and graph diff (task T04; plan §4.1, §4.2).

Public surface (import from ``cyberrange.topology``):

* Validation - :func:`validate_topology`, :func:`validate_data`, :class:`TopologyValidator`,
  :class:`ValidationReport`, :class:`Diagnostic`, :class:`Severity`,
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

from cyberrange.topology.approvals import ApprovalLookup, ApprovalState, StaticApprovalLookup
from cyberrange.topology.compat import (
    LINK_PORT_TYPES,
    PORT_PLANES,
    compatible_link_types,
    connection_problems,
    is_compatible,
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
    "DIAGNOSTIC_CODES",
    "LINK_PORT_TYPES",
    "PORT_PLANES",
    "ApprovalLookup",
    "ApprovalState",
    "Change",
    "ChangeKind",
    "Diagnostic",
    "EntityKind",
    "InMemoryRevisionStore",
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
    "ValidationReport",
    "check_min_prefixlen",
    "compatible_link_types",
    "connection_problems",
    "diff_topologies",
    "is_bypass_link",
    "is_compatible",
    "is_external",
    "is_flow_link",
    "is_forwarding_link",
    "is_mirror_source",
    "is_transit",
    "revision_from_data",
    "revision_from_yaml",
    "revision_to_data",
    "revision_to_yaml",
    "sort_diagnostics",
    "validate_data",
    "validate_topology",
]
