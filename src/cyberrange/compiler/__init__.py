"""Topology compiler: approved revision -> site placement -> allocation -> execution plan.

Task T10; plan §4.3 steps 1-4 and 6, §10.1 steps 4 and 7; amendment A1 (the compiler stays
provider-neutral and emits normalized commands; container nodes on an ESXi site compile to
a container-host VM step plus a container step).

Public surface (import from ``cyberrange.compiler``):

* Compiler - :class:`TopologyCompiler`, :class:`CompileResult`, :class:`CompilationError`.
  ``TopologyCompiler.compile(revision, window=, actor=, ...)`` returns a frozen
  :class:`ExecutionPlan` with its :class:`TeardownPlan`, :class:`ConnectivityMatrix`, the
  reservation and the allocations. The workflow engine (T13) executes ``plan.steps`` in
  DAG order with each step's idempotency key, timeout, retry budget and compensation, then
  the teardown plan on closeout; the API (T16) calls ``compile`` and serves the plan.
* Plan model - :class:`ExecutionPlan`, :class:`PlanStep`, :class:`PlanStage`;
  :class:`TeardownPlan`, :class:`TeardownStep`, :class:`TeardownStage`;
  :class:`SitePlacement`, :class:`SiteCandidate`, :class:`WorkloadPlacement`;
  :class:`ConnectivityMatrix`, :class:`AllowedPath`, :class:`ProhibitedPath`.
* Pure helpers - :func:`select_site`, :func:`required_families`, :func:`total_compute`
  (placement); :func:`build_connectivity`, :func:`segment_specs`,
  :func:`allocation_requests`, :func:`unsupported_operations` (planning).

Site-to-site (T23): ``external_enclave`` nodes and ``encrypted_site_to_site`` links compile to
access-adapter steps (:mod:`cyberrange.compiler.access_wiring`); the approved route matrix
comes from an injected :class:`RouteMatrixSource` (``TopologyCompiler(route_matrices=...)``),
and without one the compile fails closed (``route_matrix_unavailable``). The pre-existing
``unsupported_element`` rejection is gone: a site without the access adapter is rejected with
``unsupported_operation`` instead.

Node definitions (T44): ``TopologyCompiler(definitions=...)`` (a ``DefinitionLookup`` or a
per-tenant factory such as ``registry.lookup``) re-resolves every pinned node before any side
effect; each creating step carries a :class:`DefinitionBinding` (pin, engine, validated
parameters, compiler context), the teardown removal step carries the same pin and engine, and
``ExecutionPlan.expected_results`` lists the declared outputs. Compiled reservations carry an
:class:`~cyberrange.domain.ExpiryPolicy` (``DEFAULT_EXPIRY_POLICY`` unless given).

``compile`` rejects, before any reservation, a plan that would ask a bound adapter for an
operation its manifest does not declare (``unsupported_operation``, fail-closed): a
container node or routed link on an ESXi site is caught at compile time, not at execution
after side effects. :func:`unsupported_operations` is the pure check behind that.
"""

from cyberrange.compiler.access_wiring import (
    AccessAddressSpace,
    AddressSpace,
    MissingRouteMatrixSource,
    RouteMatrixRequest,
    RouteMatrixSource,
)
from cyberrange.compiler.compiler import DEFAULT_EXPIRY_POLICY, CompileResult, TopologyCompiler
from cyberrange.compiler.definitions import ResolvedDefinition, resolve_definitions
from cyberrange.compiler.errors import CompilationError
from cyberrange.compiler.model import (
    AllowedPath,
    ConnectivityMatrix,
    DefinitionBinding,
    ExecutionPlan,
    ExpectedNodeResult,
    PlanStage,
    PlanStep,
    ProhibitedPath,
    SiteCandidate,
    SitePlacement,
    TeardownPlan,
    TeardownStage,
    TeardownStep,
    WorkloadPlacement,
)
from cyberrange.compiler.placement import required_families, select_site, total_compute
from cyberrange.compiler.planner import (
    UnsupportedOperation,
    allocation_requests,
    build_connectivity,
    segment_specs,
    unsupported_operations,
)

__all__ = [
    "DEFAULT_EXPIRY_POLICY",
    "AccessAddressSpace",
    "AddressSpace",
    "AllowedPath",
    "CompilationError",
    "CompileResult",
    "ConnectivityMatrix",
    "DefinitionBinding",
    "ExecutionPlan",
    "ExpectedNodeResult",
    "MissingRouteMatrixSource",
    "PlanStage",
    "PlanStep",
    "ProhibitedPath",
    "ResolvedDefinition",
    "RouteMatrixRequest",
    "RouteMatrixSource",
    "SiteCandidate",
    "SitePlacement",
    "TeardownPlan",
    "TeardownStage",
    "TeardownStep",
    "TopologyCompiler",
    "UnsupportedOperation",
    "WorkloadPlacement",
    "allocation_requests",
    "build_connectivity",
    "required_families",
    "resolve_definitions",
    "segment_specs",
    "select_site",
    "total_compute",
    "unsupported_operations",
]
