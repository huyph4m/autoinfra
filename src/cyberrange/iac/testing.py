"""Test support for the IaC runner (not used by production code paths).

``make_env`` builds a deterministic world: a definition registry with approved packages for the
simulated engine, the simulated infrastructure and engine, a runner with in-memory state and
log, and the adapter with its conformance subject (``iac_subject_factory``). Other packages'
tests (instances, the vCenter provider) can import it instead of rebuilding it.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cyberrange.adapters import AdapterRequest, WorkloadContext
from cyberrange.adapters.conformance import ConformanceSubject
from cyberrange.adapters.testing import approve, make_context, req
from cyberrange.catalog import (
    PERMISSION_APPROVE,
    PERMISSION_MANAGE,
    DefinitionRecord,
    DefinitionRegistry,
    DefinitionStore,
    InMemoryDefinitionStore,
)
from cyberrange.compiler import DefinitionBinding
from cyberrange.domain import (
    FixedClock,
    Principal,
    RecordingAuditSink,
    SequentialIdFactory,
)
from cyberrange.iac.adapter import IacComputeAdapter, StaticBindings, iac_manifest
from cyberrange.iac.engine import IacEngine, LiveGate
from cyberrange.iac.model import RunRequest
from cyberrange.iac.runner import IacRunner, InMemoryLogSink, StorePackageSource
from cyberrange.iac.simulated import SimFaultMode, SimulatedEngine, SimulatedInfrastructure
from cyberrange.iac.state import InMemoryStateStore, StateStore

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
SITE = "lab-1"
SIM_FILE = "iac/main.sim.yaml"
SIM_BODY = (
    b"engine: simulated\n"
    b"node_kind: vm\n"
    b"creates:\n"
    b"- resource: vm\n"
    b"outputs:\n"
    b"- console_reference\n"
    b"- credential_reference\n"
    b"- management_address\n"
)
MARKER = "hunter2-MARKER-9f3a"
"""A planted credential: no receipt, log, event, state listing or error may contain it."""

AUTHOR_ROLE = "acme.definition_author"
APPROVER_ROLE = "acme.definition_approver"
AUTHOR = Principal(id="author-1", tenant=TENANT, roles=(AUTHOR_ROLE,))
APPROVER = Principal(id="approver-1", tenant=TENANT, roles=(APPROVER_ROLE,))
OTHER_AUTHOR = Principal(id="author-9", tenant=OTHER_TENANT, roles=(AUTHOR_ROLE,))
OTHER_APPROVER = Principal(id="approver-9", tenant=OTHER_TENANT, roles=(APPROVER_ROLE,))


class _RolePermissions:
    def holds(self, principal: Principal, permission: str) -> bool:
        grants = {AUTHOR_ROLE: {PERMISSION_MANAGE}, APPROVER_ROLE: {PERMISSION_APPROVE}}
        return any(permission in grants.get(r, ()) for r in principal.roles)


def manifest_data(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "acme-node",
        "version": "1.0.0",
        "display_name": "Acme node",
        "category": "lab",
        "kind": "vm",
        "description": "A node for IaC runner tests.",
        "ports": [{"id": "eth0", "type": "data"}],
        "parameter_schema": {
            "type": "object",
            "properties": {"hostname": {"type": "string", "format": "hostname"}},
            "required": ["hostname"],
        },
        "engine": {
            "name": "simulated",
            "entry_point": SIM_FILE,
            "inputs": ["hostname"],
            "outputs": ["console_reference", "credential_reference", "management_address"],
        },
    }
    data.update(copy.deepcopy(overrides))
    return data


@dataclass
class IacEnv:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    infra: SimulatedInfrastructure
    engine: SimulatedEngine
    store: DefinitionStore
    registry: DefinitionRegistry
    states: StateStore
    logs: InMemoryLogSink
    runner: IacRunner
    bindings: StaticBindings
    adapter: IacComputeAdapter
    ctx_a: WorkloadContext
    ctx_b: WorkloadContext
    workdir_root: Path | None

    def publish(
        self,
        *,
        body: bytes = SIM_BODY,
        files: Mapping[str, bytes] | None = None,
        approve_it: bool = True,
        author: Principal = AUTHOR,
        approver: Principal = APPROVER,
        **manifest: Any,
    ) -> DefinitionRecord:
        """Register (and by default submit and approve) a definition package."""
        data = manifest_data(**manifest)
        entry = data["engine"]["entry_point"]
        record = self.registry.register(author, data, {entry: body, **(files or {})})
        if approve_it:
            self.registry.submit(author, record.id)
            record = self.registry.approve(approver, record.id)
        return record

    def binding(
        self,
        record: DefinitionRecord,
        node: str,
        *,
        parameters: Mapping[str, Any] | None = None,
        context: Mapping[str, Any] | None = None,
    ) -> DefinitionBinding:
        m = record.manifest
        return DefinitionBinding.parse(
            {
                "node": node,
                "definition": m.pin(),
                "engine": m.engine.name,
                "entry_point": m.engine.entry_point,
                "parameters": dict(parameters or {"hostname": node}),
                "context": dict(context or {"names": {"node": node}}),
                "expected_outputs": list(m.engine.outputs),
            }
        )

    def request(
        self,
        binding: DefinitionBinding,
        key: str,
        *,
        tenant: str = TENANT,
        instance: str = "res_000001",
        **extra: Any,
    ) -> RunRequest:
        return RunRequest.parse(
            {
                "tenant": tenant,
                "instance": instance,
                "actor": "workflow-engine",
                "correlation_id": "cor_000001",
                "idempotency_key": key,
                "binding": binding,
                **extra,
            }
        )


def make_env(
    *,
    workdir_root: Path | None = None,
    states: StateStore | None = None,
    engines: Mapping[str, IacEngine] | None = None,
    live_gate: LiveGate | None = None,
    max_concurrent: int = 4,
    rules: tuple[Any, ...] = (),
) -> IacEnv:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    infra = SimulatedInfrastructure(ids=ids, site=SITE)
    engine = SimulatedEngine(infra)
    store = InMemoryDefinitionStore()
    registry = DefinitionRegistry(
        store=store,
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=_RolePermissions(),
        rules=rules,
    )
    state_store = states if states is not None else InMemoryStateStore()
    logs = InMemoryLogSink()
    runner = IacRunner(
        source=StorePackageSource(store),
        engines={"simulated": engine, **(engines or {})},
        clock=clock,
        ids=ids,
        audit=audit,
        states=state_store,
        logs=logs,
        live_gate=live_gate,
        workdir_root=workdir_root,
        max_concurrent=max_concurrent,
    )
    bindings = StaticBindings()
    adapter = IacComputeAdapter(
        runner=runner,
        bindings=bindings,
        manifest=approve(iac_manifest(), clock, ids),
        site=SITE,
        clock=clock,
        ids=ids,
        audit=audit,
        infrastructure=infra,
    )
    return IacEnv(
        clock=clock,
        ids=ids,
        audit=audit,
        infra=infra,
        engine=engine,
        store=store,
        registry=registry,
        states=state_store,
        logs=logs,
        runner=runner,
        bindings=bindings,
        adapter=adapter,
        ctx_a=make_context(clock, "res_000001", "cor_000001"),
        ctx_b=make_context(clock, "res_000002", "cor_000002"),
        workdir_root=workdir_root,
    )


SCENARIO_NODES = (
    ("compute.vm.clone", "web", {"template": "ubuntu-22.04"}),
    ("compute.vm.create", "db", {"image": "postgres-16"}),
    ("compute.container.create", "app", {"image": "nginx-1.27"}),
)


def iac_subject_factory(workdir_root: Path | None = None) -> Callable[[], ConformanceSubject]:
    """Conformance subjects for the IaC adapter over the simulated engine."""

    def make() -> ConformanceSubject:
        env = make_env(workdir_root=workdir_root)
        for operation, node, _params in SCENARIO_NODES:
            kind = "container" if operation.endswith("container.create") else "vm"
            record = env.publish(
                id=f"acme-{node}",
                kind=kind,
                body=SIM_BODY.replace(b"node_kind: vm", f"node_kind: {kind}".encode()),
            )
            env.bindings.register(env.binding(record, node))

        def scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
            return tuple(
                req(operation, f"{ctx.reservation_id}.{node}", node, **params)
                for operation, node, params in SCENARIO_NODES
            )

        def inject_timeout(operation: str) -> None:
            env.infra.inject(
                SimFaultMode.HANG, operation="destroy" if operation.endswith("delete") else "apply"
            )

        def break_engine() -> None:
            env.infra.healthy = False

        return ConformanceSubject(
            adapter=env.adapter,
            clock=env.clock,
            context=env.ctx_a,
            other_context=env.ctx_b,
            scenario=scenario,
            inventory=env.adapter.provider_inventory,
            seed_unowned=lambda: env.infra.plant(kind="vm", name="site-template-vm", running=True),
            inject_timeout=inject_timeout,
            make_unhealthy=break_engine,
        )

    return make
