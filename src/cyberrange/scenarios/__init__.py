"""Scenario service (task T47; plan §4.1).

A scenario is a named, versioned canvas design that wraps T04 revision history. Public
surface (import from ``cyberrange.scenarios``):

* :class:`ScenarioService` with :class:`Caller` (who acts), :class:`ScenarioEntry` and
  :class:`ScenarioDetail` results;
* the record - :class:`Scenario`, :class:`ScenarioStatus`, :class:`Sharing`,
  :class:`Audience`, :class:`Right`, :class:`Origin`;
* stores - :class:`ScenarioStore` (:class:`InMemoryScenarioStore`, :class:`SqliteScenarioStore`);
* seams - :class:`InstanceLookup` (stubbed by :class:`NoInstances` until T53),
  :class:`TemplateSource`, :class:`LibraryLookup`, :class:`MemberDirectory`;
* the package format - :func:`build_package`, :func:`read_package`;
* the validation budget - :func:`check_validation_budget`, :data:`VALIDATION_BUDGET`;
* stable errors in :mod:`cyberrange.scenarios.errors`.
"""

from cyberrange.scenarios.budget import (
    VALIDATION_BUDGET,
    check_validation_budget,
    count_quantifiers,
    match_work,
    node_work,
)
from cyberrange.scenarios.errors import (
    ScenarioInUseError,
    ScenarioInvalidError,
    ScenarioNotFoundError,
    ScenarioStateError,
    ScenarioTooLargeError,
    ScenarioVersionConflictError,
    ValidationBudgetError,
)
from cyberrange.scenarios.lookups import (
    InstanceLookup,
    InstanceRef,
    LibraryLookup,
    LibrarySnapshot,
    MemberDirectory,
    NoInstances,
    TemplateSource,
)
from cyberrange.scenarios.models import (
    Audience,
    Origin,
    Right,
    Scenario,
    ScenarioStatus,
    Sharing,
)
from cyberrange.scenarios.package import (
    MAX_PACKAGE_BYTES,
    PACKAGE_KIND,
    build_package,
    read_package,
)
from cyberrange.scenarios.service import (
    Caller,
    ScenarioDetail,
    ScenarioEntry,
    ScenarioService,
)
from cyberrange.scenarios.store import (
    InMemoryScenarioStore,
    ScenarioStore,
    SqliteScenarioStore,
)

__all__ = [
    "MAX_PACKAGE_BYTES",
    "PACKAGE_KIND",
    "VALIDATION_BUDGET",
    "Audience",
    "Caller",
    "InMemoryScenarioStore",
    "InstanceLookup",
    "InstanceRef",
    "LibraryLookup",
    "LibrarySnapshot",
    "MemberDirectory",
    "NoInstances",
    "Origin",
    "Right",
    "Scenario",
    "ScenarioDetail",
    "ScenarioEntry",
    "ScenarioInUseError",
    "ScenarioInvalidError",
    "ScenarioNotFoundError",
    "ScenarioService",
    "ScenarioStateError",
    "ScenarioStatus",
    "ScenarioStore",
    "ScenarioTooLargeError",
    "ScenarioVersionConflictError",
    "Sharing",
    "SqliteScenarioStore",
    "TemplateSource",
    "ValidationBudgetError",
    "build_package",
    "check_validation_budget",
    "count_quantifiers",
    "match_work",
    "node_work",
    "read_package",
]
