"""Reusable adapter conformance suite (plan §5.1, §14 "tool adapters behave inconsistently").

Any adapter - mock, ESXi, stimulus, access - must pass every check in
:data:`CONFORMANCE_CHECKS`. The suite has no pytest dependency; a test module
parametrizes over it::

    from cyberrange.adapters.conformance import CONFORMANCE_CHECKS, ConformanceSubject, run_check

    def make_subject() -> ConformanceSubject:
        clock = FixedClock()
        backend = FakeBackend(...)          # fresh fake backend per subject
        adapter = MyAdapter(backend, ...)
        return ConformanceSubject(
            adapter=adapter,
            clock=clock,
            context=make_context(clock, "res_000001"),
            other_context=make_context(clock, "res_000002"),
            scenario=(AdapterRequest(...create...), AdapterRequest(...configure...)),
            inventory=backend.inventory,     # REQUIRED: the backend's full provider truth
            start=AdapterRequest(...start something...),   # or None
            seed_unowned=lambda: backend.plant_site_object(...),
            inject_timeout=lambda op: backend.faults.timeout_next(op),
            make_unhealthy=lambda: backend.break_api(),
        )

    @pytest.mark.parametrize("check", sorted(CONFORMANCE_CHECKS))
    def test_conformance(check: str) -> None:
        run_check(check, make_subject)

A check raises :class:`ConformanceFailure` (an ``AssertionError``) explaining what is
wrong; :func:`run_conformance` runs them all and returns a report instead.

What a subject provides:

* ``context`` / ``other_context`` - two reservations at the adapter's site.
* ``scenario`` - requests that create resources, executed in order (fixed, or built per
  context, e.g. per-reservation VLANs or devices); ``start`` - optionally, something that
  runs and that a safe stop must halt.
* ``inventory`` (**required**) - the *backend's* complete inventory: every object at the
  provider, owned by any reservation or by none, as ``ProviderResource`` rows whose
  ``reservation_id`` is the provider-side ownership tag. It must not be the adapter's own
  filtered ``provider_inventory``: the leak, cleanup and isolation checks only see what
  this returns, so an adapter that forgets an object kind (a folder, a resource pool, a
  scratch disk) would otherwise hide its own leak.
* ``prepare(ctx)`` - optional prerequisites created through *other* adapters (VMs for a
  network adapter's port bindings). Whatever ``prepare`` creates is excluded from the
  leak and cleanup checks.
* ``seed_unowned()`` - plants unowned site infrastructure (``reservation_id`` None) of
  the kinds the adapter manages, ideally running. The isolation checks require at least
  one unowned resource to be visible and fail otherwise.
* ``inject_timeout(operation)`` (**required** for ``retry_after_timeout``) - makes the
  next call of that operation do its provider work and then time out.
* ``make_unhealthy()`` - optional; breaks the backend so ``health()`` must not report
  ``healthy``.
* ``clock`` must be advanceable (``FixedClock``) so the suite can expire a context.

Checks (each on a fresh subject):

* ``manifest`` - sealed manifest, every operation handled, family interface honoured.
* ``discover`` - discover reports the manifest digest and operations.
* ``idempotent_repeat`` - every scenario/start/lifecycle call repeated with the same key
  returns an identical receipt and changes no inventory.
* ``idempotent_replay`` - with the receipt cache lost (fresh store, as after a worker
  restart), re-executing every scenario/start request with the same key succeeds,
  reports the same created resource IDs and changes nothing at the provider: the
  *handler* is idempotent, not just the cache.
* ``retry_after_timeout`` - each scenario/start call times out after doing its work and
  is retried with the same key; the retry succeeds, the reservation ends with exactly
  the resources (by kind) of a fault-free run, and nothing outside the reservation (the
  other reservation's, unowned or *untagged* resources) was added, removed or changed.
  ``idempotent_replay`` applies the same outside-the-reservation comparison.
* ``reads_are_pure`` - every READ lifecycle operation (``discover``,
  ``validate_placement``, ``observe``, ``export_artifacts``) reports no effects and
  leaves provider-truth inventory unchanged.
* ``idempotency_conflict`` - the same key with another payload is rejected, no change.
* ``receipts_bound`` - receipts carry the context's reservation, tenant, correlation ID,
  key, request hash, and ordered timestamps.
* ``created_resources_reported`` - everything the scenario leaves at the provider for the
  reservation is listed in some ``resources_created`` (no hidden resources).
* ``cleanup_receipts`` - cleanup releases exactly what is still held, its receipt lists
  every released resource, and nothing of the reservation remains.
* ``cleanup_isolated`` - cleaning one reservation leaves the other reservation's and
  unowned (seeded) resources byte-for-byte unchanged.
* ``safe_stop`` - stop halts everything running in the reservation, removes nothing,
  leaves the other reservation's and unowned resources unchanged, works when idle, is
  idempotent.
* ``health`` - ``health()`` and ``lifecycle.observe`` report health, progress and limits;
  with ``make_unhealthy`` neither ``health()`` nor ``lifecycle.observe`` reports
  ``healthy``.
* ``probe`` - ``probe()`` returns a valid ``ProbeResult`` with a stable reason, is stable and
  pure (no provider change, no audit event), refuses a connection of an undeclared type, and
  with ``make_unhealthy`` is not healthy.
* ``connection_reference`` - a context carrying a ``ConnectionRef`` is accepted; an adapter
  whose manifest requires a connection refuses a context without one or with the wrong type.
* ``structured_errors`` - unknown/unsupported operations, bad parameters, missing targets
  and unknown resources yield ``rejected`` receipts with contract codes, no side effects;
  every error code seen is declared.
* ``context_refusal`` - expired, not-yet-valid, wrong-site and out-of-scope contexts are
  refused; another reservation's resource cannot be acted on or cleaned up.

Known limitations (a generic suite cannot see these; adapter-specific tests must):

* "Partial" is not a contract state. A call that reports ``succeeded`` while the provider
  object is still incomplete is not detected; ``ProviderResource.state`` is free text the
  suite does not interpret.
* Attribute corruption: a timeout or retry path that changes attributes of an existing
  resource of the reservation, without adding or removing resources, is not compared
  against the fault-free run (only resource kinds and counts are).
* Family READ operations that need family-specific parameters (``physical.cabling
  .validate``, ``telemetry.artifacts.export``, ``stimulus.results.export``) are not
  exercised by ``reads_are_pure``; only the universal reads are.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from cyberrange.adapters.connection import (
    PROBE_REASONS,
    ConnectionRef,
    ProbeReason,
    ProbeResult,
    ProbeTarget,
)
from cyberrange.adapters.contract import FAMILY_INTERFACES, Adapter
from cyberrange.adapters.errors import CONTRACT_ERROR_CODES, ErrorCode
from cyberrange.adapters.model import (
    AdapterRequest,
    Effect,
    ExecutionReceipt,
    HealthReport,
    HealthStatus,
    ProviderResource,
    ReceiptStatus,
    WorkloadContext,
)
from cyberrange.adapters.operations import (
    CLEANUP,
    DISCOVER,
    EXPORT_ARTIFACTS,
    OBSERVE,
    OPERATIONS,
    STOP,
    UNIVERSAL_OPERATIONS,
    VALIDATE_PLACEMENT,
)
from cyberrange.adapters.store import InMemoryReceiptStore
from cyberrange.domain import AdapterFamily, FixedClock
from cyberrange.domain import HealthStatus as ProbeStatus

Scenario = tuple[AdapterRequest, ...] | Callable[[WorkloadContext], Iterable[AdapterRequest]]
"""Requests that create resources: fixed, or built per context (e.g. per-reservation
VLANs or devices)."""
StartRequest = AdapterRequest | Callable[[WorkloadContext], AdapterRequest | None] | None


class ConformanceFailure(AssertionError):
    """An adapter violated the contract."""


@dataclass
class ConformanceSubject:
    adapter: Adapter
    clock: FixedClock
    context: WorkloadContext
    other_context: WorkloadContext
    scenario: Scenario
    inventory: Callable[[], Iterable[ProviderResource]]
    """Required: the backend's full provider-truth inventory (see module docstring)."""
    start: StartRequest = None
    prepare: Callable[[WorkloadContext], None] | None = None
    seed_unowned: Callable[[], None] | None = None
    inject_timeout: Callable[[str], None] | None = None
    make_unhealthy: Callable[[], None] | None = None
    prepared_ids: set[str] = field(default_factory=set, init=False)
    """IDs of resources ``prepare`` created (excluded from leak and cleanup checks)."""

    def scenario_for(self, context: WorkloadContext) -> tuple[AdapterRequest, ...]:
        if callable(self.scenario):
            return tuple(self.scenario(context))
        return tuple(self.scenario)

    def start_for(self, context: WorkloadContext) -> tuple[AdapterRequest, ...]:
        start = self.start(context) if callable(self.start) else self.start
        return () if start is None else (start,)

    def requests_for(self, context: WorkloadContext) -> tuple[AdapterRequest, ...]:
        return (*self.scenario_for(context), *self.start_for(context))

    def run_prepare(self, context: WorkloadContext) -> None:
        if self.prepare is None:
            return
        before = set(self.provider_state())
        self.prepare(context)
        self.prepared_ids |= set(self.provider_state()) - before

    def provider_state(self) -> dict[str, ProviderResource]:
        return {r.id: r for r in self.inventory()}

    def owned(self, reservation_id: str) -> dict[str, ProviderResource]:
        """Provider-truth resources of a reservation, minus what ``prepare`` created."""
        return {
            k: v
            for k, v in self.provider_state().items()
            if v.reservation_id == reservation_id and k not in self.prepared_ids
        }

    def unowned(self) -> dict[str, ProviderResource]:
        return {k: v for k, v in self.provider_state().items() if v.reservation_id is None}


