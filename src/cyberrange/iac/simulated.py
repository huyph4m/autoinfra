"""The simulated IaC engine: the default for every gate (decision D7).

It interprets the *declarative metadata* of an ``iac/*.sim.yaml`` file - what the node would
create (``creates``), which outputs it yields (``outputs``) and optionally how long it takes
(``duration_seconds``) - against an in-memory :class:`SimulatedInfrastructure`. Nothing runs,
nothing is spawned, no network is opened. It is fully deterministic: resource IDs come from the
injected :class:`~cyberrange.domain.IdFactory`, iteration is sorted, and the only "time" is
the declared duration compared with the job's time-out.

The infrastructure tags every resource it creates with its owner (tenant, instance, node) and
refuses to remove a resource of another owner, so *destroy acts only on that node's state* is
enforced at the provider as well as in the engine (invariant 3).

Fault injection (:class:`SimFault`) for tests:

* ``fail`` - the Nth matching run fails before touching anything;
* ``partial`` - creates ``after`` resources, then fails (the state lists them);
* ``hang`` - does all its work, then exceeds the time-out;
* ``fail_destroy`` - removes ``after`` resources, then fails (the rest stay in state).
"""

from __future__ import annotations

import fnmatch
import json
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from cyberrange.connections.secrets import tenant_segment
from cyberrange.domain import (
    DomainValidationError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    canonical_hash,
    load_json,
    load_yaml,
)
from cyberrange.iac.engine import (
    ConnectionInfo,
    EngineJob,
    EngineOutcome,
    EngineResource,
    PlannedChange,
)
from cyberrange.iac.errors import EngineCancelled, EngineFailure, EngineTimeout, IacError
from cyberrange.iac.model import StateKey

SIMULATED_ENGINE = "simulated"
_MAX_SIM_BYTES = 64 * 1024
_MAX_CREATES = 64

_MAX_JSON_BYTES = 64 * 1024 * 1024


def _loads(text: str | bytes) -> Any:
    return load_json(text, max_bytes=_MAX_JSON_BYTES)


class SimFaultMode(StrEnum):
    FAIL = "fail"
    PARTIAL = "partial"
    HANG = "hang"
    FAIL_DESTROY = "fail_destroy"


@dataclass
class SimFault:
    mode: SimFaultMode
    operation: str | None = None
    """``apply``, ``destroy`` or ``None`` (both)."""
    node: str | None = None
    """A node name or glob, or ``None`` (every node)."""
    nth: int = 1
    times: int = 1
    after: int = 1
    """For ``partial`` and ``fail_destroy``: how many resources are handled first."""
    seen: int = 0
    fired: int = 0

    def applies(self, operation: str, node: str) -> bool:
        if self.operation is not None and self.operation != operation:
            return False
        if self.node is not None and not fnmatch.fnmatchcase(node, self.node):
            return False
        if self.mode is SimFaultMode.FAIL_DESTROY:
            return operation == "destroy"
        if self.mode in (SimFaultMode.PARTIAL, SimFaultMode.HANG):
            return operation == "apply"
        return True


@dataclass(frozen=True)
class SimResource:
    """One row of the simulated provider's truth."""

    id: str
    kind: str
    name: str
    owner: StateKey | None
    idempotency_key: str | None = None
    running: bool = False
    attributes: Mapping[str, Any] = field(default_factory=dict)


