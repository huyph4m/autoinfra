"""Test support for the vCenter IaC path (not used by production code paths).

``make_world`` builds the whole fake path in one call: a fake vCenter, the fake-vCenter engine
behind the plan-time network gate, an IaC runner over a definition registry that holds the
vSphere starter definitions, a binding source, and the ESXi adapters wired to the runner.
Provider tests and the end-to-end provisioning test share it, so both assert against the
same construction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from cyberrange.adapters.testing import approve as approve_manifest
from cyberrange.catalog import DefinitionRecord
from cyberrange.catalog.vsphere_starters import VSPHERE_VERSION, install_vsphere_starters
from cyberrange.compiler import DefinitionBinding
from cyberrange.domain import SequentialIdFactory, dump_yaml
from cyberrange.iac.adapter import StaticBindings
from cyberrange.iac.testing import IacEnv, make_env
from cyberrange.providers.esxi.client import FakeVSphereClient
from cyberrange.providers.esxi.engine import FakeVCenterEngine
from cyberrange.providers.esxi.iac import IacRealiser
from cyberrange.providers.esxi.manifests import COLLECTOR_TEMPLATE
from cyberrange.providers.esxi.plan_gate import PlanVerifiedEngine
from cyberrange.providers.esxi.site import EsxiSite, build_esxi_adapters
from cyberrange.providers.esxi.testing import SITE, esxi_config, esxi_context
from cyberrange.providers.esxi.verify import NetworkPolicy

SIM_ENTRY = "iac/main.vsphere.sim.yaml"


@dataclass
class World:
    env: IacEnv
    client: FakeVSphereClient
    engine: FakeVCenterEngine
    gate: PlanVerifiedEngine
    bindings: StaticBindings
    realiser: IacRealiser
    site: EsxiSite
    policy: NetworkPolicy
    ids: SequentialIdFactory
    clock: Any = field(default=None)

    def context(self, reservation: str = "res_000001", correlation: str = "cor_000001", **kw: Any):  # type: ignore[no-untyped-def]
        return esxi_context(self.env.clock, reservation, correlation, **kw)

    def record(self, definition: str) -> DefinitionRecord:
        found = self.env.store.find(None, definition, VSPHERE_VERSION)
        assert found is not None
        return found

    def vm_binding(
        self, node: str, *, template: str = "ubuntu-22.04", record: DefinitionRecord | None = None
    ) -> DefinitionBinding:
        return self.env.binding(
            record or self.record("vm"),
            node,
            parameters={"hostname": node, "template": template, "vcpu": 2, "memory_mb": 2048},
            context={"names": {"node": node}},
        )

    def switch_binding(
        self, node: str, *, record: DefinitionRecord | None = None
    ) -> DefinitionBinding:
        return self.env.binding(
            record or self.record("switch"),
            node,
            parameters={"hostname": node},
            context={"names": {"node": node}},
        )

    def register(self, binding: DefinitionBinding, reservation: str | None = None) -> None:
        self.bindings.register(binding, reservation_id=reservation)

    def custom(self, definition: str, kind: str, creates: list[dict[str, Any]]) -> DefinitionRecord:
        """An approved definition whose simulated file declares exactly ``creates``."""
        outputs = (
            ["segment_name", "vlan"]
            if kind == "switch"
            else ["console_reference", "credential_reference", "management_address"]
        )
        body = dump_yaml(
            {"engine": "simulated", "provider": "vsphere", "creates": creates, "outputs": outputs}
        ).encode()
        return self.env.publish(
            id=definition,
            kind="switch" if kind == "switch" else "vm",
            body=body,
            engine={
                "name": "simulated",
                "entry_point": SIM_ENTRY,
                "inputs": ["hostname"],
                "outputs": outputs,
            },
        )


def make_world(
    *,
    policy: NetworkPolicy | None = None,
    holding_network: str | None = None,
    install: bool = True,
    plan_gate: bool = True,
) -> World:
    ids = SequentialIdFactory()
    client = FakeVSphereClient(
        esxi_config(),
        site=SITE,
        ids=ids,
        templates=("ubuntu-22.04", "windows-2022", "kali", COLLECTOR_TEMPLATE),
    )
    client.connect()
    network_policy = policy or NetworkPolicy(vlans=esxi_config().distributed_switch.range_vlans)
    engine = FakeVCenterEngine(client, ids=ids)
    gate = PlanVerifiedEngine(engine, policy=network_policy, inventory=client.inventory)
    env = make_env(engines={"simulated": gate if plan_gate else engine})
    if install:
        install_vsphere_starters(env.registry, "simulated")
    bindings = StaticBindings()
    realiser = IacRealiser(runner=env.runner, bindings=bindings)
    site = build_esxi_adapters(
        client,
        clock=env.clock,
        ids=ids,
        audit=env.audit,
        approve=lambda m: approve_manifest(m, env.clock, ids),
        iac=realiser,
        network_policy=network_policy,
        holding_network=holding_network,
        suspend=True,
    )
    return World(
        env=env,
        client=client,
        engine=engine,
        gate=gate,
        bindings=bindings,
        realiser=realiser,
        site=site,
        policy=network_policy,
        ids=ids,
        clock=env.clock,
    )


__all__ = ["SIM_ENTRY", "World", "make_world"]