@dataclass
class CheckResult:
    check: str
    passed: bool
    message: str = ""


@dataclass
class ConformanceReport:
    adapter: str
    version: str
    results: list[CheckResult] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    @property
    def failures(self) -> list[CheckResult]:
        return [r for r in self.results if not r.passed]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ConformanceFailure(message)


def _key(context: WorkloadContext, label: str) -> str:
    return f"conformance:{label}:{context.reservation_id}"


def _keyed(request: AdapterRequest, suffix: str) -> AdapterRequest:
    return request.evolve(idempotency_key=f"{request.idempotency_key}.{suffix}")


def _run(subject: ConformanceSubject, context: WorkloadContext) -> list[ExecutionReceipt]:
    """prepare + scenario (+ start) under ``context``; every call must succeed."""
    subject.run_prepare(context)
    receipts = []
    for request in subject.requests_for(context):
        receipt = subject.adapter.execute(context, request)
        _require(
            receipt.ok,
            f"scenario call {request.operation} did not succeed: "
            f"{receipt.status.value} {receipt.error_code}",
        )
        receipts.append(receipt)
    return receipts


def _lifecycle(subject: ConformanceSubject, op: str, label: str, **params: Any) -> AdapterRequest:
    return AdapterRequest.parse(
        {
            "operation": op,
            "idempotency_key": _key(subject.context, label),
            "parameters": params,
        }
    )