class SimulatedInfrastructure:
    """The in-memory provider the simulated engine acts on (inspectable inventory)."""

    def __init__(self, *, ids: IdFactory, site: str = "lab-1") -> None:
        self._ids = ids
        self.site = site
        self._rows: dict[str, SimResource] = {}
        self._lock = threading.RLock()
        self._faults: list[SimFault] = []
        self.healthy = True
        """Set to ``False`` to make the engine health check report unhealthy."""

    # -- inventory -----------------------------------------------------------------

    def inventory(
        self,
        *,
        tenant: str | None = None,
        instance: str | None = None,
        node: str | None = None,
        owned_only: bool = False,
    ) -> tuple[SimResource, ...]:
        with self._lock:
            rows = sorted(self._rows.values(), key=lambda r: r.id)
        return tuple(
            r
            for r in rows
            if (not owned_only or r.owner is not None)
            and (tenant is None or (r.owner is not None and r.owner.tenant == tenant))
            and (instance is None or (r.owner is not None and r.owner.instance == instance))
            and (node is None or (r.owner is not None and r.owner.node == node))
        )

    def get(self, resource_id: str) -> SimResource | None:
        with self._lock:
            return self._rows.get(resource_id)

    def plant(self, *, kind: str, name: str, running: bool = False) -> SimResource:
        """Unowned site infrastructure (for isolation tests)."""
        with self._lock:
            row = SimResource(
                self._ids.new_id(IdPrefix.RESOURCE), kind, name, None, running=running
            )
            self._rows[row.id] = row
            return row

    # -- owner-checked mutation (used by the engine) -------------------------------

    def create(
        self,
        owner: StateKey,
        *,
        kind: str,
        name: str,
        idempotency_key: str,
        attributes: Mapping[str, Any],
    ) -> SimResource:
        with self._lock:
            row = SimResource(
                self._ids.new_id(IdPrefix.RESOURCE),
                kind,
                name,
                owner,
                idempotency_key=idempotency_key,
                attributes=dict(attributes),
            )
            self._rows[row.id] = row
            return row

    def update(self, owner: StateKey, resource_id: str, **changes: Any) -> SimResource:
        with self._lock:
            row = self._owned(owner, resource_id)
            row = replace(row, **changes)
            self._rows[row.id] = row
            return row

    def remove(self, owner: StateKey, resource_id: str) -> bool:
        """Remove one of ``owner``'s resources. ``False`` if it is already gone; a resource of
        another owner (or none) is refused and left alone."""
        with self._lock:
            row = self._rows.get(resource_id)
            if row is None:
                return False
            if row.owner != owner:
                raise InvariantViolationError(
                    "refusing to remove a resource the node's state does not own",
                    code="foreign_resource",
                    details={"resource_id": resource_id},
                )
            del self._rows[resource_id]
            return True

    def _owned(self, owner: StateKey, resource_id: str) -> SimResource:
        row = self._rows.get(resource_id)
        if row is None or row.owner != owner:
            raise InvariantViolationError(
                "no such resource for this owner", code="foreign_resource"
            )
        return row

    def set_running(self, resource_id: str, running: bool) -> SimResource:
        """Power state belongs to the provider adapter, not the engine (D7(c)); used by the
        runner's adapter for the operations on a running machine."""
        with self._lock:
            row = self._rows.get(resource_id)
            if row is None:
                raise InvariantViolationError("no such resource", code="resource_not_found")
            row = replace(row, running=running)
            self._rows[resource_id] = row
            return row

    # -- faults ---------------------------------------------------------------------

    def inject(
        self,
        mode: SimFaultMode | str,
        *,
        operation: str | None = None,
        node: str | None = None,
        nth: int = 1,
        times: int = 1,
        after: int = 1,
    ) -> SimFault:
        if nth < 1 or times < 1 or after < 0:
            raise DomainValidationError("invalid fault rule", code="invalid_fault_rule")
        fault = SimFault(SimFaultMode(mode), operation, node, nth, times, after)
        with self._lock:
            self._faults.append(fault)
        return fault

    def clear_faults(self) -> None:
        with self._lock:
            self._faults.clear()

    def next_fault(self, operation: str, node: str) -> SimFault | None:
        with self._lock:
            chosen: SimFault | None = None
            for fault in self._faults:
                if fault.fired >= fault.times or not fault.applies(operation, node):
                    continue
                fault.seen += 1
                if chosen is None and fault.seen >= fault.nth:
                    fault.fired += 1
                    chosen = fault
            return chosen


def _kind_for(node_kind: str) -> str:
    return "container" if node_kind == "container" else "vm"


@dataclass(frozen=True)
class _Declared:
    kind: str
    name: str
    attributes: dict[str, Any]


@dataclass(frozen=True)
class _Spec:
    creates: tuple[_Declared, ...]
    outputs: tuple[str, ...]
    duration_seconds: float


