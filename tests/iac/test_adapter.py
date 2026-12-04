"""The runner as a T06 compute adapter: bindings, delete and cleanup from state only, the
connection reference, secrets and declared error codes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import ConnectionRef, ProbeTarget, ReceiptStatus
from cyberrange.adapters.testing import make_context, req
from cyberrange.iac import IacComputeAdapter, SimulatedEngine, iac_manifest
from cyberrange.iac.testing import MARKER, IacEnv, make_env


@pytest.fixture
def env(tmp_path: Path) -> IacEnv:
    env = make_env(workdir_root=tmp_path / "work")
    record = env.publish()
    env.bindings.register(env.binding(record, "web"))
    return env


def test_create_applies_the_bound_definition_and_lists_what_exists(env: IacEnv) -> None:
    receipt = env.adapter.execute(env.ctx_a, req("compute.vm.clone", "k1", "web", template="t"))
    assert receipt.ok, receipt.error
    assert [r.name for r in receipt.resources_created] == ["web"]
    assert receipt.outputs["engine"] == "simulated"
    assert {r.id for r in receipt.resources_created} == {
        r.id for r in env.adapter.provider_inventory("res_000001")
    }


def test_a_node_without_a_binding_is_refused_and_nothing_is_created(env: IacEnv) -> None:
    receipt = env.adapter.execute(env.ctx_a, req("compute.vm.create", "k1", "ghost", image="x"))
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == "definition_binding_missing"
    assert env.infra.inventory() == () and env.engine.runs == []


def test_unapproved_definition_is_a_rejected_receipt_with_the_reason(env: IacEnv) -> None:
    draft = env.publish(approve_it=False, id="acme-draft")
    env.bindings.register(env.binding(draft, "wip"))
    receipt = env.adapter.execute(env.ctx_a, req("compute.vm.create", "k1", "wip", image="x"))
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == "definition_unapproved"
    assert env.infra.inventory() == ()


def test_delete_destroys_from_that_reservations_state_only(env: IacEnv) -> None:
    env.adapter.execute(env.ctx_a, req("compute.vm.create", "a", "web", image="x"))
    env.adapter.execute(env.ctx_b, req("compute.vm.create", "b", "web", image="x"))
    receipt = env.adapter.execute(env.ctx_a, req("compute.workload.delete", "d", "web"))
    assert receipt.ok and len(receipt.resources_released) == 1
    left = env.adapter.provider_inventory()
    assert [r.reservation_id for r in left] == ["res_000002"]
    again = env.adapter.execute(env.ctx_a, req("compute.workload.delete", "d2", "web"))
    assert again.ok and again.outputs.get("already_absent") is True


def test_cleanup_removes_only_the_reservation_and_reports_it(env: IacEnv) -> None:
    site = env.infra.plant(kind="vm", name="site", running=True)
    env.adapter.execute(env.ctx_a, req("compute.vm.create", "a", "web", image="x"))
    env.adapter.execute(env.ctx_b, req("compute.vm.create", "b", "web", image="x"))
    receipt = env.adapter.cleanup(env.ctx_a, "c1")
    assert receipt.ok and len(receipt.resources_released) == 1
    assert [r.reservation_id for r in env.adapter.provider_inventory() if r.reservation_id] == [
        "res_000002"
    ]
    assert env.infra.get(site.id) is not None
    assert env.states.keys("tenant-a") == (
        __import__("cyberrange.iac", fromlist=["StateKey"]).StateKey(
            "tenant-a", "res_000002", "web"
        ),
    )


def test_cleanup_of_a_node_with_no_binding_is_refused_not_guessed(env: IacEnv) -> None:
    env.adapter.execute(env.ctx_a, req("compute.vm.create", "a", "web", image="x"))
    env.bindings._by_reservation.clear()
    receipt = env.adapter.cleanup(env.ctx_a, "c1")
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == "definition_binding_missing"
    assert len(env.adapter.provider_inventory("res_000001")) == 1  # nothing destroyed blindly


def test_stop_halts_running_workloads_and_removes_nothing(env: IacEnv) -> None:
    env.adapter.execute(env.ctx_a, req("compute.vm.create", "a", "web", image="x"))
    assert env.adapter.execute(env.ctx_a, req("compute.workload.power_on", "p", "web")).ok
    assert any(r.running for r in env.adapter.provider_inventory("res_000001"))
    receipt = env.adapter.stop(env.ctx_a, "s1")
    assert receipt.ok
    assert not any(r.running for r in env.adapter.provider_inventory("res_000001"))
    assert len(env.adapter.provider_inventory("res_000001")) == 1


def test_operations_on_machines_are_refused_without_the_simulated_infrastructure(
    env: IacEnv,
) -> None:
    live_like = IacComputeAdapter(
        runner=env.runner,
        bindings=env.bindings,
        manifest=env.adapter.manifest,
        site="lab-1",
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        inventory=lambda _r: (),
    )
    receipt = live_like.execute(env.ctx_a, req("compute.workload.power_on", "p", "web"))
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == "unsupported_operation"


class CapturingEngine(SimulatedEngine):
    def __init__(self, infra: Any) -> None:
        super().__init__(infra)
        self.credentials: list[str | None] = []

    def environment_for(self, connection: Any, credential: str | None) -> dict[str, str]:
        self.credentials.append(credential)
        return {}


def test_the_connection_reference_is_resolved_and_the_credential_never_leaks(
    tmp_path: Path,
) -> None:
    env = make_env(workdir_root=tmp_path / "w")
    capture = CapturingEngine(env.infra)
    env.runner._engines["simulated"] = capture
    record = env.publish()
    env.bindings.register(env.binding(record, "web"))
    seen: list[tuple[str, str, bool]] = []

    def resolve(ref: ConnectionRef, tenant: str, new_launch: bool) -> ProbeTarget:
        seen.append((ref.connection_id, tenant, new_launch))
        return ProbeTarget(ref=ref, endpoint="mock.invalid", settings={}, credential=lambda: MARKER)

    adapter = IacComputeAdapter(
        runner=env.runner,
        bindings=env.bindings,
        manifest=env.adapter.manifest,
        site="lab-1",
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        infrastructure=env.infra,
        targets=resolve,
    )
    ref = ConnectionRef(connection_id="con_000001", connection_type="simulated")
    ctx = make_context(env.clock, "res_000001", "cor_000001", connections={"simulated": ref})
    created = adapter.execute(ctx, req("compute.vm.create", "a", "web", image="x"))
    deleted = adapter.execute(ctx, req("compute.workload.delete", "d", "web"))
    assert created.ok and deleted.ok
    assert seen == [("con_000001", "tenant-a", True), ("con_000001", "tenant-a", False)]
    assert capture.credentials == [MARKER, MARKER]
    haystack = "\n".join(
        [
            created.to_json(),
            deleted.to_json(),
            *(e.to_json() for e in env.audit.events),
            *env.logs.lines(),
        ]
    )
    assert MARKER not in haystack


def test_a_live_manifest_declares_its_connection_type() -> None:
    from cyberrange.adapters.connection_types import CONTAINER_HOST, VCENTER

    for requirement in (VCENTER, CONTAINER_HOST):
        manifest = iac_manifest(connection=requirement)
        assert manifest.connection is not None and manifest.connection.required
    assert iac_manifest().connection is not None and not iac_manifest().connection.required


def test_adapter_error_codes_are_declared_in_the_manifest(env: IacEnv) -> None:
    from cyberrange.iac import IAC_ERROR_CODES

    manifest = env.adapter.manifest
    assert all(manifest.declares_error(code) for code in IAC_ERROR_CODES)