def _declared(adapter: Adapter, receipt: ExecutionReceipt) -> None:
    if receipt.error is not None:
        _require(
            adapter.manifest.declares_error(receipt.error.code),
            f"error code {receipt.error.code!r} is not declared in the manifest",
        )


def _rejected(adapter: Adapter, receipt: ExecutionReceipt, codes: Iterable[str], what: str) -> None:
    allowed = set(codes)
    _require(
        receipt.status is ReceiptStatus.REJECTED,
        f"{what}: expected a rejected receipt, got {receipt.status.value}",
    )
    _require(
        receipt.error_code in allowed,
        f"{what}: expected error code in {sorted(allowed)}, got {receipt.error_code!r}",
    )
    _declared(adapter, receipt)


# -- checks ------------------------------------------------------------------------


def check_manifest(subject: ConformanceSubject) -> None:
    adapter = subject.adapter
    manifest = adapter.manifest
    _require(manifest.checksum_ok(), "manifest checksum does not match its content")
    _require(
        isinstance(adapter, FAMILY_INTERFACES[manifest.family]),
        f"adapter does not implement the {manifest.family.value} family interface",
    )
    for op in manifest.operations:
        handler = getattr(adapter, OPERATIONS[op].handler_name, None)
        _require(callable(handler), f"no handler for {op}")
    _require(adapter.site == subject.context.site, "the subject's context is for another site")
    _require(
        bool(subject.scenario_for(subject.context)),
        "the subject must provide a scenario that creates resources",
    )


def check_discover(subject: ConformanceSubject) -> None:
    receipt = subject.adapter.execute(subject.context, _lifecycle(subject, DISCOVER, "discover"))
    _require(receipt.ok, f"discover failed: {receipt.error_code}")
    _require(
        receipt.outputs.get("manifest_hash") == subject.adapter.manifest.content_hash(),
        "discover does not report the manifest digest",
    )
    _require(
        tuple(receipt.outputs.get("operations", ())) == subject.adapter.manifest.operations,
        "discover does not report the supported operations",
    )
    _require(not receipt.resources_created, "discover created resources")


