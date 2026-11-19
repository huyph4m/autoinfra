"""The readiness gate (task T13; plan §10.1 step 6, §4.3 "run readiness checks").

After a range provisions, the readiness gate checks "service paths, collector
reachability, time synchronization, expected deny paths, and access restriction" against
provider truth before the range is marked Active. It reads the adapters' live health and
their provider inventory for the reservation (no cached receipts, so it re-runs correctly
after a reset) and the compiler's :class:`~cyberrange.compiler.ConnectivityMatrix`.

The gate is a *hard* gate (safety invariant 1, fail closed): any failed check means the
range does not become Active and stays inaccessible - the lifecycle service moves it to a
non-Active state, grants no access, and preserves evidence and audit (acceptance 7).

The mock backend cannot forward real packets, so three checks are evaluated against the
model rather than by sending traffic: ``expected_deny_paths`` is proven structurally (the
two endpoints of a prohibited path must not share a segment), and ``time_synchronization``
and ``access_restriction`` pass with a recorded note. On live infrastructure (T19) these
become real probes; the gate's shape does not change.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from cyberrange.adapters import Adapter, HealthStatus, ProviderResource
from cyberrange.compiler import ConnectivityMatrix
from cyberrange.domain import AdapterFamily, DomainModel, Name, Text

ReadinessChecker = Callable[["ReadinessContext"], "ReadinessCheck"]
"""A pluggable extra check: takes the gathered state, returns one check result."""


class ReadinessCheck(DomainModel):
    """The result of one readiness check."""

    name: Name
    passed: bool
    detail: Text = ""


class ReadinessResult(DomainModel):
    """The outcome of the readiness gate: every check and whether all passed."""

    passed: bool
    checks: tuple[ReadinessCheck, ...]

    @property
    def failures(self) -> tuple[ReadinessCheck, ...]:
        return tuple(c for c in self.checks if not c.passed)


class ReadinessContext:
    """The provider truth the checks run against (passed to pluggable checks)."""

    def __init__(
        self,
        *,
        adapters: Mapping[AdapterFamily, Adapter],
        connectivity: ConnectivityMatrix,
        reservation_id: str,
    ) -> None:
        self.adapters = dict(adapters)
        self.connectivity = connectivity
        self.reservation_id = reservation_id
        self.inventory: tuple[ProviderResource, ...] = tuple(
            r
            for family in sorted(adapters)
            for r in adapters[family].provider_inventory(reservation_id)
        )

    def by_name(self, name: str) -> ProviderResource | None:
        return next((r for r in self.inventory if r.name == name), None)

    def segment_of(self, node: str) -> set[str]:
        """The segment IDs a node's port bindings attach it to."""
        workload = self.by_name(node)
        if workload is None:
            return set()
        return {
            str(r.attributes["segment"])
            for r in self.inventory
            if r.kind == "port_binding" and r.parent_id == workload.id and "segment" in r.attributes
        }


class ReadinessGate:
    """Evaluates the readiness checks for a provisioned range."""

    def __init__(self, *, extra_checks: Sequence[ReadinessChecker] = ()) -> None:
        self._extra = tuple(extra_checks)

    def evaluate(
        self,
        *,
        adapters: Mapping[AdapterFamily, Adapter],
        connectivity: ConnectivityMatrix,
        reservation_id: str,
    ) -> ReadinessResult:
        ctx = ReadinessContext(
            adapters=adapters, connectivity=connectivity, reservation_id=reservation_id
        )
        checks = [
            self._adapter_health(ctx),
            self._collector_reachability(ctx),
            self._service_paths(ctx),
            self._expected_deny_paths(ctx),
            _passing("time_synchronization", "assumed in sync (mock backend reports no skew)"),
            _passing(
                "access_restriction",
                "no access grants exist beyond the reservation (MVP has no access adapter)",
            ),
        ]
        checks.extend(check(ctx) for check in self._extra)
        return ReadinessResult(passed=all(c.passed for c in checks), checks=tuple(checks))

    # -- the built-in checks --------------------------------------------------------

    @staticmethod
    def _adapter_health(ctx: ReadinessContext) -> ReadinessCheck:
        if not ctx.adapters:
            # A range with no bound adapters is not something to call ready (fail closed).
            return ReadinessCheck(
                name="adapter_health", passed=False, detail="no adapters bound to this range"
            )
        unhealthy = sorted(
            family.value
            for family in sorted(ctx.adapters)
            if ctx.adapters[family].health().status is not HealthStatus.HEALTHY
        )
        if unhealthy:
            return ReadinessCheck(
                name="adapter_health",
                passed=False,
                detail=f"adapters not healthy: {', '.join(unhealthy)}",
            )
        return _passing("adapter_health", "every bound adapter reports healthy")

    @staticmethod
    def _collector_reachability(ctx: ReadinessContext) -> ReadinessCheck:
        collectors = [r for r in ctx.inventory if r.kind == "collector"]
        down = sorted(r.name for r in collectors if r.state != "present" or not r.running)
        if down:
            return ReadinessCheck(
                name="collector_reachability",
                passed=False,
                detail=f"collectors not reachable: {', '.join(down)}",
            )
        return _passing(
            "collector_reachability",
            f"{len(collectors)} collector(s) reachable"
            if collectors
            else "no collectors in this topology",
        )

    @staticmethod
    def _service_paths(ctx: ReadinessContext) -> ReadinessCheck:
        has_inspection = any(r.kind in {"device_lease", "interface_map"} for r in ctx.inventory)
        missing: set[str] = set()
        for path in ctx.connectivity.allowed:
            for endpoint in (path.source, path.target):
                resource = ctx.by_name(endpoint)
                if resource is None or resource.state != "present":
                    missing.add(endpoint)
                elif resource.kind in {"vm", "container"} and not resource.running:
                    missing.add(f"{endpoint} (not running)")
            # The inspection point may be a compute node (named) or a physical DUT (a
            # device lease, not named after the node); accept either realisation.
            insp = path.inspection
            if insp is not None and ctx.by_name(insp) is None and not has_inspection:
                missing.add(insp)
        if missing:
            return ReadinessCheck(
                name="service_paths",
                passed=False,
                detail=f"endpoints not provisioned/ready: {', '.join(sorted(missing))}",
            )
        return _passing(
            "service_paths", f"{len(ctx.connectivity.allowed)} declared flow(s) provisioned"
        )

    @staticmethod
    def _expected_deny_paths(ctx: ReadinessContext) -> ReadinessCheck:
        violations: list[str] = []
        for path in ctx.connectivity.prohibited:
            shared = ctx.segment_of(path.source) & ctx.segment_of(path.target)
            if shared:
                violations.append(f"{path.source}<->{path.target} on {sorted(shared)}")
        if violations:
            return ReadinessCheck(
                name="expected_deny_paths",
                passed=False,
                detail=f"prohibited pairs share a segment: {'; '.join(violations)}",
            )
        return _passing(
            "expected_deny_paths",
            f"{len(ctx.connectivity.prohibited)} prohibited path(s) separated",
        )


def _passing(name: str, detail: str) -> ReadinessCheck:
    return ReadinessCheck(name=name, passed=True, detail=detail)


__all__ = [
    "ReadinessCheck",
    "ReadinessChecker",
    "ReadinessContext",
    "ReadinessGate",
    "ReadinessResult",
]
