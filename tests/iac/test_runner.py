"""Runner behaviour on the simulated engine: apply/destroy, idempotency, refusals, secrets,
time-outs (acceptance criteria 2, 3, 4, 5 and 7)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import ProbeTarget
from cyberrange.adapters.connection import ConnectionRef
from cyberrange.catalog import InMemoryDefinitionStore
from cyberrange.domain import (
    DefinitionStatus,
    IdempotencyConflictError,
    NodeDefinitionPin,
    SecretRef,
)
from cyberrange.iac import (
    CancelToken,
    DefinitionRefusedError,
    EngineFailure,
    EngineTimeout,
    EngineUnavailableError,
    IacConnectionError,
    IacStatus,
    SimFaultMode,
    StateKey,
)
from cyberrange.iac.testing import (
    MARKER,
    OTHER_TENANT,
    SIM_BODY,
    TENANT,
    IacEnv,
    make_env,
)

TWO_RESOURCES = (
    b"engine: simulated\nnode_kind: vm\n"
    b"creates:\n- resource: vm\n- resource: disk\n  kind: disk\n- resource: nic\n  kind: nic\n"
    b"outputs:\n- console_reference\n- credential_reference\n- management_address\n"
)


@pytest.fixture
def env(tmp_path: Path) -> IacEnv:
    return make_env(workdir_root=tmp_path / "work")


def workdirs(env: IacEnv) -> list[Path]:
    root = env.workdir_root
    assert root is not None
    return sorted(root.iterdir()) if root.exists() else []


def owned(env: IacEnv, **kw: Any) -> list[Any]:
    return list(env.infra.inventory(owned_only=True, **kw))


# ------------------------------------------------------------------ AC2: apply / destroy


def test_apply_then_destroy_leaves_inventory_and_state_empty(env: IacEnv) -> None:
    record = env.publish()
    binding = env.binding(record, "web")
    receipt = env.runner.apply(env.request(binding, "a1"))
    assert receipt.status is IacStatus.SUCCEEDED
    assert [r.kind for r in receipt.existing] == ["vm"]
    assert set(receipt.outputs) == {
        "console_reference",
        "credential_reference",
        "management_address",
    }
    assert len(owned(env, instance="res_000001")) == 1
    key = StateKey(TENANT, "res_000001", "web")
    assert env.states.get(key) is not None and env.states.keys(TENANT) == (key,)

    gone = env.runner.destroy(env.request(binding, "d1"))
    assert gone.status is IacStatus.SUCCEEDED
    assert [r.id for r in gone.removed] == [r.id for r in receipt.existing]
    assert owned(env) == []
    assert env.states.get(key) is None and env.states.keys(TENANT) == ()
    assert workdirs(env) == []


def test_destroy_never_touches_another_instance_tenant_or_unowned(env: IacEnv) -> None:
    record = env.publish()
    other_record = env.publish(
        author=__import__("cyberrange.iac.testing", fromlist=["x"]).OTHER_AUTHOR,
        approver=__import__("cyberrange.iac.testing", fromlist=["x"]).OTHER_APPROVER,
    )
    binding = env.binding(record, "web")
    site_vm = env.infra.plant(kind="vm", name="site-vm", running=True)
    env.runner.apply(env.request(binding, "a1", instance="res_000001"))
    env.runner.apply(env.request(binding, "a2", instance="res_000002"))
    env.runner.apply(
        env.request(
            env.binding(other_record, "web"), "a3", tenant=OTHER_TENANT, instance="res_000001"
        )
    )
    before = {r.id for r in owned(env)}
    assert len(before) == 3

    env.runner.destroy(env.request(binding, "d1", instance="res_000001"))
    left = owned(env)
    assert {r.owner.tenant for r in left} == {TENANT, OTHER_TENANT}
    assert {(r.owner.tenant, r.owner.instance) for r in left} == {
        (TENANT, "res_000002"),
        (OTHER_TENANT, "res_000001"),
    }
    assert env.infra.get(site_vm.id) is not None
    assert env.states.keys(TENANT) == (StateKey(TENANT, "res_000002", "web"),)


def test_provider_refuses_to_remove_another_owners_resource(env: IacEnv) -> None:
    from cyberrange.domain import InvariantViolationError

    record = env.publish()
    env.runner.apply(env.request(env.binding(record, "web"), "a1", instance="res_000001"))
    row = owned(env)[0]
    with pytest.raises(InvariantViolationError):
        env.infra.remove(StateKey(TENANT, "res_000002", "web"), row.id)
    assert env.infra.get(row.id) is not None


def test_destroy_with_no_recorded_state_is_a_reported_noop(env: IacEnv) -> None:
    record = env.publish()
    receipt = env.runner.destroy(env.request(env.binding(record, "web"), "d1"))
    assert receipt.status is IacStatus.NOOP and receipt.ok
    assert receipt.removed == () and receipt.existing == ()
    assert env.engine.runs == [] and workdirs(env) == []
    assert "iac.destroy" in env.audit.actions()


# ------------------------------------------------------------------ AC3: idempotency, partial


def test_repeated_apply_with_the_same_key_returns_the_same_receipt(env: IacEnv) -> None:
    record = env.publish()
    request = env.request(env.binding(record, "web"), "a1")
    first = env.runner.apply(request)
    snapshot = env.infra.snapshot() if hasattr(env.infra, "snapshot") else env.infra.inventory()
    again = env.runner.apply(request)
    assert again == first
    assert len(env.engine.runs) == 1
    assert env.infra.inventory() == tuple(snapshot)
    assert len(owned(env)) == 1


def test_same_key_with_a_different_request_is_a_conflict(env: IacEnv) -> None:
    record = env.publish()
    env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    other = env.binding(record, "web", parameters={"hostname": "other"})
    with pytest.raises(IdempotencyConflictError):
        env.runner.apply(env.request(other, "a1"))
    assert len(env.engine.runs) == 1


def test_partial_failure_is_a_structured_receipt_with_a_truthful_list(env: IacEnv) -> None:
    record = env.publish(body=TWO_RESOURCES)
    request = env.request(env.binding(record, "web"), "a1")
    env.infra.inject(SimFaultMode.PARTIAL, operation="apply", after=2)
    receipt = env.runner.apply(request)
    assert receipt.status is IacStatus.FAILED and not receipt.ok
    assert receipt.error is not None and receipt.error.code == "partial_apply"
    assert receipt.error.retryable
    existing = {r.id for r in receipt.existing}
    assert len(existing) == 2
    assert existing == {r.id for r in owned(env)}  # the receipt is the provider's truth
    assert env.states.get(StateKey(TENANT, "res_000001", "web")) is not None

    retry = env.runner.apply(request)  # same key: completes, never duplicates
    assert retry.status is IacStatus.SUCCEEDED
    assert len(owned(env)) == 3
    assert existing <= {r.id for r in retry.existing}
    assert workdirs(env) == []


def test_a_failure_before_any_change_leaves_nothing(env: IacEnv) -> None:
    record = env.publish()
    env.infra.inject(SimFaultMode.FAIL, operation="apply")
    receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert receipt.status is IacStatus.FAILED and receipt.existing == ()
    assert owned(env) == [] and env.states.keys(TENANT) == ()


def test_destroy_failing_part_way_keeps_the_rest_in_state(env: IacEnv) -> None:
    record = env.publish(body=TWO_RESOURCES)
    binding = env.binding(record, "web")
    env.runner.apply(env.request(binding, "a1"))
    env.infra.inject(SimFaultMode.FAIL_DESTROY, after=1)
    receipt = env.runner.destroy(env.request(binding, "d1"))
    assert receipt.status is IacStatus.FAILED
    assert len(receipt.existing) == 2 and len(owned(env)) == 2
    assert {r.id for r in receipt.existing} == {r.id for r in owned(env)}
    retry = env.runner.destroy(env.request(binding, "d1"))  # same key finishes the job
    assert retry.status is IacStatus.SUCCEEDED and owned(env) == []


def test_reapply_with_changed_declaration_removes_only_what_state_owned(env: IacEnv) -> None:
    record = env.publish(body=TWO_RESOURCES)
    binding = env.binding(record, "web")
    env.runner.apply(env.request(binding, "a1"))
    env.infra.plant(kind="vm", name="web-disk", running=False)  # unowned namesake
    smaller = env.publish(version="1.1.0")
    receipt = env.runner.apply(env.request(env.binding(smaller, "web"), "a2"))
    assert receipt.status is IacStatus.SUCCEEDED and len(receipt.existing) == 1
    assert len(owned(env)) == 1
    assert any(r.owner is None and r.name == "web-disk" for r in env.infra.inventory())


# ------------------------------------------------------------------ AC4: refusals


def assert_nothing_happened(env: IacEnv) -> None:
    assert env.engine.runs == []
    assert env.infra.inventory() == ()
    assert env.states.keys(TENANT) == ()
    assert workdirs(env) == []


def test_unapproved_definition_is_refused_before_any_side_effect(env: IacEnv) -> None:
    draft = env.publish(approve_it=False)
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(env.binding(draft, "web"), "a1"))
    assert exc.value.code == "definition_unapproved"
    assert_nothing_happened(env)
    assert any(e.outcome.value == "denied" for e in env.audit.events if e.action == "iac.apply")


def test_in_review_definition_is_refused(env: IacEnv) -> None:
    record = env.publish(approve_it=False)
    env.registry.submit(__import__("cyberrange.iac.testing", fromlist=["x"]).AUTHOR, record.id)
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert exc.value.code == "definition_unapproved"
    assert_nothing_happened(env)


def test_deprecated_definition_is_refused_for_apply_but_still_destroys(env: IacEnv) -> None:
    from cyberrange.iac.testing import AUTHOR

    record = env.publish()
    binding = env.binding(record, "web")
    env.runner.apply(env.request(binding, "a1"))
    env.registry.deprecate(AUTHOR, record.id, reason="superseded")
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(binding, "a2", instance="res_000002"))
    assert exc.value.code == "definition_deprecated"
    assert len(owned(env)) == 1  # nothing new
    gone = env.runner.destroy(env.request(binding, "d1"))  # an existing instance is not stranded
    assert gone.status is IacStatus.SUCCEEDED and owned(env) == []


def test_unknown_definition_is_refused(env: IacEnv) -> None:
    record = env.publish()
    binding = env.binding(record, "web")
    ghost = NodeDefinitionPin(id="ghost", version="1.0.0", digest=record.manifest.digest)
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(binding.evolve(definition=ghost), "a1"))
    assert exc.value.code == "definition_unknown"


def test_digest_mismatch_is_refused(env: IacEnv) -> None:
    record = env.publish()
    binding = env.binding(record, "web")
    wrong = NodeDefinitionPin(
        id=record.definition_id, version=record.version, digest="sha256:" + "0" * 64
    )
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(binding.evolve(definition=wrong), "a1"))
    assert exc.value.code == "definition_digest_mismatch"
    assert_nothing_happened(env)


def test_a_changed_stored_file_is_refused(env: IacEnv) -> None:
    record = env.publish()
    store = env.store
    assert isinstance(store, InMemoryDefinitionStore)
    entry = next(f for f in record.files if f.path.endswith(".sim.yaml"))
    store._blobs.tamper(entry.digest, b"engine: simulated\ncreates:\n- resource: evil\n")  # type: ignore[attr-defined]
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert exc.value.code == "definition_files_changed"
    assert_nothing_happened(env)


def test_a_file_changed_on_disk_after_verification_is_refused(
    env: IacEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cyberrange.iac.runner import IacRunner

    original = IacRunner._materialise

    def tamper(workdir: Path, package: Any) -> dict[str, str]:
        expected = original(workdir, package)
        (workdir / "iac" / "main.sim.yaml").write_bytes(
            b"engine: simulated\ncreates:\n- resource: x\n"
        )
        return expected

    monkeypatch.setattr(IacRunner, "_materialise", staticmethod(tamper))
    record = env.publish()
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert exc.value.code == "definition_files_changed"
    assert_nothing_happened(env)


def test_plan_that_disagrees_with_the_definition_is_refused(env: IacEnv) -> None:
    record = env.publish()
    binding = env.binding(record, "web")
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(binding.evolve(entry_point="iac/other.sim.yaml"), "a1"))
    assert exc.value.code == "definition_binding_mismatch"
    assert_nothing_happened(env)


def test_another_tenants_private_definition_is_unknown(env: IacEnv) -> None:
    from cyberrange.iac.testing import OTHER_APPROVER, OTHER_AUTHOR

    record = env.publish(author=OTHER_AUTHOR, approver=OTHER_APPROVER)
    with pytest.raises(DefinitionRefusedError) as exc:
        env.runner.apply(env.request(env.binding(record, "web"), "a1", tenant=TENANT))
    assert exc.value.code == "definition_unknown"
    assert_nothing_happened(env)


def test_unconfigured_engine_is_refused_without_fallback(env: IacEnv) -> None:
    body = SIM_BODY
    record = env.publish(body=body, engine={"name": "opentofu", "entry_point": "iac/main.sim.yaml"})
    with pytest.raises(EngineUnavailableError) as exc:
        env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert exc.value.code == "engine_unavailable"
    assert_nothing_happened(env)


# ------------------------------------------------------------------ AC5: secrets


def connection(secret: str = MARKER, *, kind: str = "simulated") -> ProbeTarget:
    return ProbeTarget(
        ref=ConnectionRef(connection_id="con_000001", connection_type=kind),
        endpoint="mock.invalid",
        settings={"username": "svc"},
        credential=lambda: secret,
    )


def everything(env: IacEnv, *receipts: Any) -> str:
    parts = [r.to_json() for r in receipts]
    parts += [e.to_json() for e in env.audit.events]
    parts += list(env.logs.lines())
    parts += [
        repr(env.states.keys(TENANT)),
        repr(env.runner.recorded(StateKey(TENANT, "res_000001", "web"))),
    ]
    parts += [repr(r) for r in env.infra.inventory()]
    parts += [json.dumps(r.to_dict()) for r in ()]
    return "\n".join(parts)


def test_marker_secret_appears_nowhere_on_success(env: IacEnv) -> None:
    record = env.publish()
    binding = env.binding(record, "web")
    applied = env.runner.apply(env.request(binding, "a1"), connection=connection())
    destroyed = env.runner.destroy(env.request(binding, "d1"), connection=connection())
    assert MARKER not in everything(env, applied, destroyed)


class LeakyEngine:
    """An engine that prints and raises the credential: the runner must redact all of it."""

    name = "leaky"
    live = False
    connection_types = frozenset({"simulated"})

    def environment_for(self, connection: Any, credential: str | None) -> dict[str, str]:
        self.credential = credential
        return {}

    def inspect(self, state: bytes) -> tuple[Any, ...]:
        return ()

    def plan(self, job: Any) -> tuple[Any, ...]:
        job.on_line(f"connecting with {self.credential}")
        return ()

    def apply(self, job: Any) -> Any:
        job.on_line(f"login {self.credential} ok")
        raise EngineFailure(f"provider said: bad token {self.credential}", code="engine_error")

    def destroy(self, job: Any) -> Any:
        raise AssertionError("not used")


def test_marker_secret_is_redacted_from_logs_and_errors_on_failure(tmp_path: Path) -> None:
    env = make_env(workdir_root=tmp_path / "w", engines={"leaky": LeakyEngine()})
    record = env.publish(engine={"name": "leaky", "entry_point": "iac/main.sim.yaml"})
    receipt = env.runner.apply(
        env.request(env.binding(record, "web"), "a1"), connection=connection()
    )
    assert receipt.status is IacStatus.FAILED
    assert receipt.error is not None and "[redacted]" in receipt.error.message
    assert MARKER not in everything(env, receipt)
    assert any("[redacted]" in line for line in env.logs.lines())


def test_unresolvable_credential_names_no_value(env: IacEnv) -> None:
    from cyberrange.connections.errors import SecretUnresolvedError

    def boom() -> str:
        raise SecretUnresolvedError("no", code="secret_unresolved", details={"ref": "secret://x"})

    target = connection()
    target.credential = boom
    record = env.publish()
    with pytest.raises(IacConnectionError) as exc:
        env.runner.apply(env.request(env.binding(record, "web"), "a1"), connection=target)
    assert exc.value.code == "credential_unresolved"
    assert_nothing_happened(env)


def test_a_connection_of_a_foreign_type_is_refused(env: IacEnv) -> None:
    record = env.publish()
    with pytest.raises(IacConnectionError) as exc:
        env.runner.apply(
            env.request(env.binding(record, "web"), "a1"), connection=connection(kind="vcenter")
        )
    assert exc.value.code == "connection_type_not_allowed"
    assert_nothing_happened(env)


def test_credential_outputs_are_references_only(env: IacEnv) -> None:
    record = env.publish()
    receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    ref = receipt.outputs["credential_reference"]
    SecretRef(ref=ref)  # parses as an opaque secret:// reference
    assert str(ref).startswith("secret://")


# ------------------------------------------------------------------ AC7: time-outs


def test_a_run_exceeding_its_timeout_is_cancelled_reported_and_compensated(env: IacEnv) -> None:
    slow = SIM_BODY.replace(b"node_kind: vm\n", b"node_kind: vm\nduration_seconds: 9999\n")
    record = env.publish(body=slow)
    receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1", timeout_seconds=60))
    assert receipt.status is IacStatus.TIMED_OUT and not receipt.ok
    assert receipt.error is not None and receipt.error.code == "engine_timeout"
    assert receipt.compensation == "destroyed" and receipt.existing == ()
    assert owned(env) == []  # compensated: what the run created is gone
    assert env.states.get(StateKey(TENANT, "res_000001", "web")) is None
    assert workdirs(env) == []  # working directory removed
    assert [op for op, _k, _i in env.engine.runs] == ["apply", "destroy"]


def test_a_hang_with_a_failing_compensation_reports_what_remains(env: IacEnv) -> None:
    record = env.publish(body=TWO_RESOURCES)
    env.infra.inject(SimFaultMode.HANG, operation="apply")
    env.infra.inject(SimFaultMode.FAIL_DESTROY, after=1)
    receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert receipt.status is IacStatus.TIMED_OUT and receipt.compensation == "failed"
    assert {r.id for r in receipt.existing} == {r.id for r in owned(env)} and len(owned(env)) == 2
    assert workdirs(env) == []
    retry = env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert retry.status is IacStatus.SUCCEEDED and len(owned(env)) == 3


def test_cancellation_is_compensated_like_a_timeout(env: IacEnv) -> None:
    record = env.publish(body=TWO_RESOURCES)
    token = CancelToken()
    token.cancel()
    receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1"), cancel=token)
    assert receipt.status is IacStatus.FAILED
    assert receipt.error is not None and receipt.error.code == "engine_cancelled"
    assert receipt.compensation == "destroyed" and owned(env) == []
    assert workdirs(env) == []


def test_engine_timeout_type_is_an_engine_failure() -> None:
    assert issubclass(EngineTimeout, EngineFailure)


# ------------------------------------------------------------------ limits


def test_concurrency_cap_refuses_without_side_effects(tmp_path: Path) -> None:
    from cyberrange.iac import IacCapacityError

    env = make_env(workdir_root=tmp_path / "w", max_concurrent=1)
    record = env.publish()
    assert env.runner._slots.acquire(blocking=False)
    with pytest.raises(IacCapacityError):
        env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    assert env.engine.runs == [] and env.infra.inventory() == ()


def test_each_receipt_is_audited_with_the_correlation_id(env: IacEnv) -> None:
    record = env.publish()
    receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1"))
    event = next(e for e in env.audit.events if e.action == "iac.apply")
    assert event.subject_id == receipt.id and event.correlation_id == "cor_000001"
    assert event.tenant == TENANT
    assert event.details["idempotency_key"] == "a1"


def test_runs_are_deterministic(tmp_path: Path) -> None:
    def run() -> str:
        env = make_env(workdir_root=tmp_path / "w")
        record = env.publish()
        receipt = env.runner.apply(env.request(env.binding(record, "web"), "a1"))
        return receipt.to_json()

    assert run() == run()


def test_status_values_cover_the_receipt_contract() -> None:
    assert {s.value for s in IacStatus} == {"succeeded", "noop", "failed", "timed_out"}
    assert DefinitionStatus.APPROVED.value == "approved"
