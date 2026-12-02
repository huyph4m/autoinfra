"""AC6: a WorkloadContext with a raw secret instead of a reference is rejected; contexts
are short-lived, scoped, and enforced on every call."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.adapters import ErrorCode, ReceiptStatus, WorkloadContext
from cyberrange.adapters.mock import MockComputeAdapter, mock_manifest
from cyberrange.adapters.testing import Env, approve, make_context, req
from cyberrange.domain import AdapterFamily, DomainValidationError, SecretRef

RAW = "hunter2-not-a-reference"


def test_credential_must_be_a_reference(env: Env) -> None:
    ctx = make_context(env.clock, credentials={"vcenter": "secret://lab-1/vc/svc"})
    assert ctx.credentials["vcenter"] == SecretRef(ref="secret://lab-1/vc/svc")
    with pytest.raises(DomainValidationError) as exc:
        make_context(env.clock, credentials={"vcenter": RAW})
    assert RAW not in str(exc.value) and RAW not in repr(exc.value.details)
    with pytest.raises(DomainValidationError):
        make_context(env.clock, credentials={"vcenter": {"ref": RAW}})


@pytest.mark.parametrize(
    "attributes",
    [
        {"vcenter_password": RAW},
        {"note": "-----BEGIN RSA PRIVATE KEY-----"},
        {"endpoint": "https://admin:pw@vc.example"},
        {"api_token": "abc"},
        {"startup_script": "systemctl reboot"},
    ],
)
def test_attributes_cannot_smuggle_secrets_or_commands(env: Env, attributes) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(DomainValidationError):
        make_context(env.clock, attributes=attributes)


def test_request_parameters_cannot_carry_secrets(env: Env) -> None:
    with pytest.raises(DomainValidationError):
        env.site.compute.call(
            env.ctx_a,
            "compute.vm.clone",
            "k",
            target="w",
            template="t",
            labels={"admin_password": RAW},
        )
    assert env.provider.inventory() == env.provider.inventory(kinds=("device",))


def test_context_is_short_lived_and_well_formed(env: Env) -> None:
    with pytest.raises(DomainValidationError):
        make_context(env.clock, hours=25)
    with pytest.raises(DomainValidationError):
        make_context(env.clock, hours=-1)
    with pytest.raises(DomainValidationError):
        make_context(env.clock, reservation_id="not-a-reservation")
    with pytest.raises(DomainValidationError):
        make_context(env.clock, families=[])
    with pytest.raises(DomainValidationError):
        make_context(env.clock, unexpected="x")


def test_expired_context_is_refused(env: Env) -> None:
    env.clock.advance(delta=timedelta(hours=4))
    receipt = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "w", template="t"))
    assert receipt.status is ReceiptStatus.REJECTED
    assert receipt.error_code == ErrorCode.CONTEXT_EXPIRED
    assert receipt.resources_created == ()
    assert env.audit.find(subject_id=receipt.id)[0].outcome.value == "denied"


def test_family_and_adapter_scope(env: Env) -> None:
    only_network = make_context(env.clock, families=[AdapterFamily.NETWORK])
    r = env.site.compute.execute(only_network, req("compute.vm.clone", "k", "w", template="t"))
    assert r.error_code == ErrorCode.CONTEXT_SCOPE_DENIED
    named = make_context(env.clock, adapters=["mock-compute"])
    assert env.site.compute.execute(named, req("compute.vm.clone", "k", "w", template="t")).ok


def test_required_credential_references(env: Env) -> None:
    manifest = mock_manifest(AdapterFamily.COMPUTE)
    policy = manifest.policy.evolve(secret_references=("provider_api",))
    manifest = approve(manifest.evolve(policy=policy).sealed(), env.clock, env.ids)
    adapter = MockComputeAdapter(
        provider=env.provider, manifest=manifest, clock=env.clock, ids=env.ids, audit=env.audit
    )
    without = make_context(env.clock, credentials={})
    r = adapter.execute(without, req("compute.vm.clone", "k", "w", template="t"))
    assert r.error_code == ErrorCode.CREDENTIAL_REF_MISSING
    assert adapter.execute(env.ctx_a, req("compute.vm.clone", "k", "w", template="t")).ok


def test_resource_id_of_another_reservation_is_refused(env: Env) -> None:
    created = env.site.compute.execute(env.ctx_b, req("compute.vm.clone", "k", "w", template="t"))
    vm_id = created.resources_created[0].id
    before = env.provider.snapshot()
    for op in ("compute.workload.power_on", "compute.workload.delete"):
        r = env.site.compute.call(env.ctx_a, op, f"x.{op}", resource_id=vm_id)
        assert r.status is ReceiptStatus.REJECTED
        assert r.error_code == ErrorCode.OUTSIDE_CONTEXT
    by_name = env.site.compute.delete(env.ctx_a, "byname", "w")
    assert by_name.ok and by_name.resources_released == ()
    assert env.provider.snapshot() == before


def test_receipt_cannot_name_foreign_resources(env: Env) -> None:
    created = env.site.compute.execute(env.ctx_a, req("compute.vm.clone", "k", "w", template="t"))
    with pytest.raises(DomainValidationError):
        created.evolve(reservation_id="res_999999")


def test_context_type(env: Env) -> None:
    assert isinstance(env.ctx_a, WorkloadContext)
    assert env.ctx_a.is_valid_at(env.clock.now())
    assert not env.ctx_a.is_valid_at(env.ctx_a.expires_at)


@pytest.mark.parametrize(
    "field",
    [
        {"resource_id": "https://u:p@h"},
        {"idempotency_key": "ghp_" + "a" * 36},
        {"target": "https://u:p@h"},
    ],
)
def test_request_identifiers_cannot_carry_secrets(field) -> None:  # type: ignore[no-untyped-def]
    from cyberrange.adapters import AdapterRequest

    data = {"operation": "compute.workload.delete", "idempotency_key": "k", **field}
    with pytest.raises(DomainValidationError):
        AdapterRequest.parse(data)