def _parse(job: EngineJob) -> _Spec:
    path = (job.workdir / job.entry_point).resolve()
    if job.workdir.resolve() not in path.parents or not path.is_file():
        raise EngineFailure("the entry point is not in the working directory", code="entry_missing")
    if path.stat().st_size > _MAX_SIM_BYTES:
        raise EngineFailure("the simulated definition file is too large", code="entry_invalid")
    try:
        data = load_yaml(path.read_text("utf-8"), max_bytes=_MAX_SIM_BYTES)
    except (DomainValidationError, UnicodeDecodeError) as exc:
        raise EngineFailure(
            "the simulated definition file is not valid", code="entry_invalid"
        ) from exc
    if not isinstance(data, dict) or data.get("engine") != SIMULATED_ENGINE:
        raise EngineFailure("the entry point is not a simulated-engine file", code="entry_invalid")
    node_kind = str(data.get("node_kind", "vm"))
    raw = data.get("creates")
    if raw is None:  # a file that declares nothing creates the node itself
        raw = [{"resource": node_kind}]
    if not isinstance(raw, list) or not raw or len(raw) > _MAX_CREATES:
        raise EngineFailure("the file declares no resources to create", code="entry_invalid")
    declared: list[_Declared] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict) or not isinstance(item.get("resource"), str):
            raise EngineFailure("a declared resource is malformed", code="entry_invalid")
        name = job.key.node if index == 0 else f"{job.key.node}-{item['resource']}"
        kind = str(item.get("kind") or _kind_for(node_kind))
        if name in seen:
            raise EngineFailure("two declared resources share a name", code="entry_invalid")
        seen.add(name)
        attrs: dict[str, Any] = {}
        if isinstance(item.get("ports"), list):
            attrs["ports"] = sorted(str(p) for p in item["ports"])
        if isinstance(item.get("attributes"), dict):
            attrs.update(item["attributes"])
        declared.append(_Declared(kind, name, attrs))
    outputs = data.get("outputs", [])
    if not isinstance(outputs, list) or not all(isinstance(o, str) for o in outputs):
        raise EngineFailure("the outputs list is malformed", code="entry_invalid")
    duration = data.get("duration_seconds", 0)
    if isinstance(duration, bool) or not isinstance(duration, int | float) or duration < 0:
        raise EngineFailure("duration_seconds is malformed", code="entry_invalid")
    return _Spec(tuple(declared), tuple(sorted(set(outputs))), float(duration))


def _load_state(job: EngineJob) -> dict[str, Any]:
    if job.state is None:
        return {"engine": SIMULATED_ENGINE, "serial": 0, "resources": [], "outputs": {}}
    try:
        state = _loads(job.state)
        if state["engine"] != SIMULATED_ENGINE or not isinstance(state["resources"], list):
            raise ValueError
    except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
        raise IacError(
            "the recorded state is not simulated-engine state", code="state_invalid"
        ) from exc
    return state


