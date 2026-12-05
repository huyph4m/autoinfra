"""A simulated IaC engine that acts on the in-repo fake vCenter (task T57; decision D7).

On the IaC path the OpenTofu vSphere provider creates the machine and the port group. In the
default gate nothing may run a binary, so this engine plays the provider's part against
:class:`~cyberrange.providers.esxi.client.FakeVSphereClient`: it interprets the declarative
``iac/*.vsphere.sim.yaml`` file of a definition (what the HCL would declare), resolves the
values the HCL would read from ``var.cr_context`` (reservation, folder, resource pool, VLAN,
plane, template, sizing), and creates or removes tagged objects. A definition file may also
declare values literally (a name, a VLAN, an uplink, a route), exactly as an HCL file could, so
the plan-time checks can be exercised against a definition that breaks the rules.

Like every engine it records its state (resource IDs and names, no secrets), plans before it
applies (``PlannedChange`` with the attributes the plan-time checks read), destroys only what
that state records and only inside the instance's reservation, and returns partial state on
failure. Faults mirror the simulated engine's (``fail``, ``partial``, ``hang``,
``fail_destroy``). Files that are not vSphere definitions are handed to the plain
:class:`~cyberrange.iac.simulated.SimulatedEngine`, so one engine name serves both.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from cyberrange.connections.secrets import tenant_segment
from cyberrange.domain import (
    DomainValidationError,
    IdFactory,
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
from cyberrange.iac.simulated import (
    SIMULATED_ENGINE,
    SimFault,
    SimFaultMode,
    SimulatedEngine,
    SimulatedInfrastructure,
)
from cyberrange.providers.esxi.client import FakeVSphereClient

VSPHERE_PROVIDER = "vsphere"
_MAX_BYTES = 64 * 1024
_MAX_STATE_BYTES = 8 * 1024 * 1024
_KINDS = {"portgroup": "segment", "vm": "vm", "route": "route", "uplink": "uplink"}


@dataclass(frozen=True)
class _Declared:
    resource: str
    kind: str
    name: str
    attributes: dict[str, Any]


def _context(job: EngineJob) -> Mapping[str, Any]:
    context = job.variables.get("context", {})
    return context if isinstance(context, Mapping) else {}


def _vsphere(job: EngineJob) -> Mapping[str, Any]:
    found = _context(job).get("vsphere", {})
    return found if isinstance(found, Mapping) else {}


def _parse(job: EngineJob) -> tuple[list[_Declared], tuple[str, ...]] | None:
    """The declared resources, or ``None`` when the file is not a vSphere definition."""
    path = (job.workdir / job.entry_point).resolve()
    if job.workdir.resolve() not in path.parents or not path.is_file():
        raise EngineFailure("the entry point is not in the working directory", code="entry_missing")
    if path.stat().st_size > _MAX_BYTES:
        raise EngineFailure("the definition file is too large", code="entry_invalid")
    try:
        data = load_yaml(path.read_text("utf-8"), max_bytes=_MAX_BYTES)
    except (DomainValidationError, UnicodeDecodeError) as exc:
        raise EngineFailure("the definition file is not valid", code="entry_invalid") from exc
    if not isinstance(data, dict) or data.get("engine") != SIMULATED_ENGINE:
        raise EngineFailure("the entry point is not a simulated-engine file", code="entry_invalid")
    if data.get("provider") != VSPHERE_PROVIDER:
        return None
    raw = data.get("creates")
    if not isinstance(raw, list) or not raw or len(raw) > 16:
        raise EngineFailure("the file declares no resources to create", code="entry_invalid")
    node = job.key.node
    reservation = job.key.instance
    declared: list[_Declared] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or item.get("resource") not in _KINDS:
            raise EngineFailure("a declared resource is malformed", code="entry_invalid")
        resource = str(item["resource"])
        default = f"cr-{reservation}-{node}" if resource == "portgroup" else node
        name = item.get("name", default)
        if not isinstance(name, str) or not name or name in seen:
            raise EngineFailure("a declared resource name is malformed", code="entry_invalid")
        seen.add(name)
        attrs = {k: v for k, v in item.items() if k not in ("resource", "name")}
        declared.append(_Declared(resource, _KINDS[resource], name, attrs))
    outputs = data.get("outputs", [])
    if not isinstance(outputs, list) or not all(isinstance(o, str) for o in outputs):
        raise EngineFailure("the outputs list is malformed", code="entry_invalid")
    return declared, tuple(sorted(set(outputs)))


def _planned_attributes(job: EngineJob, item: _Declared) -> dict[str, Any]:
    """What the plan says about one object (what ``tofu show -json`` would report)."""
    segment = _context(job).get("segment", {})
    segment = segment if isinstance(segment, Mapping) else {}
    attrs: dict[str, Any] = {"name": item.name}
    if item.resource == "portgroup":
        attrs["vlan"] = item.attributes.get("vlan", segment.get("vlan"))
        attrs["plane"] = item.attributes.get("plane", segment.get("plane"))
    for key in ("uplink", "destination"):
        if key in item.attributes:
            attrs[key] = item.attributes[key]
    return {k: v for k, v in attrs.items() if v is not None}


def _dump(serial: int, resources: list[dict[str, Any]], outputs: Mapping[str, Any]) -> bytes:
    return json.dumps(
        {
            "engine": SIMULATED_ENGINE,
            "provider": VSPHERE_PROVIDER,
            "serial": serial,
            "resources": resources,
            "outputs": dict(outputs),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _load(job: EngineJob) -> dict[str, Any]:
    if job.state is None:
        return {"serial": 0, "resources": [], "outputs": {}}
    try:
        state = load_json(job.state, max_bytes=_MAX_STATE_BYTES)
        if state["engine"] != SIMULATED_ENGINE or not isinstance(state["resources"], list):
            raise ValueError
    except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
        raise IacError("the recorded state is not engine state", code="state_invalid") from exc
    return state  # type: ignore[no-any-return]


def _views(entries: list[dict[str, Any]]) -> tuple[EngineResource, ...]:
    return tuple(EngineResource(e["id"], e["kind"], e["name"]) for e in entries)


def _output(name: str, job: EngineJob, moids: Mapping[str, str]) -> Any:
    key = job.key
    context = _context(job)
    if name == "management_address":
        addresses = context.get("addresses", [])
        if isinstance(addresses, list) and addresses and isinstance(addresses[0], dict):
            return str(addresses[0].get("address", ""))
        return ""
    if name == "console_reference":
        return f"console://{key.instance}/{key.node}"
    if name == "credential_reference":
        digest = canonical_hash([key.instance, key.node]).removeprefix("sha256:")[:16]
        return f"secret://tenants/{tenant_segment(key.tenant)}/nodes/{digest}"
    if name == "segment_name":
        return f"cr-{key.instance}-{key.node}"
    if name == "vlan":
        segment = context.get("segment", {})
        return segment.get("vlan") if isinstance(segment, Mapping) else None
    return f"sim://{key.instance}/{key.node}/{name}"


class FakeVCenterEngine:
    """The simulated vSphere provider. Register it under the engine name ``simulated``."""

    name = SIMULATED_ENGINE
    live = False
    connection_types = frozenset({"simulated", "vcenter"})

    def __init__(self, client: FakeVSphereClient, *, ids: IdFactory) -> None:
        self._client = client
        self._plain = SimulatedEngine(SimulatedInfrastructure(ids=ids, site=client.site))
        self._board = SimulatedInfrastructure(ids=ids, site=client.site)
        self.runs: list[tuple[str, str, str]] = []
        """``(operation, node, idempotency key)`` of every vSphere run, for assertions."""

    # -- faults ---------------------------------------------------------------------

    def inject(self, mode: SimFaultMode | str, **rule: Any) -> SimFault:
        """Same rule vocabulary as :meth:`SimulatedInfrastructure.inject`."""
        return self._board.inject(mode, **rule)

    # -- IacEngine ------------------------------------------------------------------

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        try:
            return _views(load_json(state, max_bytes=_MAX_STATE_BYTES)["resources"])
        except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
            raise IacError("the recorded state is not engine state", code="state_invalid") from exc

    def environment_for(self, connection: ConnectionInfo, credential: str | None) -> dict[str, str]:
        return {}

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]:
        parsed = _parse(job)
        if parsed is None:
            return self._plain.plan(job)
        declared, _outputs = parsed
        have = {e["name"] for e in _load(job)["resources"]}
        return tuple(
            PlannedChange(
                "keep" if d.name in have else "create", d.kind, d.name, _planned_attributes(job, d)
            )
            for d in declared
        )

    def apply(self, job: EngineJob) -> EngineOutcome:
        parsed = _parse(job)
        if parsed is None:
            return self._plain.apply(job)
        declared, outputs = parsed
        self.runs.append(("apply", job.key.node, job.idempotency_key))
        fault = self._board.next_fault("apply", job.key.node)
        if fault is not None and fault.mode is SimFaultMode.FAIL:
            raise EngineFailure("injected engine failure", code="engine_error")
        state = _load(job)
        entries: dict[str, dict[str, Any]] = {e["name"]: e for e in state["resources"]}
        serial = int(state["serial"])
        created = 0
        moids: dict[str, str] = {}

        def snapshot() -> EngineOutcome:
            kept = list(entries.values())
            return EngineOutcome(_dump(serial, kept, {}), _views(kept), {})

        for item in declared:
            if job.cancel.cancelled:
                raise EngineCancelled("the run was cancelled", partial=snapshot())
            if item.name in entries:
                continue
            if fault is not None and fault.mode is SimFaultMode.PARTIAL and created >= fault.after:
                raise EngineFailure(
                    "injected partial apply", code="partial_apply", partial=snapshot()
                )
            if item.resource in ("route", "uplink"):
                moid = f"{item.resource}-{job.key.instance}-{item.name}"
            else:
                moid = self._create(job, item)
            moids[item.name] = moid
            serial += 1
            created += 1
            entries[item.name] = {"id": moid, "kind": item.kind, "name": item.name}
            job.on_line(f"created {item.kind} {item.name}")
        if fault is not None and fault.mode is SimFaultMode.PARTIAL and created <= fault.after:
            raise EngineFailure("injected partial apply", code="partial_apply", partial=snapshot())
        if fault is not None and fault.mode is SimFaultMode.HANG:
            raise EngineTimeout("the run exceeded its time-out", partial=snapshot())
        values = {name: _output(name, job, moids) for name in outputs}
        kept = list(entries.values())
        return EngineOutcome(_dump(serial, kept, values), _views(kept), values)

    def destroy(self, job: EngineJob) -> EngineOutcome:
        if job.state is not None and _parse_is_plain(job):
            return self._plain.destroy(job)
        self.runs.append(("destroy", job.key.node, job.idempotency_key))
        state = _load(job)
        fault = self._board.next_fault("destroy", job.key.node)
        if fault is not None and fault.mode is SimFaultMode.FAIL:
            raise EngineFailure("injected engine failure", code="engine_error")
        remaining = list(state["resources"])
        serial = int(state["serial"])
        for removed, entry in enumerate(reversed(state["resources"])):
            if job.cancel.cancelled:
                raise EngineCancelled(
                    "the run was cancelled",
                    partial=EngineOutcome(_dump(serial, remaining, {}), _views(remaining), {}),
                )
            if (
                fault is not None
                and fault.mode is SimFaultMode.FAIL_DESTROY
                and removed >= fault.after
            ):
                raise EngineFailure(
                    "injected failure while destroying",
                    code="destroy_failed",
                    partial=EngineOutcome(_dump(serial, remaining, {}), _views(remaining), {}),
                )
            if entry["kind"] in ("segment", "vm"):
                # only what this node's state records, and only in this reservation
                self._client.provider_destroy(entry["id"], reservation_id=job.key.instance)
            remaining.remove(entry)
            job.on_line(f"destroyed {entry['kind']} {entry['name']}")
        return EngineOutcome(None, (), {})

    # -- the provider's part --------------------------------------------------------

    def _create(self, job: EngineJob, item: _Declared) -> str:
        vs = _vsphere(job)
        reservation = job.key.instance
        if item.resource == "portgroup":
            vlan = item.attributes.get("vlan", _segment(job).get("vlan"))
            plane = item.attributes.get("plane", _segment(job).get("plane"))
            attrs: dict[str, Any] = {"segment": job.key.node, "vlan": vlan}
            if plane is not None:
                attrs["plane"] = plane
            if "uplink" in item.attributes:
                attrs["uplink"] = item.attributes["uplink"]
            row = self._client.provider_create(
                kind="portgroup",
                name=item.name,
                reservation_id=reservation,
                tenant=job.key.tenant,
                key=job.idempotency_key,
                attributes={**attrs, "vlan": vlan},
            )
            return row.id
        template = vs.get("template")
        if not isinstance(template, str) or not template:
            raise EngineFailure("no template resolved for the machine", code="template_not_found")
        parameters = job.variables.get("parameters", {})
        attrs = {
            "template": template,
            "folder": vs.get("folder_id"),
            "resource_pool": vs.get("resource_pool_id"),
            "cpu": parameters.get("vcpu"),
            "memory_mb": parameters.get("memory_mb"),
        }
        for optional in ("datastore", "cluster"):
            if vs.get(optional):
                attrs[optional] = vs[optional]
        attrs = {k: v for k, v in attrs.items() if v is not None}
        parent = vs.get("folder_id")
        row = self._client.provider_create(
            kind="vm",
            name=item.name,
            reservation_id=reservation,
            tenant=job.key.tenant,
            key=job.idempotency_key,
            attributes=attrs,
            parent_id=parent if isinstance(parent, str) else None,
        )
        return row.id


def _segment(job: EngineJob) -> Mapping[str, Any]:
    segment = _context(job).get("segment", {})
    return segment if isinstance(segment, Mapping) else {}


def _parse_is_plain(job: EngineJob) -> bool:
    """A recorded state written by the plain simulated engine has no ``provider`` marker."""
    try:
        return load_json(job.state or b"{}", max_bytes=_MAX_STATE_BYTES).get("provider") is None
    except DomainValidationError:
        return False
