"""T21: the ESXi telemetry adapter (AC2 compile, AC3 ownership, AC4 no secrets/config)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from tests.catalog.conftest import QUOTAS, TENANT, approved_revision, window

from cyberrange.adapters import AdapterRegistry, ReceiptStatus
from cyberrange.catalog import ComponentCatalog, TemplateCatalog
from cyberrange.compiler import TopologyCompiler
from cyberrange.domain import (
    DomainValidationError,
    FixedClock,
    RecordingAuditSink,
    SequentialIdFactory,
)
from cyberrange.inventory import (
    AllocationService,
    InMemoryInventoryStore,
    NoApprovalRequired,
    ReservationService,
    sample_inventory,
)
from cyberrange.providers.esxi import FakeVSphereClient, build_esxi_adapters
from cyberrange.providers.esxi.testing import (
    RES_A,
    RES_B,
    EsxiEnv,
    approve,
    make_esxi_env,
    plant_unowned_vm,
    prep_telemetry,
    req,
    telemetry_scenario,
)

COLLECTOR_VM = "collector"


def _env() -> EsxiEnv:
    env = make_esxi_env()
    prep_telemetry(env.site)(env.ctx_a)
    return env


def _run(env: EsxiEnv) -> None:
    for r in telemetry_scenario(env.ctx_a):
        env.site.telemetry.execute(env.ctx_a, r).raise_for_status()


def _state(env: EsxiEnv) -> tuple[Any, Any]:
    return env.client.inventory(), env.site.telemetry.provider_inventory()


# -------------------------------------------------------------- AC2: compile


def _compiler() -> TopologyCompiler:
    clock, ids, audit = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    inventory = sample_inventory("esxi")
    site = inventory.sites[0].name
    config = inventory.site(site).esxi
    assert config is not None
    client = FakeVSphereClient(config, site=site, ids=ids)
    client.connect()
    esxi = build_esxi_adapters(
        client, clock=clock, ids=ids, audit=audit, approve=lambda m: _approve(m, clock, ids)
    )
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit)
    for adapter in esxi.adapters:  # only build_esxi_adapters: no mock adapter anywhere
        registry.register(adapter.manifest, adapter, site=site)
    store = InMemoryInventoryStore()
    return TopologyCompiler(
        inventory=inventory,
        reservations=ReservationService(
            inventory=inventory,
            store=store,
            clock=clock,
            ids=ids,
            audit=audit,
            quotas=QUOTAS,
            approvals=NoApprovalRequired(),
        ),
        allocations=AllocationService(
            inventory=inventory, store=store, clock=clock, ids=ids, audit=audit
        ),
        registry=registry,
        clock=clock,
        ids=ids,
        audit=audit,
    )


def _approve(manifest: Any, clock: FixedClock, ids: Any) -> Any:
    return approve(manifest, clock, ids)


@pytest.mark.parametrize("template_id", [t.id for t in TemplateCatalog.load_default().templates()])
def test_every_template_compiles_on_esxi_with_only_esxi_adapters(template_id: str) -> None:
    templates = TemplateCatalog.load_default(ComponentCatalog.load_default())
    topology, report = templates.instantiate_validated(template_id, {}, tenant=TENANT)
    result = _compiler().compile(approved_revision(topology, report), window=window(), actor="a")
    operations = {s.operation for s in result.plan.steps}
    assert "telemetry.collector.attach" in operations
    assert {"telemetry.source.configure", "telemetry.collection.start"} <= operations


def test_telemetry_adapter_is_registered_with_a_sealed_manifest() -> None:
    env = make_esxi_env()
    assert env.site.telemetry in env.site.adapters
    assert env.site.telemetry.manifest.provider == "esxi"
    assert env.site.telemetry.manifest.checksum is not None


# ------------------------------------------------------------ behaviour


def test_scenario_records_simulated_state_and_exports_references() -> None:
    env = _env()
    t = env.site.telemetry
    _run(env)
    rows = t.provider_inventory(RES_A)
    assert {r.kind for r in rows} == {"collector", "telemetry_source"}
    start = t.execute(env.ctx_a, req("telemetry.collection.start", "s1", COLLECTOR_VM))
    assert start.ok
    collector = next(r for r in t.provider_inventory(RES_A) if r.kind == "collector")
    assert collector.running and collector.attributes["sessions"] == 1
    export = t.execute(env.ctx_a, req("telemetry.artifacts.export", "e1", COLLECTOR_VM))
    assert export.ok and {a.kind for a in export.artifacts} == {"flow", "pcap"}
    assert all(a.locator.startswith("sim://esxi/") for a in export.artifacts)
    again = t.execute(env.ctx_a, req("telemetry.artifacts.export", "e2", COLLECTOR_VM))
    assert [a.content_hash for a in again.artifacts] == [a.content_hash for a in export.artifacts]
    # start with another key while running is not a second session
    t.execute(env.ctx_a, req("telemetry.collection.start", "s2", COLLECTOR_VM)).raise_for_status()
    collector = next(r for r in t.provider_inventory(RES_A) if r.kind == "collector")
    assert collector.attributes["sessions"] == 1
    t.execute(env.ctx_a, req("telemetry.collection.pause", "p1", COLLECTOR_VM)).raise_for_status()
    t.execute(env.ctx_a, req("telemetry.collection.stop", "x1", COLLECTOR_VM)).raise_for_status()
    assert not any(r.running for r in t.provider_inventory(RES_A))


def test_detach_exports_before_removing_and_leaves_the_vm() -> None:
    env = _env()
    t = env.site.telemetry
    _run(env)
    vms_before = [r for r in env.client.inventory(RES_A) if r.kind == "vm"]
    receipt = t.execute(env.ctx_a, req("telemetry.collector.detach", "d1", COLLECTOR_VM))
    assert receipt.ok and len(receipt.artifacts) == 2
    assert t.provider_inventory(RES_A) == ()
    assert [r for r in env.client.inventory(RES_A) if r.kind == "vm"] == vms_before


def test_cleanup_and_source_remove_keep_evidence_references() -> None:
    env = _env()
    t = env.site.telemetry
    _run(env)
    removed = t.execute(env.ctx_a, req("telemetry.source.remove", "r1", "collector-web"))
    assert removed.ok and [a.kind for a in removed.artifacts] == ["flow"]
    cleanup = t.cleanup(env.ctx_a, "c1")
    assert cleanup.ok and [a.kind for a in cleanup.artifacts] == ["pcap"]
    assert t.provider_inventory(RES_A) == ()


def test_source_requires_owned_node_or_segment() -> None:
    env = _env()
    t = env.site.telemetry
    t.execute(env.ctx_a, req("telemetry.collector.attach", "a", COLLECTOR_VM)).raise_for_status()
    before = _state(env)
    for params in (
        {"collector": COLLECTOR_VM, "kind": "flow"},
        {"collector": COLLECTOR_VM, "kind": "flow", "node": "ghost"},
        {"collector": COLLECTOR_VM, "kind": "flow", "segment": "ghost"},
        {"collector": COLLECTOR_VM, "kind": "bogus", "node": "web"},
        {"collector": "ghost", "kind": "flow", "node": "web"},
    ):
        r = t.execute(env.ctx_a, req("telemetry.source.configure", "k", "s", **params))
        assert r.status is ReceiptStatus.REJECTED, params
    assert _state(env) == before


def test_collector_vm_deleted_blocks_start_but_not_detach() -> None:
    env = _env()
    t = env.site.telemetry
    _run(env)
    env.site.compute.call(env.ctx_a, "compute.workload.delete", "del", target="collector")
    start = t.execute(env.ctx_a, req("telemetry.collection.start", "s", COLLECTOR_VM))
    assert start.status is ReceiptStatus.REJECTED
    assert t.execute(env.ctx_a, req("telemetry.collector.detach", "d", COLLECTOR_VM)).ok


# ------------------------------------------------------- AC3: ownership


def _refused(env: EsxiEnv, target: str, code: str) -> None:
    before = _state(env)
    receipt = env.site.telemetry.execute(
        env.ctx_a, req("telemetry.collector.attach", f"bad.{target}", target)
    )
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error is not None and receipt.error.code == code
    assert receipt.resources_created == ()
    assert _state(env) == before
    assert not [c for c in env.client.calls if c[0].startswith(("vm.reconfigure", "vm.power"))]


def test_attach_to_another_reservations_collector_vm_is_refused() -> None:
    env = _env()
    prep_telemetry(env.site)(env.ctx_b)
    other = next(r for r in env.client.inventory(RES_B) if r.name == COLLECTOR_VM)
    # Reservation A has no VM called this; B's collector exists and must not be reachable.
    env.site.compute.call(env.ctx_a, "compute.workload.delete", "d", target=COLLECTOR_VM)
    _refused(env, COLLECTOR_VM, "outside_context")
    assert other in env.client.inventory(RES_B)
    assert env.site.telemetry.provider_inventory(RES_B) == ()


def test_attach_by_resource_id_of_another_reservations_vm_is_refused() -> None:
    env = _env()
    prep_telemetry(env.site)(env.ctx_b)
    other = next(r for r in env.client.inventory(RES_B) if r.name == COLLECTOR_VM)
    before = _state(env)
    r = env.site.telemetry.execute(
        env.ctx_a,
        req("telemetry.collector.attach", "rid", COLLECTOR_VM).evolve(resource_id=other.id),
    )
    assert r.status is ReceiptStatus.REJECTED
    assert _state(env) == before


def test_attach_to_an_unowned_vm_is_refused() -> None:
    env = _env()
    plant_unowned_vm(env.client, "stray")
    _refused(env, "stray", "outside_context")


def test_attach_to_a_vm_without_the_reservation_annotation_is_refused() -> None:
    env = _env()
    env.client.plant_owned(
        kind="vm",
        name="unannotated",
        reservation_id=RES_A,
        attributes={"template": "evidence-collector"},
    )
    _refused(env, "unannotated", "outside_context")


def test_attach_to_a_non_collector_vm_is_refused() -> None:
    env = _env()
    _refused(env, "web", "not_a_collector_vm")


def test_attach_to_a_template_or_unknown_name_is_refused() -> None:
    env = _env()
    _refused(env, "evidence-collector", "resource_not_found")
    _refused(env, "nothing", "resource_not_found")


def test_detach_refuses_when_the_vm_is_no_longer_ours() -> None:
    env = _env()
    t = env.site.telemetry
    _run(env)
    vm = next(r for r in env.client.inventory(RES_A) if r.name == COLLECTOR_VM)
    env.client._store[vm.id] = vm.evolve(reservation_id=RES_B)
    before = t.provider_inventory()
    r = t.execute(env.ctx_a, req("telemetry.collector.detach", "d", COLLECTOR_VM))
    assert r.status is ReceiptStatus.REJECTED
    assert t.provider_inventory() == before


def test_collector_rows_of_another_reservation_cannot_be_driven() -> None:
    env = _env()
    t = env.site.telemetry
    _run(env)
    r = t.execute(env.ctx_b, req("telemetry.collection.start", "x", COLLECTOR_VM))
    assert r.status is ReceiptStatus.REJECTED
    row = t.provider_inventory(RES_A)[0]
    r = t.execute(
        env.ctx_b, req("telemetry.collector.detach", "y", None).evolve(resource_id=row.id)
    )
    assert r.status is ReceiptStatus.REJECTED
    assert len(t.provider_inventory(RES_A)) == 3


# ------------------------------------------------- AC4: no secrets or config


def test_no_credentials_or_raw_configuration_in_receipts_rows_or_audit() -> None:
    env = _env()
    t = env.site.telemetry
    receipts = [t.execute(env.ctx_a, r) for r in telemetry_scenario(env.ctx_a)]
    receipts.append(t.execute(env.ctx_a, req("telemetry.collection.start", "s", COLLECTOR_VM)))
    receipts.append(t.execute(env.ctx_a, req("telemetry.artifacts.export", "e", COLLECTOR_VM)))
    receipts.append(t.execute(env.ctx_a, req("telemetry.collector.detach", "d", COLLECTOR_VM)))
    _run_again = [t.execute(env.ctx_a, r) for r in telemetry_scenario(env.ctx_a)]
    receipts.extend(_run_again)
    blob = json.dumps(
        {
            "receipts": [r.model_dump(mode="json") for r in receipts],
            "rows": [r.model_dump(mode="json") for r in t.provider_inventory()],
            "audit": [e.model_dump(mode="json") for e in env.audit.events],
        },
        sort_keys=True,
    ).lower()
    for forbidden in ("secret://", "password", "passwd", "token", "private_key", "guest", "exec"):
        assert forbidden not in blob, forbidden


@pytest.mark.parametrize(
    "extra",
    [
        {"filter": "udp port 514 and not host 10.0.0.1"},
        {"filter": {"expression": "port 514; rm -rf /"}},
        {"filter": {"port": "514 and host"}},
        {"correlation": {"note": "free text with spaces"}},
        {"correlation": "raw: config text"},
    ],
)
def test_raw_collector_configuration_text_is_refused(extra: dict[str, Any]) -> None:
    env = _env()
    t = env.site.telemetry
    t.execute(env.ctx_a, req("telemetry.collector.attach", "a", COLLECTOR_VM)).raise_for_status()
    before = _state(env)
    r = t.execute(
        env.ctx_a,
        req(
            "telemetry.source.configure",
            "k",
            "s",
            collector=COLLECTOR_VM,
            kind="syslog",
            node="web",
            **extra,
        ),
    )
    assert r.status is ReceiptStatus.REJECTED
    assert _state(env) == before


def test_command_or_credential_parameters_cannot_be_expressed() -> None:
    with pytest.raises(DomainValidationError):
        req(
            "telemetry.source.configure",
            "k",
            "s",
            collector=COLLECTOR_VM,
            kind="syslog",
            node="web",
            filter={"command": "tcpdump"},
        )
    with pytest.raises(DomainValidationError):
        req(
            "telemetry.source.configure",
            "k",
            "s",
            collector=COLLECTOR_VM,
            kind="syslog",
            node="web",
            correlation={"password": "hunter2"},
        )


def test_stored_rows_hold_only_structured_attributes() -> None:
    env = _env()
    _run(env)
    allowed = {
        "vm",
        "template",
        "collection",
        "sessions",
        "start_calls",
        "request_hash",
        "collector",
        "source_kind",
        "references",
        "node",
        "node_id",
        "segment",
        "segment_id",
        "filter",
        "correlation",
    }
    for row in env.site.telemetry.provider_inventory():
        assert set(row.attributes) <= allowed


# ------------------------------------------- clone source is ownership metadata


def test_fake_clone_records_the_template_on_the_vm_row() -> None:
    env = _env()
    vm = next(r for r in env.client.inventory(RES_A) if r.name == COLLECTOR_VM)
    assert vm.attributes["template"] == "evidence-collector"


def test_template_record_cannot_be_forged_by_reconfigure() -> None:
    from cyberrange.domain import InvariantViolationError

    env = _env()
    web = next(r for r in env.client.inventory(RES_A) if r.name == "web")
    with pytest.raises(InvariantViolationError):
        env.client.reconfigure_vm(web.id, attributes={"template": "evidence-collector"})
    _refused(env, "web", "not_a_collector_vm")


@pytest.mark.parametrize("attrs", [{}, {"template": "evidence-collector-evil"}, {"template": ""}])
def test_vm_with_missing_or_mangled_template_is_not_a_collector(attrs: dict[str, Any]) -> None:
    env = _env()
    env.client.plant_owned(
        kind="vm", name="odd", reservation_id=RES_A, annotation=RES_A, attributes=attrs
    )
    _refused(env, "odd", "not_a_collector_vm")


@pytest.mark.parametrize(
    "template, expected",
    [
        ("evidence-collector", True),
        ("evidence-collector:1.2", True),
        ("evidence-collector:", False),
        ("evidence-collector:1.2\n", False),
        ("evidence-collector:bad version", False),
        ("evidence-collector:1:2", False),
    ],
)
def test_collector_template_version_must_be_a_plain_identifier(
    template: str, expected: bool
) -> None:
    from cyberrange.providers.esxi.telemetry import is_collector_template

    assert is_collector_template(template) is expected