def _dump_state(
    serial: int, resources: Iterable[dict[str, Any]], outputs: Mapping[str, Any]
) -> bytes:
    return json.dumps(
        {
            "engine": SIMULATED_ENGINE,
            "serial": serial,
            "resources": list(resources),
            "outputs": dict(outputs),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _views(entries: Iterable[dict[str, Any]]) -> tuple[EngineResource, ...]:
    return tuple(
        EngineResource(e["id"], e["kind"], e["name"], dict(e.get("attributes", {})))
        for e in entries
    )


def _output_value(name: str, job: EngineJob) -> Any:
    key = job.key
    if name == "management_address":
        addresses = job.variables.get("context", {}).get("addresses", [])
        if addresses and isinstance(addresses[0], dict) and addresses[0].get("address"):
            return str(addresses[0]["address"])
        digest = int(canonical_hash([key.tenant, key.instance, key.node])[-4:], 16)
        return f"198.51.100.{1 + digest % 250}"
    if name == "console_reference":
        return f"console://{key.instance}/{key.node}"
    if name == "credential_reference":
        digest = canonical_hash([key.instance, key.node]).removeprefix("sha256:")[:16]
        return f"secret://tenants/{tenant_segment(key.tenant)}/nodes/{digest}"
    return f"sim://{key.instance}/{key.node}/{name}"


class SimulatedEngine:
    """Deterministic engine over a :class:`SimulatedInfrastructure`."""

    name = SIMULATED_ENGINE
    live = False
    connection_types = frozenset({"simulated"})

    def __init__(self, infrastructure: SimulatedInfrastructure) -> None:
        self.infrastructure = infrastructure
        self.runs: list[tuple[str, StateKey, str]] = []
        """``(operation, key, idempotency key)`` of every run, for assertions."""

    # -- IacEngine -----------------------------------------------------------------

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        try:
            parsed = _loads(state)
            return _views(parsed["resources"])
        except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
            raise IacError(
                "the recorded state is not simulated-engine state", code="state_invalid"
            ) from exc

    def environment_for(self, connection: ConnectionInfo, credential: str | None) -> dict[str, str]:
        return {}  # nothing is reached, so no credential is ever needed

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]:
        spec = _parse(job)
        state = _load_state(job)
        have = {e["name"]: e for e in state["resources"]}
        wanted = {d.name: d for d in spec.creates}
        changes = [
            PlannedChange("keep" if d.name in have else "create", d.kind, d.name)
            for d in spec.creates
        ]
        changes += [
            PlannedChange("delete", e["kind"], e["name"])
            for e in state["resources"]
            if e["name"] not in wanted
        ]
        return tuple(changes)

    def apply(self, job: EngineJob) -> EngineOutcome:
        infra = self.infrastructure
        self.runs.append(("apply", job.key, job.idempotency_key))
        spec = _parse(job)
        state = _load_state(job)
        fault = infra.next_fault("apply", job.key.node)
        if fault is not None and fault.mode is SimFaultMode.FAIL:
            raise EngineFailure("injected engine failure", code="engine_error")
        entries: dict[str, dict[str, Any]] = {e["name"]: e for e in state["resources"]}
        serial = int(state["serial"])
        wanted = {d.name for d in spec.creates}
        created = 0
        job.on_line(f"simulated apply: {len(spec.creates)} declared resource(s)")

        def snapshot() -> EngineOutcome:
            kept = sorted(entries.values(), key=lambda e: e["id"])
            return EngineOutcome(_dump_state(serial, kept, {}), _views(kept), {})

        for gone in sorted(set(entries) - wanted):  # no longer declared: remove from state
            entry = entries[gone]
            infra.remove(job.key, entry["id"])
            del entries[gone]
            job.on_line(f"removed {entry['kind']} {gone}")
        for declared in spec.creates:
            if job.cancel.cancelled:
                raise EngineCancelled("the run was cancelled", partial=snapshot())
            if declared.name in entries:
                job.on_line(f"unchanged {declared.kind} {declared.name}")
                continue
            if fault is not None and fault.mode is SimFaultMode.PARTIAL and created >= fault.after:
                raise EngineFailure(
                    "injected partial apply", code="partial_apply", partial=snapshot()
                )
            row = infra.create(
                job.key,
                kind=declared.kind,
                name=declared.name,
                idempotency_key=job.idempotency_key,
                attributes=declared.attributes,
            )
            serial += 1
            created += 1
            entries[declared.name] = {
                "id": row.id,
                "kind": row.kind,
                "name": row.name,
                "attributes": dict(row.attributes),
            }
            job.on_line(f"created {row.kind} {row.name}")
        if fault is not None and fault.mode is SimFaultMode.PARTIAL and created <= fault.after:
            raise EngineFailure("injected partial apply", code="partial_apply", partial=snapshot())
        if spec.duration_seconds > job.timeout_seconds or (
            fault is not None and fault.mode is SimFaultMode.HANG
        ):
            raise EngineTimeout("the run exceeded its time-out", partial=snapshot())
        outputs = {name: _output_value(name, job) for name in spec.outputs}
        kept = sorted(entries.values(), key=lambda e: e["id"])
        return EngineOutcome(_dump_state(serial, kept, outputs), _views(kept), outputs)

    def destroy(self, job: EngineJob) -> EngineOutcome:
        infra = self.infrastructure
        self.runs.append(("destroy", job.key, job.idempotency_key))
        state = _load_state(job)
        fault = infra.next_fault("destroy", job.key.node)
        if fault is not None and fault.mode is SimFaultMode.FAIL:
            raise EngineFailure("injected engine failure", code="engine_error")
        remaining = list(state["resources"])
        serial = int(state["serial"])
        for removed, entry in enumerate(reversed(state["resources"])):  # reverse creation order
            if job.cancel.cancelled:
                raise EngineCancelled(
                    "the run was cancelled",
                    partial=EngineOutcome(
                        _dump_state(serial, remaining, {}), _views(remaining), {}
                    ),
                )
            if (
                fault is not None
                and fault.mode is SimFaultMode.FAIL_DESTROY
                and removed >= fault.after
            ):
                raise EngineFailure(
                    "injected failure while destroying",
                    code="destroy_failed",
                    partial=EngineOutcome(
                        _dump_state(serial, remaining, {}), _views(remaining), {}
                    ),
                )
            infra.remove(job.key, entry["id"])  # only what this node's state records
            remaining.remove(entry)
            job.on_line(f"destroyed {entry['kind']} {entry['name']}")
        return EngineOutcome(None, (), {})