def check_idempotent_repeat(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    subject.run_prepare(ctx)
    requests = [*subject.requests_for(ctx)]
    requests += [
        _lifecycle(subject, OBSERVE, "observe"),
        _lifecycle(subject, VALIDATE_PLACEMENT, "placement"),
        _lifecycle(subject, EXPORT_ARTIFACTS, "export"),
        _lifecycle(subject, STOP, "stop"),
        _lifecycle(subject, CLEANUP, "cleanup"),
    ]
    for request in requests:
        first = adapter.execute(ctx, request)
        _require(first.ok, f"{request.operation} failed: {first.error_code}")
        before = subject.provider_state()
        subject.clock.advance(1)
        again = adapter.execute(ctx, request)
        _require(
            again == first,
            f"repeating {request.operation} with the same idempotency key returned a "
            "different receipt",
        )
        _require(
            subject.provider_state() == before,
            f"repeating {request.operation} with the same idempotency key changed the "
            "provider inventory",
        )


def check_idempotent_replay(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    _seed(subject)
    first = _run(subject, ctx)
    before = subject.provider_state()
    outside = _outside(subject, ctx)
    adapter.receipt_store = InMemoryReceiptStore()  # the receipt cache is lost
    for request, earlier in zip(subject.requests_for(ctx), first, strict=True):
        again = adapter.execute(ctx, request)
        _require(
            again.ok,
            f"re-executing {request.operation} with the same key after the receipt cache "
            f"was lost failed: {again.status.value} {again.error_code}",
        )
        _require(
            {r.id for r in again.resources_created} == {r.id for r in earlier.resources_created},
            f"re-executing {request.operation} with the same key reported different "
            "created resources (the handler ignores its idempotency key)",
        )
        _require(
            subject.provider_state() == before,
            f"re-executing {request.operation} with the same key changed the provider "
            "inventory (the handler ignores its idempotency key)",
        )
    _require_unchanged(subject, outside, "re-execution changed resources outside the reservation")


def check_retry_after_timeout(subject: ConformanceSubject) -> None:
    adapter, ctx, other = subject.adapter, subject.context, subject.other_context
    _require(
        subject.inject_timeout is not None,
        "the subject must provide inject_timeout so retries after a timeout can be checked",
    )
    assert subject.inject_timeout is not None
    _run(subject, other)
    reference = Counter(r.kind for r in subject.owned(other.reservation_id).values())
    subject.run_prepare(ctx)
    outside = _outside(subject, ctx)
    for request in subject.requests_for(ctx):
        subject.inject_timeout(request.operation)
        lost = adapter.execute(ctx, request)
        _require(
            lost.status is ReceiptStatus.TIMED_OUT,
            f"inject_timeout({request.operation!r}) did not produce a timed_out receipt "
            f"(got {lost.status.value})",
        )
        _declared(adapter, lost)
        retry = adapter.execute(ctx, request)
        _require(
            retry.ok,
            f"retrying {request.operation} after a timeout failed: {retry.error_code}",
        )
        lost_ids = {r.id for r in lost.resources_created}
        _require(
            lost_ids <= {r.id for r in retry.resources_created},
            f"the retry of {request.operation} does not report what the timed-out call created",
        )
    result = Counter(r.kind for r in subject.owned(ctx.reservation_id).values())
    _require(
        result == reference,
        f"after timeouts and retries the reservation holds {dict(sorted(result.items()))}, "
        f"a fault-free run holds {dict(sorted(reference.items()))} (duplicated on retry?)",
    )
    _require_unchanged(
        subject,
        outside,
        "timeouts and retries left or changed resources outside the reservation "
        "(an untagged orphan from the timed-out call?)",
    )


def _outside(subject: ConformanceSubject, ctx: WorkloadContext) -> dict[str, ProviderResource]:
    """Every provider-truth resource not owned by ``ctx``'s reservation: the other
    reservation's, unowned site infrastructure, and anything untagged."""
    return {
        k: v for k, v in subject.provider_state().items() if v.reservation_id != ctx.reservation_id
    }


def _require_unchanged(
    subject: ConformanceSubject, before: Mapping[str, ProviderResource], what: str
) -> None:
    """Resources outside the reservation must be exactly as they were: none added, removed
    or changed. (A call can only legitimately create resources of its own reservation;
    receipts cannot even name others.)"""
    after = _outside(subject, subject.context)
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    _require(
        not (added or removed or changed),
        f"{what}: added {added}, removed {removed}, changed {changed}",
    )


def _seed(subject: ConformanceSubject) -> dict[str, ProviderResource]:
    if subject.seed_unowned is not None:
        subject.seed_unowned()
    unowned = subject.unowned()
    _require(
        bool(unowned),
        "no unowned site infrastructure is visible: provide seed_unowned so isolation from "
        "it can be checked",
    )
    return unowned


def check_reads_are_pure(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    _seed(subject)
    _run(subject, subject.other_context)
    _run(subject, ctx)
    reads = [n for n in UNIVERSAL_OPERATIONS if OPERATIONS[n].effect is Effect.READ]
    for n, op in enumerate(reads):
        before = subject.provider_state()
        receipt = adapter.execute(ctx, _lifecycle(subject, op, f"read-{n}"))
        _require(receipt.ok, f"{op} failed: {receipt.error_code}")
        _require(
            not (
                receipt.resources_created
                or receipt.resources_released
                or receipt.resources_affected
            ),
            f"{op} is a read but its receipt reports effects",
        )
        _require(
            subject.provider_state() == before,
            f"{op} is a read but changed the provider inventory",
        )


def check_idempotency_conflict(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    receipts = _run(subject, ctx)
    first = subject.scenario_for(ctx)[0]
    before = subject.provider_state()
    other = first.evolve(target=None if first.target is None else f"{first.target}-x")
    if other.target is None:
        other = first.evolve(parameters={**first.parameters, "labels": {"conformance": "x"}})
    receipt = adapter.execute(ctx, other)
    _rejected(adapter, receipt, {ErrorCode.IDEMPOTENCY_CONFLICT}, "reused key, new payload")
    _require(subject.provider_state() == before, "a conflicting request changed inventory")
    _require(adapter.execute(ctx, first) == receipts[0], "the original receipt was lost")


def check_receipts_bound(subject: ConformanceSubject) -> None:
    ctx = subject.context
    receipts = _run(subject, ctx)
    receipts.append(subject.adapter.execute(ctx, _lifecycle(subject, CLEANUP, "cleanup")))
    requests = [*subject.requests_for(ctx)]
    for receipt, request in zip(receipts, [*requests, None], strict=True):
        _require(receipt.reservation_id == ctx.reservation_id, "receipt has another reservation")
        _require(receipt.tenant == ctx.tenant, "receipt has another tenant")
        _require(receipt.correlation_id == ctx.correlation_id, "receipt lost the correlation ID")
        _require(receipt.adapter == subject.adapter.name, "receipt names another adapter")
        _require(receipt.adapter_version == subject.adapter.version, "receipt version mismatch")
        _require(receipt.started_at <= receipt.finished_at, "receipt timestamps out of order")
        if request is not None:
            _require(receipt.idempotency_key == request.idempotency_key, "receipt lost the key")
            _require(receipt.request_hash == request.payload_hash(), "receipt request hash")
            _require(receipt.operation == request.operation, "receipt names another operation")


def check_created_resources_reported(subject: ConformanceSubject) -> None:
    ctx = subject.context
    receipts = _run(subject, ctx)
    reported = {r.id for rc in receipts for r in rc.resources_created}
    released = {r.id for rc in receipts for r in rc.resources_released}
    held = set(subject.owned(ctx.reservation_id))
    hidden = sorted(held - reported)
    _require(not hidden, f"resources exist that no receipt reports as created: {hidden}")
    missing = sorted(reported - released - held)
    _require(not missing, f"receipts report resources the provider does not hold: {missing}")
    _require(bool(reported), "the scenario created nothing")


def check_cleanup_receipts(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    receipts = _run(subject, ctx)
    reported = {r.id for rc in receipts for r in rc.resources_created}
    held = subject.owned(ctx.reservation_id)
    cleanup = adapter.execute(ctx, _lifecycle(subject, CLEANUP, "cleanup"))
    _require(cleanup.ok, f"cleanup failed: {cleanup.error_code}")
    released = {r.id for r in cleanup.resources_released}
    _require(
        set(held) <= released,
        f"cleanup receipt does not list everything it removed: {sorted(set(held) - released)}",
    )
    leftover = sorted(subject.owned(ctx.reservation_id))
    _require(not leftover, f"resources of the reservation remain after cleanup: {leftover}")
    still_reported = sorted(reported & set(subject.provider_state()))
    _require(not still_reported, f"created resources survive cleanup: {still_reported}")
    again = adapter.execute(ctx, _lifecycle(subject, CLEANUP, "cleanup-again"))
    _require(again.ok and not again.resources_released, "a second cleanup was not a no-op")


def check_cleanup_isolated(subject: ConformanceSubject) -> None:
    adapter, ctx, other = subject.adapter, subject.context, subject.other_context
    _seed(subject)
    _run(subject, other)
    _run(subject, ctx)
    before = subject.provider_state()
    _require(bool(subject.owned(other.reservation_id)), "nothing was created for the other context")
    untouched = {k: v for k, v in before.items() if v.reservation_id != ctx.reservation_id}
    cleanup = adapter.execute(ctx, _lifecycle(subject, CLEANUP, "cleanup"))
    _require(cleanup.ok, f"cleanup failed: {cleanup.error_code}")
    after = subject.provider_state()
    changed = sorted(k for k, v in untouched.items() if after.get(k) != v)
    _require(not changed, f"cleanup touched resources of another reservation: {changed}")
    _require(
        all(r.reservation_id == ctx.reservation_id for r in cleanup.resources_released),
        "cleanup receipt lists another reservation's resources",
    )


def check_safe_stop(subject: ConformanceSubject) -> None:
    adapter, ctx, other = subject.adapter, subject.context, subject.other_context
    idle = adapter.execute(ctx, _lifecycle(subject, STOP, "stop-idle"))
    _require(idle.ok, f"stop with nothing running failed: {idle.error_code}")
    _seed(subject)
    _run(subject, other)
    _run(subject, ctx)
    before = subject.owned(ctx.reservation_id)
    foreign = {
        k: v for k, v in subject.provider_state().items() if v.reservation_id != ctx.reservation_id
    }
    if subject.start_for(ctx):
        _require(
            any(r.running for r in before.values()),
            "the start request left nothing running",
        )
    stop = adapter.execute(ctx, _lifecycle(subject, STOP, "stop"))
    _require(stop.ok, f"stop failed: {stop.error_code}")
    _require(not stop.resources_released, "stop removed resources")
    after = subject.owned(ctx.reservation_id)
    _require(set(after) == set(before), "stop changed which resources exist")
    running = sorted(k for k, v in after.items() if v.running)
    _require(not running, f"resources still running after stop: {running}")
    state = subject.provider_state()
    changed = sorted(k for k, v in foreign.items() if state.get(k) != v)
    _require(
        not changed,
        f"stop changed resources of another reservation or site infrastructure: {changed}",
    )
    again = adapter.execute(ctx, _lifecycle(subject, STOP, "stop-again"))
    _require(again.ok and not again.resources_affected, "a second stop was not a no-op")


def check_health(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    report = adapter.health()
    _require(isinstance(report, HealthReport), "health() must return a HealthReport")
    _require(report.adapter == adapter.name, "health report names another adapter")
    _run(subject, ctx)
    observed = adapter.execute(ctx, _lifecycle(subject, OBSERVE, "observe"))
    _require(observed.ok, f"observe failed: {observed.error_code}")
    obs = observed.observation
    _require(obs is not None, "observe did not emit an observation")
    assert obs is not None
    names = {p.target for p in obs.progress}
    held = {r.name for r in subject.owned(ctx.reservation_id).values()}
    _require(held <= names, f"observe has no progress for {sorted(held - names)}")
    _require(not observed.resources_created, "observe created resources")
    if subject.make_unhealthy is not None:
        subject.make_unhealthy()
        sick = adapter.health()
        _require(
            sick.status is not HealthStatus.HEALTHY,
            "health() still reports healthy after the backend was made unhealthy",
        )
        sick_obs = adapter.execute(ctx, _lifecycle(subject, OBSERVE, "observe-sick"))
        _require(
            sick_obs.ok
            and sick_obs.observation is not None
            and sick_obs.observation.health.status is not HealthStatus.HEALTHY,
            "lifecycle.observe still reports healthy after the backend was made unhealthy",
        )


def check_probe(subject: ConformanceSubject) -> None:
    """The health probe is valid, stable, side-effect free and honest about problems."""
    adapter, ctx = subject.adapter, subject.context
    _run(subject, ctx)
    before = subject.provider_state()
    audited = len(getattr(adapter.audit, "events", ()))
    result = adapter.probe()
    _require(isinstance(result, ProbeResult), "probe() must return a ProbeResult")
    _require(result.reason in PROBE_REASONS, f"probe reason {result.reason!r} is not stable")
    _require(result.latency_ms >= 0, "probe latency is negative")
    _require(adapter.probe().status is result.status, "probe is not stable on an unchanged backend")
    _require(subject.provider_state() == before, "probe changed provider state (it must be pure)")
    _require(len(getattr(adapter.audit, "events", ())) == audited, "probe emitted an audit event")
    stranger = ProbeTarget(
        ref=ConnectionRef(
            connection_id="con_000001", connection_type="no_such_type", secret_version=1
        ),
        endpoint=None,
    )
    mismatch = adapter.probe(stranger)
    _require(
        mismatch.status is ProbeStatus.DOWN
        and mismatch.reason == ProbeReason.CONNECTION_TYPE_MISMATCH.value,
        "probe accepted a connection of a type the adapter does not declare",
    )
    if subject.make_unhealthy is not None:
        subject.make_unhealthy()
        sick = adapter.probe()
        _require(
            sick.status is not ProbeStatus.HEALTHY and sick.reason != ProbeReason.OK.value,
            "probe still reports healthy after the backend was made unhealthy",
        )


def check_connection_reference(subject: ConformanceSubject) -> None:
    """Connections reach an adapter only as references in the context."""
    adapter, ctx = subject.adapter, subject.context
    requirement = adapter.manifest.connection
    kind = requirement.connection_type if requirement is not None else "simulated"
    with_ref = ctx.evolve(
        connections={
            kind: ConnectionRef(connection_id="con_000001", connection_type=kind, secret_version=2)
        }
    )
    receipt = adapter.execute(with_ref, _lifecycle(subject, DISCOVER, "conn-ref"))
    _require(receipt.ok, f"a context with a connection reference was refused: {receipt.error_code}")
    if requirement is not None and requirement.required:
        bare = ctx.evolve(connections={})
        refused = adapter.execute(bare, _lifecycle(subject, DISCOVER, "conn-missing"))
        _rejected(
            adapter, refused, [ErrorCode.CONNECTION_REF_MISSING], "a context without the connection"
        )
        wrong = ctx.evolve(
            connections={
                requirement.connection_type: ConnectionRef(
                    connection_id="con_000001", connection_type="other_type"
                )
            }
        )
        refused = adapter.execute(wrong, _lifecycle(subject, DISCOVER, "conn-wrong"))
        _rejected(
            adapter, refused, [ErrorCode.CONNECTION_TYPE_MISMATCH], "a connection of another type"
        )


def check_structured_errors(subject: ConformanceSubject) -> None:
    adapter, ctx = subject.adapter, subject.context
    _run(subject, ctx)
    before = subject.provider_state()

    def req(op: str, label: str, **fields: Any) -> AdapterRequest:
        return AdapterRequest.parse(
            {"operation": op, "idempotency_key": _key(ctx, label), **fields}
        )

    unknown = adapter.execute(ctx, req("compute.vm.teleport", "unknown", target="x"))
    _rejected(adapter, unknown, {ErrorCode.UNKNOWN_OPERATION}, "unknown operation")
    foreign_family = next(
        f for f in AdapterFamily if f is not adapter.family and f is not AdapterFamily.ACCESS
    )
    foreign_op = next(n for n, s in OPERATIONS.items() if s.family is foreign_family)
    unsupported = adapter.execute(ctx, req(foreign_op, "unsupported", target="x"))
    _rejected(adapter, unsupported, {ErrorCode.UNSUPPORTED_OPERATION}, "foreign operation")
    first = subject.scenario_for(ctx)[0]
    bad_params = adapter.execute(
        ctx,
        _keyed(first, "badparam").evolve(parameters={**first.parameters, "not_a_parameter": 1}),
    )
    _rejected(adapter, bad_params, {ErrorCode.INVALID_PARAMETERS}, "unknown parameter")
    if OPERATIONS[first.operation].targeted:
        no_target = adapter.execute(
            ctx, _keyed(first, "notarget").evolve(target=None, resource_id=None)
        )
        _rejected(adapter, no_target, {ErrorCode.INVALID_PARAMETERS}, "missing target")
    targeted = next((n for n in adapter.manifest.operations if OPERATIONS[n].targeted), None)
    if targeted is not None:
        spec = OPERATIONS[targeted]
        missing = adapter.execute(
            ctx,
            req(
                targeted,
                "missing-resource",
                resource_id="rsc_doesnotexist",
                parameters=dict.fromkeys(sorted(spec.required), "x"),
            ),
        )
        _rejected(
            adapter,
            missing,
            {ErrorCode.RESOURCE_NOT_FOUND, ErrorCode.INVALID_PARAMETERS},
            "unknown resource",
        )
    _require(subject.provider_state() == before, "a rejected call changed provider inventory")
    for receipt in (unknown, unsupported, bad_params):
        _require(receipt.error is not None and receipt.error.message, "error without message")
        _require(
            receipt.error is not None and receipt.error.code in CONTRACT_ERROR_CODES,
            "contract violations must use contract error codes",
        )


def check_context_refusal(subject: ConformanceSubject) -> None:
    adapter, ctx, other = subject.adapter, subject.context, subject.other_context
    _run(subject, other)
    probe = _lifecycle(subject, OBSERVE, "probe")

    wrong_site = ctx.evolve(site=f"{ctx.site}-elsewhere")
    _rejected(
        adapter,
        adapter.execute(wrong_site, probe),
        {ErrorCode.CONTEXT_SITE_MISMATCH},
        "context for another site",
    )
    families = tuple(f for f in AdapterFamily if f is not adapter.family)
    no_scope = ctx.evolve(families=families)
    _rejected(
        adapter,
        adapter.execute(no_scope, probe),
        {ErrorCode.CONTEXT_SCOPE_DENIED},
        "context without the adapter's family",
    )
    named = ctx.evolve(adapters=("some-other-adapter",))
    _rejected(
        adapter,
        adapter.execute(named, probe),
        {ErrorCode.CONTEXT_SCOPE_DENIED},
        "context naming other adapters",
    )
    future = ctx.evolve(
        issued_at=subject.clock.now() + timedelta(hours=1),
        expires_at=subject.clock.now() + timedelta(hours=2),
    )
    _rejected(
        adapter,
        adapter.execute(future, probe),
        {ErrorCode.CONTEXT_NOT_YET_VALID},
        "context not valid yet",
    )

    others = subject.owned(other.reservation_id)
    _require(bool(others), "the scenario created nothing under the other context")
    before = subject.provider_state()
    for resource in sorted(others.values(), key=lambda r: r.id):
        for op in adapter.manifest.operations:
            spec = OPERATIONS[op]
            if not spec.targeted:
                continue
            receipt = adapter.execute(
                ctx,
                AdapterRequest.parse(
                    {
                        "operation": op,
                        "idempotency_key": _key(ctx, f"foreign-{resource.id}-{op}"),
                        "resource_id": resource.id,
                        "parameters": _fill(spec.required, others),
                    }
                ),
            )
            _require(
                not receipt.ok,
                f"{op} acted on resource {resource.id} of another reservation",
            )
            _declared(adapter, receipt)
    cleanup_foreign = adapter.execute(
        ctx,
        _lifecycle(subject, CLEANUP, "cleanup-foreign", resource_ids=sorted(others)),
    )
    _rejected(
        adapter,
        cleanup_foreign,
        {ErrorCode.OUTSIDE_CONTEXT, ErrorCode.RESOURCE_NOT_FOUND},
        "cleanup of another reservation's resources",
    )
    _require(
        subject.provider_state() == before,
        "calls under one context changed another reservation's resources",
    )
    # The same logical names exist under the other reservation: acting on them by name
    # under this context must not reach them (a no-op or a refusal, never an effect).
    for resource in sorted(others.values(), key=lambda r: r.id):
        for op in adapter.manifest.operations:
            spec = OPERATIONS[op]
            if not spec.targeted or spec.effect is Effect.CREATE:
                continue
            receipt = adapter.execute(
                ctx,
                AdapterRequest.parse(
                    {
                        "operation": op,
                        "idempotency_key": _key(ctx, f"byname-{resource.id}-{op}"),
                        "target": resource.name,
                        "parameters": _fill(spec.required, others),
                    }
                ),
            )
            _require(
                not (receipt.resources_released or receipt.resources_affected),
                f"{op} by name reached a resource of another reservation",
            )
            _declared(adapter, receipt)
    _require(
        subject.provider_state() == before,
        "calls by name under one context changed another reservation's resources",
    )
    subject.clock.set(ctx.expires_at)
    _rejected(
        adapter,
        adapter.execute(ctx, _lifecycle(subject, CLEANUP, "cleanup-expired")),
        {ErrorCode.CONTEXT_EXPIRED},
        "expired context",
    )
    _require(subject.provider_state() == before, "an expired context changed inventory")


def _fill(names: Iterable[str], others: Mapping[str, ProviderResource]) -> dict[str, Any]:
    """Plausible values for required parameters: names of the other reservation's
    resources where one is expected, so only ownership can stop the call."""
    some_name = next(iter(sorted(r.name for r in others.values())), "x")
    return dict.fromkeys(sorted(names), some_name)


CONFORMANCE_CHECKS: dict[str, Callable[[ConformanceSubject], None]] = {
    "manifest": check_manifest,
    "discover": check_discover,
    "idempotent_repeat": check_idempotent_repeat,
    "idempotent_replay": check_idempotent_replay,
    "reads_are_pure": check_reads_are_pure,
    "retry_after_timeout": check_retry_after_timeout,
    "idempotency_conflict": check_idempotency_conflict,
    "receipts_bound": check_receipts_bound,
    "created_resources_reported": check_created_resources_reported,
    "cleanup_receipts": check_cleanup_receipts,
    "cleanup_isolated": check_cleanup_isolated,
    "safe_stop": check_safe_stop,
    "health": check_health,
    "probe": check_probe,
    "connection_reference": check_connection_reference,
    "structured_errors": check_structured_errors,
    "context_refusal": check_context_refusal,
}


def run_check(name: str, make_subject: Callable[[], ConformanceSubject]) -> None:
    """Run one check on a fresh subject; raises :class:`ConformanceFailure`."""
    check = CONFORMANCE_CHECKS.get(name)
    if check is None:
        raise KeyError(f"unknown conformance check {name!r}")
    check(make_subject())


def run_conformance(make_subject: Callable[[], ConformanceSubject]) -> ConformanceReport:
    """Run every check (each on a fresh subject) and collect the results."""
    probe = make_subject()
    report = ConformanceReport(adapter=probe.adapter.name, version=probe.adapter.version)
    for name in CONFORMANCE_CHECKS:
        try:
            run_check(name, make_subject)
        except ConformanceFailure as exc:
            report.results.append(CheckResult(check=name, passed=False, message=str(exc)))
        else:
            report.results.append(CheckResult(check=name, passed=True))
    return report
