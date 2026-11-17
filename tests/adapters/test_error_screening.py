"""Finding 4: execute screens error text, details and outputs for secrets and never
raises after a side effect (the receipt still lists what was created, and is audited)."""

from __future__ import annotations

import pytest

from cyberrange.adapters import (
    AdapterFailedError,
    ArtifactRef,
    ErrorCode,
    ErrorInfo,
    ReceiptStatus,
)
from cyberrange.adapters.contract import Call
from cyberrange.adapters.mock import MockComputeAdapter
from cyberrange.adapters.testing import Env
from cyberrange.domain import MAX_SAFE_INTEGER, DomainValidationError

VSPHERE_MESSAGE = (
    "vSphere said: login failed for administrator@vsphere.local:Passw0rd@vc.lab password=hunter2"
)


class Chatty(MockComputeAdapter):
    """Creates the VM, then misbehaves in a way chosen by the target name."""

    def do_compute_vm_create(self, call: Call) -> None:
        super().do_compute_vm_create(call)
        mode = call.target
        if mode == "msg":
            raise AdapterFailedError(VSPHERE_MESSAGE, operator_action=VSPHERE_MESSAGE)
        if mode == "details":
            raise AdapterFailedError("boom", details={"password": "hunter2", "host": "vc"})
        if mode == "outputs":
            call.outputs["console_command"] = "ssh root@x"
        if mode == "outvalue":
            call.outputs["endpoint"] = "https://admin:pw@vc.lab"
        if mode == "artifact":
            call.artifacts.append(
                ArtifactRef.model_construct(  # bypass validation, as a careless adapter might
                    name="dump",
                    kind="pcap",
                    content_hash="sha256:" + "0" * 64,
                    size_bytes=1,
                    locator="https://u:p@host/x",
                    source=None,
                )
            )
        if mode == "artifact_built":
            call.artifacts.append(
                ArtifactRef(
                    name="dump",
                    kind="pcap",
                    content_hash="sha256:" + "0" * 64,
                    size_bytes=1,
                    locator="https://u:p@host/x",
                )
            )
        if mode == "unparseable":
            call.outputs["huge"] = MAX_SAFE_INTEGER * 4


def _adapter(env: Env) -> Chatty:
    return Chatty(
        provider=env.provider,
        manifest=env.site.compute.manifest,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
    )


def _create(env: Env, adapter: Chatty, target: str):  # type: ignore[no-untyped-def]
    return adapter.call(env.ctx_a, "compute.vm.create", f"k.{target}", target=target, image="i")


def _assert_truthful(env: Env, receipt, target: str) -> None:  # type: ignore[no-untyped-def]
    vm = env.provider.by_name(env.ctx_a.reservation_id, target, ("vm",))
    assert vm is not None
    assert [r.id for r in receipt.resources_created] == [vm.id]
    events = env.audit.find(subject_id=receipt.id)
    assert len(events) == 1 and events[0].details["error_code"] == receipt.error_code
    assert "hunter2" not in receipt.to_json() and "Passw0rd" not in receipt.to_json()
    assert "hunter2" not in events[0].to_json()


def test_secret_in_error_message_is_redacted(env: Env) -> None:
    receipt = _create(env, _adapter(env), "msg")
    assert receipt.status is ReceiptStatus.FAILED
    assert receipt.error is not None
    assert receipt.error.code == ErrorCode.PROVIDER_ERROR
    assert receipt.error.details["message_redacted"] is True
    _assert_truthful(env, receipt, "msg")


def test_secret_in_error_details_is_dropped(env: Env) -> None:
    receipt = _create(env, _adapter(env), "details")
    assert receipt.status is ReceiptStatus.FAILED
    assert receipt.error is not None
    assert dict(receipt.error.details) == {"redacted_entries": 1}
    _assert_truthful(env, receipt, "details")


@pytest.mark.parametrize(
    "target", ["outputs", "outvalue", "unparseable", "artifact", "artifact_built"]
)
def test_bad_outputs_fail_closed_but_report_resources(env: Env, target: str) -> None:
    adapter = _adapter(env)
    receipt = _create(env, adapter, target)
    assert receipt.status is ReceiptStatus.FAILED
    assert receipt.error_code == ErrorCode.ADAPTER_INTERNAL_ERROR
    assert dict(receipt.outputs) == {}
    assert receipt.artifacts == ()
    _assert_truthful(env, receipt, target)
    # Not cached: the failure is not a completed operation.
    assert adapter.receipt_store.get(adapter.name, env.ctx_a.reservation_id, f"k.{target}") is None


def test_error_info_itself_rejects_credential_text() -> None:
    with pytest.raises(DomainValidationError):
        ErrorInfo.parse({"code": "x", "message": VSPHERE_MESSAGE})
    with pytest.raises(DomainValidationError):
        ErrorInfo.parse({"code": "x", "message": "ok", "details": {"api_token": "abc"}})


def test_artifact_locator_is_screened() -> None:
    data = {
        "name": "dump",
        "kind": "pcap",
        "content_hash": "sha256:" + "0" * 64,
        "size_bytes": 1,
        "locator": "https://u:p@host/x",
    }
    with pytest.raises(DomainValidationError):
        ArtifactRef.parse(data)
    assert ArtifactRef.parse({**data, "locator": "mock://lab-1/res_000001/col/pcap"})
