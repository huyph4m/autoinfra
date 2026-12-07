"""T66 (carried from T57 review item 3 / Finding 3):
OpenTofu plan-time verification extracts NIC-to-port-group attachments and guest routes so
uplink and route egress rules are enforced at plan time (before ``apply``), and an unreadable
``tofu show -json`` summary fails closed with ``plan_unreadable``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from cyberrange.catalog.vsphere_starters import TOFU_ENTRY, vsphere_starter_packages
from cyberrange.domain import EgressRule
from cyberrange.iac.errors import EngineFailure
from cyberrange.iac.live import EngineBinary, OpenTofuEngine
from cyberrange.iac.model import IacOperation, StateKey
from cyberrange.providers.esxi import verify
from cyberrange.providers.esxi.plan_gate import PlanVerifiedEngine, VerificationFailedError
from cyberrange.providers.esxi.testing import RES_A, esxi_config
from cyberrange.providers.esxi.verify import NetworkPolicy

from . import fakes


def _policy(*rules: EgressRule) -> NetworkPolicy:
    return NetworkPolicy(
        vlans=esxi_config().distributed_switch.range_vlans,
        approved_egress=lambda _reservation: rules,
        tenant="tenant-a",
    )


def _egress_rule(destination: str = "10.9.1.0/24") -> EgressRule:
    return EgressRule.parse(
        {
            "id": "allow-mirror",
            "destination": destination,
            "protocol": "tcp",
            "ports": [443],
            "justification": "approved mirror",
        }
    )


def _vm_plan_doc(
    *,
    network_name: str = "cr-holding",
    network_id: str = "dvportgroup-42",
    extra_nics: list[dict[str, Any]] | None = None,
    ipv4_gateway: str | None = None,
    routes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    vm_pkg = next(p for p in vsphere_starter_packages("opentofu") if p.manifest.id == "vm")
    hcl = vm_pkg.files[TOFU_ENTRY].decode("utf-8")
    assert "network_interface {" in hcl and "network_id = data.vsphere_network.holding.id" in hcl

    nics = [{"network_id": network_id}, *(extra_nics or [])]
    clone_block: dict[str, Any] = {"template_uuid": "4200-template"}
    if ipv4_gateway is not None:
        clone_block["customize"] = [{"ipv4_gateway": ipv4_gateway}]
    after: dict[str, Any] = {
        "name": "box",
        "folder": f"cr-{RES_A}",
        "num_cpus": 2,
        "memory": 2048,
        "network_interface": nics,
        "clone": [clone_block],
    }
    if routes is not None:
        after["routes"] = routes

    return {
        "format_version": "1.2",
        "terraform_version": "1.8.5",
        "resource_changes": [
            {
                "address": "data.vsphere_network.holding",
                "mode": "data",
                "type": "vsphere_network",
                "name": "holding",
                "change": {
                    "actions": ["read"],
                    "before": None,
                    "after": {"id": network_id, "name": network_name},
                },
            },
            {
                "address": "vsphere_virtual_machine.vm",
                "mode": "managed",
                "type": "vsphere_virtual_machine",
                "name": "vm",
                "change": {
                    "actions": ["create"],
                    "before": None,
                    "after": after,
                },
            },
        ],
    }


def test_starter_vm_plan_with_holding_nic_passes_verify_plan() -> None:
    changes = OpenTofuEngine._changes(_vm_plan_doc())
    vm_change = next(c for c in changes if c.kind == "vm")
    nic_change = next(c for c in changes if c.kind == "port_binding")
    assert vm_change.attributes["portgroup"] == "cr-holding"
    assert vm_change.attributes["network_interfaces"] == ("cr-holding",)
    assert "uplink" not in vm_change.attributes
    assert nic_change.attributes == {"network_id": "dvportgroup-42", "portgroup": "cr-holding"}
    assert (
        verify.verify_plan(
            reservation=RES_A,
            node="box",
            changes=changes,
            inventory=[],
            policy=_policy(),
        )
        == []
    )


def test_vm_nic_attached_to_uplink_portgroup_is_rejected_at_plan_time_unless_egress_approved() -> (
    None
):
    # 1. Data-source network resolves to an uplink port group (vds-lab-DVUplinks-1)
    uplink_doc = _vm_plan_doc(
        network_name="vds-lab-DVUplinks-1",
        network_id="dvportgroup-900",
    )
    changes = OpenTofuEngine._changes(uplink_doc)
    findings = verify.verify_plan(
        reservation=RES_A,
        node="box",
        changes=changes,
        inventory=[],
        policy=_policy(),
    )
    assert verify.UPLINK_NOT_APPROVED in {f.code for f in findings}

    # With an approved, policy-usable egress allowance, the uplink passes plan-time check
    allowed = verify.verify_plan(
        reservation=RES_A,
        node="box",
        changes=changes,
        inventory=[],
        policy=_policy(_egress_rule()),
    )
    assert allowed == []

    # 2. Second NIC on a VM directly referencing an uplink port group or explicit uplink flag
    second_nic_doc = _vm_plan_doc(
        extra_nics=[{"network_id": "uplink-pg-2"}],
    )
    second_findings = verify.verify_plan(
        reservation=RES_A,
        node="box",
        changes=OpenTofuEngine._changes(second_nic_doc),
        inventory=[],
        policy=_policy(),
    )
    assert verify.UPLINK_NOT_APPROVED in {f.code for f in second_findings}


def test_vm_guest_routes_and_default_gateway_are_checked_at_plan_time() -> None:
    # A guest customization ipv4_gateway implies a 0.0.0.0/0 default route -> always refused
    gw_changes = OpenTofuEngine._changes(_vm_plan_doc(ipv4_gateway="10.9.1.1"))
    gw_findings = verify.verify_plan(
        reservation=RES_A,
        node="box",
        changes=gw_changes,
        inventory=[],
        policy=_policy(_egress_rule("10.9.1.0/24")),
    )
    assert verify.ROUTE_NOT_APPROVED in {f.code for f in gw_findings}

    # Explicit route outside approved egress is refused; route inside approved egress passes
    bad_route = OpenTofuEngine._changes(_vm_plan_doc(routes=[{"destination": "198.51.100.0/24"}]))
    assert verify.ROUTE_NOT_APPROVED in {
        f.code
        for f in verify.verify_plan(
            reservation=RES_A,
            node="box",
            changes=bad_route,
            inventory=[],
            policy=_policy(_egress_rule("10.9.1.0/24")),
        )
    }

    good_route = OpenTofuEngine._changes(_vm_plan_doc(routes=[{"destination": "10.9.1.0/25"}]))
    assert (
        verify.verify_plan(
            reservation=RES_A,
            node="box",
            changes=good_route,
            inventory=[],
            policy=_policy(_egress_rule("10.9.1.0/24")),
        )
        == []
    )


@pytest.mark.fake_binary
def test_unreadable_opentofu_plan_summary_fails_closed_before_apply(tmp_path: Path) -> None:
    from cyberrange.iac.engine import CancelToken, EngineJob

    bin_dir = tmp_path / "bin"
    binary = fakes.install(bin_dir, "opentofu")
    # Patch the fake binary so `show` prints corrupted JSON instead of a valid plan document
    corrupted = binary.read_text("utf-8").replace(
        '    elif cmd == "show":\n'
        '        print(json.dumps({"resource_changes": [{"address": "vsphere_virtual_machine.vm",\n'
        '              "type": "vsphere_virtual_machine", "change": {"actions": ["create"]}}]}))',
        '    elif cmd == "show":\n        print("{not-valid-json")',
    )
    assert "{not-valid-json" in corrupted
    binary.write_text(corrupted, "utf-8")

    work = tmp_path / "work"
    (work / "iac").mkdir(parents=True)
    (work / "iac" / "main.tf").write_text("# test\n", "utf-8")

    raw_engine = OpenTofuEngine(EngineBinary(binary, "1.8."))
    gated = PlanVerifiedEngine(raw_engine, policy=_policy(), inventory=lambda: ())
    job = EngineJob(
        operation=IacOperation.APPLY,
        key=StateKey("tenant-a", RES_A, "box"),
        idempotency_key="k-corrupt",
        engine="opentofu",
        workdir=work,
        entry_point="iac/main.tf",
        variables={},
        expected_outputs=(),
        state=None,
        timeout_seconds=5,
        on_line=lambda _line: None,
        cancel=CancelToken(),
    )
    with pytest.raises(EngineFailure) as exc_info:
        gated.plan(job)
    assert exc_info.value.code == "plan_unreadable"
    assert not isinstance(exc_info.value, VerificationFailedError)
    # Apply was never invoked
    assert "apply" not in [c["argv"][1] for c in fakes.calls(binary)]
