"""Composition of the vCenter IaC path for the API composition root (task T57).

``VcenterIac`` is what an owner (or a test) supplies: how to build the site's engines, and the
few site settings the IaC path needs. :func:`compose_vcenter_iac` turns it into a runner and
a realiser per vCenter site and binds them, with the network policy, to the site's compute and
network adapters. Nothing here shells out: the engines do, and the live engines only exist when
the owner built them behind ``CYBERRANGE_LIVE_IAC`` and a connection gate (``iac/live.py``).

Imports the IaC package, so it is not imported by ``cyberrange.providers.esxi`` itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cyberrange.domain import AuditSink, Clock, EgressRule, IdFactory
from cyberrange.iac import (
    InMemoryLogSink,
    InMemoryStateStore,
    LiveGate,
    StateStore,
    StorePackageSource,
)
from cyberrange.iac.runner import IacRunner
from cyberrange.policy.bundle import EgressSettings
from cyberrange.providers.esxi.client import VSphereClient
from cyberrange.providers.esxi.compute import EsxiComputeAdapter
from cyberrange.providers.esxi.engine import FakeVCenterEngine
from cyberrange.providers.esxi.iac import IacRealiser, PlanBindings, TargetResolver
from cyberrange.providers.esxi.network import EsxiNetworkAdapter
from cyberrange.providers.esxi.plan_gate import PlanVerifiedEngine
from cyberrange.providers.esxi.verify import NetworkPolicy

if TYPE_CHECKING:
    from cyberrange.adapters import Adapter
    from cyberrange.catalog import DefinitionStore
    from cyberrange.compiler import ExecutionPlan

EngineFactory = Callable[[VSphereClient, NetworkPolicy, IdFactory], Mapping[str, Any]]
"""``(site client, network policy, ids) -> engines by name`` for one vCenter site."""


def fake_vcenter_engines(
    client: VSphereClient, policy: NetworkPolicy, ids: IdFactory
) -> Mapping[str, Any]:
    """The in-repo engine: registered as ``simulated``, behind the plan-time network gate.
    Needs the in-memory fake client (it plays the part of the vSphere provider)."""
    from cyberrange.providers.esxi.client import FakeVSphereClient

    if not isinstance(client, FakeVSphereClient):
        raise TypeError("the fake vCenter engine runs only against the fake vCenter client")
    engine = FakeVCenterEngine(client, ids=ids)
    return {"simulated": PlanVerifiedEngine(engine, policy=policy, inventory=client.inventory)}


@dataclass(frozen=True)
class VcenterIac:
    """What the composition needs to run definitions on vCenter sites."""

    engines: EngineFactory = fake_vcenter_engines
    implementation: str = "simulated"
    """Which vSphere starter implementation to install (``simulated`` or ``opentofu``)."""
    states: StateStore | None = None
    live_gate: LiveGate | None = None
    workdir_root: Path | None = None
    holding_network: str | None = None
    """The owner's existing network a machine is cloned onto before the platform binds its
    data NICs; never a range network and never an uplink."""
    template_aliases: Mapping[str, str] | None = None


def compose_vcenter_iac(
    wiring: VcenterIac,
    *,
    site_adapters: Sequence[Adapter],
    client: VSphereClient,
    definitions: DefinitionStore,
    plan_of: Callable[[str], ExecutionPlan | None],
    approved_egress: Callable[[str], Sequence[EgressRule]],
    egress_settings: EgressSettings,
    targets: TargetResolver | None,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    states: StateStore | None = None,
) -> IacRealiser:
    """Build the runner and realiser for one site and bind them to its ESXi adapters."""
    policy = NetworkPolicy(
        vlans=client.config.distributed_switch.range_vlans,
        egress_settings=egress_settings,
        approved_egress=approved_egress,
    )
    runner = IacRunner(
        source=StorePackageSource(definitions),
        engines=dict(wiring.engines(client, policy, ids)),
        clock=clock,
        ids=ids,
        audit=audit,
        states=wiring.states or states or InMemoryStateStore(),
        logs=InMemoryLogSink(),
        live_gate=wiring.live_gate,
        workdir_root=wiring.workdir_root,
    )
    realiser = IacRealiser(runner=runner, bindings=PlanBindings(plan_of), targets=targets)
    for adapter in site_adapters:
        if isinstance(adapter, EsxiComputeAdapter):
            adapter.bind_iac(
                realiser,
                policy,
                template_aliases=wiring.template_aliases,
                holding_network=wiring.holding_network,
            )
        elif isinstance(adapter, EsxiNetworkAdapter):
            adapter.bind_iac(realiser, policy)
    return realiser


__all__ = ["EngineFactory", "VcenterIac", "compose_vcenter_iac", "fake_vcenter_engines"]
