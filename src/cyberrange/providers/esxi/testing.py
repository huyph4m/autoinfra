"""Test support for the ESXi provider (not used by production code paths).

Builders for a deterministic fake vCenter site, workload contexts, per-family scenarios,
and ready-made conformance subjects for the two ESXi adapters. Mirrors
``cyberrange.adapters.testing`` so the provider tests (and later the compiler/workflow
tests) do not re-build the fake world.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from cyberrange.adapters import AdapterRequest, CapabilityManifest, WorkloadContext
from cyberrange.adapters.conformance import ConformanceSubject
from cyberrange.domain import (
    AdapterFamily,
    ApprovalRecord,
    FixedClock,
    IdPrefix,
    RecordingAuditSink,
    Role,
    SequentialIdFactory,
)
from cyberrange.inventory import EsxiSiteConfig, sample_inventory
from cyberrange.providers.esxi.base import EsxiAdapter
from cyberrange.providers.esxi.client import FakeVSphereClient
from cyberrange.providers.esxi.site import EsxiSite, build_esxi_adapters

SITE = "lab-east"
RES_A = "res_000001"
RES_B = "res_000002"
COR_A = "cor_000001"
COR_B = "cor_000002"

#: VLAN the sample ESXi site allocates to ranges (2000-2999).
BASE_VLAN = 2000


def esxi_config() -> EsxiSiteConfig:
    """The ESXi config of the sample single-site inventory."""
    config = sample_inventory("esxi").site(SITE).esxi
    assert config is not None
    return config


def approve(manifest: CapabilityManifest, clock: FixedClock, ids: Any) -> CapabilityManifest:
    record = ApprovalRecord(
        approval_id=ids.new_id(IdPrefix.APPROVAL),
        approver="sec-lead",
        approver_role=Role.SECURITY_APPROVER,
        decided_at=clock.now(),
        subject_hash=manifest.content_hash(),
    )
    return manifest.approved_by(record)


def esxi_context(
    clock: FixedClock,
    reservation_id: str = RES_A,
    correlation_id: str = COR_A,
    *,
    site: str = SITE,
    tenant: str = "tenant-a",
    hours: float = 4,
    **overrides: Any,
) -> WorkloadContext:
    data: dict[str, Any] = {
        "reservation_id": reservation_id,
        "tenant": tenant,
        "correlation_id": correlation_id,
        "site": site,
        "actor": "workflow-engine",
        "families": list(AdapterFamily),
        "issued_at": clock.now(),
        "expires_at": clock.now() + timedelta(hours=hours),
        # Only a reference; resolved to a value at the site agent, never here.
        "credentials": {"vcenter": "secret://sites/lab-east/vcenter-service-account"},
    }
    data.update(overrides)
    return WorkloadContext.parse(data)


def req(op: str, key: str, target: str | None = None, **parameters: Any) -> AdapterRequest:
    return AdapterRequest.parse(
        {"operation": op, "idempotency_key": key, "target": target, "parameters": parameters}
    )


@dataclass
class EsxiEnv:
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    client: FakeVSphereClient
    site: EsxiSite
    ctx_a: WorkloadContext
    ctx_b: WorkloadContext


def make_esxi_env(
    *, config: EsxiSiteConfig | None = None, connect: bool = True, **fake: Any
) -> EsxiEnv:
    clock = FixedClock()
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    client = FakeVSphereClient(config or esxi_config(), site=SITE, ids=ids, **fake)
    if connect:
        client.connect()
    site = build_esxi_adapters(
        client, clock=clock, ids=ids, audit=audit, approve=lambda m: approve(m, clock, ids)
    )
    return EsxiEnv(
        clock=clock,
        ids=ids,
        audit=audit,
        client=client,
        site=site,
        ctx_a=esxi_context(clock, RES_A, COR_A),
        ctx_b=esxi_context(clock, RES_B, COR_B),
    )


def _vlan(ctx: WorkloadContext) -> int:
    return BASE_VLAN + int(ctx.reservation_id.split("_")[1])


def compute_scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    return (
        req("compute.vm.clone", "c.web", "web", template="ubuntu-22.04", cpu=2, memory_mb=2048),
        req("compute.vm.clone", "c.db", "db", template="windows-2022"),
        req("compute.workload.configure", "c.web.cfg", "web", cpu=4),
        req("compute.workload.snapshot", "c.web.snap", "web", snapshot="base"),
    )


def network_scenario(ctx: WorkloadContext) -> tuple[AdapterRequest, ...]:
    vlan = _vlan(ctx)
    return (
        req("network.segment.create", "n.lan", "lan", vlan=vlan, cidr="10.0.1.0/24"),
        req("network.segment.create", "n.mon", "mon", vlan=vlan + 1),
        req("network.port.bind", "n.web0", "web:eth0", workload="web", port="eth0", segment="lan"),
        req(
            "network.mirror.create",
            "n.tap",
            "tap",
            source_segment="lan",
            destination_workload="ids",
            destination_port="eth1",
        ),
    )


def prep_vms(site: EsxiSite) -> Callable[[WorkloadContext], None]:
    def prepare(ctx: WorkloadContext) -> None:
        for name in ("web", "ids"):
            site.compute.call(
                ctx, "compute.vm.clone", f"prep.{name}", target=name, template="ubuntu-22.04"
            ).raise_for_status()

    return prepare


def esxi_subject_factory(
    family: AdapterFamily, adapter_cls: type[EsxiAdapter] | None = None
) -> Callable[[], ConformanceSubject]:
    """Conformance subjects for the ESXi adapters, judged on fake provider truth.

    ``adapter_cls`` replaces the family's adapter class (same client, same approved
    manifest), so a deliberately broken sample is judged with exactly the construction the
    correct adapter passes with.
    """

    def make() -> ConformanceSubject:
        env = make_esxi_env()
        default: EsxiAdapter = {
            AdapterFamily.COMPUTE: env.site.compute,
            AdapterFamily.NETWORK: env.site.network,
        }[family]
        adapter: EsxiAdapter = (
            default
            if adapter_cls is None
            else adapter_cls(
                client=env.client,
                manifest=default.manifest,
                clock=env.clock,
                ids=env.ids,
                audit=env.audit,
            )
        )

        common: dict[str, Any] = {
            "adapter": adapter,
            "clock": env.clock,
            "context": env.ctx_a,
            "other_context": env.ctx_b,
            "inventory": env.client.inventory,
            "seed_unowned": lambda: env.client.plant_template("extra-approved-template"),
            "inject_timeout": lambda op: env.client.faults.inject("timeout", operation=op),
            "make_unhealthy": lambda: env.client.set_healthy(False),
        }
        if family is AdapterFamily.COMPUTE:
            return ConformanceSubject(
                scenario=compute_scenario,
                start=req("compute.workload.power_on", "c.web.on", "web"),
                **common,
            )
        if family is AdapterFamily.NETWORK:
            return ConformanceSubject(
                scenario=network_scenario, prepare=prep_vms(env.site), **common
            )
        raise KeyError(family)

    return make
