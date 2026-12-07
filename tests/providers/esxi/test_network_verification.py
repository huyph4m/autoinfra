"""T57 acceptance criterion 2: plan-time and read-back verification each reject a shared port
group, a VLAN outside the pool, merged planes, and an uplink or route without an approved
egress rule. Plan-time cases run through the real runner (the failed run creates nothing);
read-back cases plant what a misbehaving engine could have left and judge the inventory."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from cyberrange.adapters import ReceiptStatus
from cyberrange.catalog.vsphere_starters import TOFU_ENTRY, vsphere_starter_packages
from cyberrange.domain import EgressRule
from cyberrange.iac.engine import PlannedChange
from cyberrange.iac.live import OpenTofuEngine, _plan_attributes
from cyberrange.providers.esxi import verify
from cyberrange.providers.esxi.iac_testing import World, make_world
from cyberrange.providers.esxi.testing import RES_A, RES_B, esxi_config
from cyberrange.providers.esxi.verify import NetworkPolicy

FAILED_CODE = "network_verification_failed"
VLAN = 2001


def make_policy(*rules: EgressRule) -> NetworkPolicy:
    return NetworkPolicy(
        vlans=esxi_config().distributed_switch.range_vlans,
        approved_egress=lambda _reservation: rules,
    )


def rule(destination: str = "10.9.1.0/24") -> EgressRule:
    return EgressRule.parse(
        {
            "id": "allow-repo",
            "destination": destination,
            "protocol": "tcp",
            "ports": [443],
            "justification": "package mirror",
        }
    )


def segment(world: World, creates: list[dict[str, Any]], *, plane: str = "lab_data") -> Any:
    record = world.custom("lan-switch", "switch", creates)
    world.register(world.switch_binding("lan", record=record), RES_A)
    return world.site.network.call(
        world.context(),
        "network.segment.create",
        "k.lan",
        target="lan",
        vlan=VLAN,
        plane=plane,
        cidr="10.0.1.0/24",
    )


def codes(receipt: Any) -> set[str]:
    assert receipt.error is not None
    return {f.split(":", 1)[0] for f in receipt.error.details["findings"]}


def nothing_created(world: World) -> None:
    assert [r for r in world.client.inventory(RES_A) if r.kind == "portgroup"] == []


PLAN_CASES = {
    "shared_port_group": (
        [{"resource": "portgroup", "name": "VM Network"}],
        verify.PORT_GROUP_SHARED,
    ),
    "vlan_outside_pool": ([{"resource": "portgroup", "vlan": 50}], verify.VLAN_OUTSIDE_POOL),
    "vlan_not_the_allocated_one": (
        [{"resource": "portgroup", "vlan": 2500}],
        verify.VLAN_OUTSIDE_POOL,
    ),
    "merged_planes": ([{"resource": "portgroup", "plane": "management"}], verify.PLANES_MERGED),
    "two_planes_one_vlan": (
        [
            {"resource": "portgroup", "name": "cr-res_000001-a", "plane": "lab_data"},
            {"resource": "portgroup", "name": "cr-res_000001-b", "plane": "management"},
        ],
        verify.PLANES_MERGED,
    ),
    "uplink_without_rule": (
        [{"resource": "portgroup", "uplink": "uplink1"}],
        verify.UPLINK_NOT_APPROVED,
    ),
    "route_without_rule": (
        [{"resource": "portgroup"}, {"resource": "route", "destination": "10.9.1.0/25"}],
        verify.ROUTE_NOT_APPROVED,
    ),
    "default_route": (
        [{"resource": "portgroup"}, {"resource": "route", "destination": "0.0.0.0/0"}],
        verify.ROUTE_NOT_APPROVED,
    ),
}


@pytest.mark.parametrize("case", sorted(PLAN_CASES))
def test_plan_time_verification_rejects_before_anything_is_created(case: str) -> None:
    world = make_world(policy=make_policy())
    creates, code = PLAN_CASES[case]
    receipt = segment(world, creates)
    assert receipt.status is ReceiptStatus.FAILED
    assert receipt.error is not None and receipt.error.code == FAILED_CODE
    assert code in receipt.error.message, receipt.error.message
    nothing_created(world)
    assert world.engine.runs == []  # the engine never reached apply


def test_a_second_port_group_on_a_vlan_another_group_uses_is_shared() -> None:
    world = make_world(policy=make_policy())
    world.client.plant_owned(
        kind="portgroup",
        name="cr-res_000002-lan",
        reservation_id=RES_B,
        attributes={"vlan": VLAN, "plane": "lab_data", "segment": "lan"},
    )
    receipt = segment(world, [{"resource": "portgroup"}])
    assert receipt.status is ReceiptStatus.FAILED and receipt.error is not None
    assert receipt.error.code == FAILED_CODE
    nothing_created(world)


def test_an_uplink_and_a_route_pass_only_with_an_approved_egress_rule() -> None:
    world = make_world(policy=make_policy(rule("10.9.1.0/24")))
    receipt = segment(
        world,
        [
            {"resource": "portgroup", "uplink": "uplink1"},
            {"resource": "route", "destination": "10.9.1.0/25"},
        ],
    )
    receipt.raise_for_status()
    # a route outside the approved prefix is still refused
    other = make_world(policy=make_policy(rule("10.9.1.0/24")))
    refused = segment(
        other,
        [{"resource": "portgroup"}, {"resource": "route", "destination": "192.0.2.0/24"}],
    )
    assert refused.status is ReceiptStatus.FAILED
    nothing_created(other)


def test_a_broad_approved_rule_does_not_approve_a_default_route() -> None:
    world = make_world(policy=make_policy(rule("0.0.0.0/0")))
    receipt = segment(
        world, [{"resource": "portgroup"}, {"resource": "route", "destination": "0.0.0.0/0"}]
    )
    assert receipt.status is ReceiptStatus.FAILED
    nothing_created(world)


def test_a_plan_that_changes_the_distributed_switch_is_refused() -> None:
    policy = make_policy()
    for kind in ("vds", "uplink_portgroup", "switch"):
        found = verify.verify_plan(
            reservation=RES_A,
            node="lan",
            changes=[PlannedChange("create", kind, "vds-range", {})],
            inventory=[],
            policy=policy,
        )
        assert [f.code for f in found] == [verify.SWITCH_CHANGE_FORBIDDEN]


def test_a_clean_plan_passes_and_the_port_group_carries_vlan_and_plane() -> None:
    world = make_world(policy=make_policy())
    receipt = segment(world, [{"resource": "portgroup"}])
    receipt.raise_for_status()
    (pg,) = [r for r in world.client.inventory(RES_A) if r.kind == "portgroup"]
    assert pg.name == f"cr-{RES_A}-lan"
    assert pg.attributes["vlan"] == VLAN and pg.attributes["plane"] == "lab_data"
    assert (
        verify.verify_inventory(
            reservation=RES_A, inventory=world.client.inventory(), policy=world.policy
        )
        == []
    )


# -- read-back ------------------------------------------------------------------------


def plant_pg(world: World, name: str, reservation: str = RES_A, **attrs: Any):
    attrs.setdefault("vlan", VLAN)
    attrs.setdefault("plane", "lab_data")
    attrs.setdefault("segment", name.rsplit("-", 1)[-1])
    return world.client.plant_owned(
        kind="portgroup", name=name, reservation_id=reservation, attributes=attrs
    )


def readback(world: World, **kw: Any) -> set[str]:
    found = verify.verify_inventory(
        reservation=RES_A, inventory=world.client.inventory(), policy=world.policy, **kw
    )
    return {f.code for f in found}


def test_read_back_rejects_a_port_group_not_named_for_the_reservation() -> None:
    world = make_world(policy=make_policy())
    plant_pg(world, "cr-res_000001-lan")
    assert readback(world) == set()
    plant_pg(world, "lan-shared", vlan=VLAN + 1)
    assert verify.PORT_GROUP_SHARED in readback(world)


def test_read_back_rejects_two_port_groups_on_one_vlan() -> None:
    world = make_world(policy=make_policy())
    plant_pg(world, "cr-res_000001-a")
    plant_pg(world, "cr-res_000001-b")
    assert verify.PORT_GROUP_SHARED in readback(world)


def test_read_back_rejects_a_vlan_outside_the_pool_or_not_the_allocated_one() -> None:
    world = make_world(policy=make_policy())
    plant_pg(world, "cr-res_000001-lan", vlan=50)
    assert verify.VLAN_OUTSIDE_POOL in readback(world)
    allocated = make_world(policy=replace(make_policy(), allocated_vlan=lambda r, n: VLAN + 5))
    plant_pg(allocated, "cr-res_000001-lan")
    assert verify.VLAN_OUTSIDE_POOL in readback(allocated)


def test_read_back_rejects_merged_planes_missing_planes_and_the_wrong_plane() -> None:
    world = make_world(policy=make_policy())
    plant_pg(world, "cr-res_000001-a", plane="lab_data")
    plant_pg(world, "cr-res_000001-b", plane="management", vlan=VLAN)
    assert verify.PLANES_MERGED in readback(world)
    alone = make_world(policy=make_policy())
    plant_pg(alone, "cr-res_000001-lan", plane="lab_data")
    assert readback(alone, expected_planes={"lan": "lab_data"}) == set()
    assert verify.PLANES_MERGED in readback(alone, expected_planes={"lan": "evidence"})
    blank = make_world(policy=make_policy())
    plant_pg(blank, "cr-res_000001-lan", plane=None)
    assert verify.PLANES_MERGED in readback(blank)


def test_read_back_rejects_an_uplink_or_attachment_to_it_without_an_approved_rule() -> None:
    world = make_world(policy=make_policy())
    plant_pg(world, "cr-res_000001-lan", uplink="uplink1")
    assert verify.UPLINK_NOT_APPROVED in readback(world)
    approved = make_world(policy=make_policy(rule()))
    plant_pg(approved, "cr-res_000001-lan", uplink="uplink1")
    assert verify.UPLINK_NOT_APPROVED not in readback(approved)
    uplink = next(r for r in world.client.inventory() if r.kind == "uplink_portgroup")
    world.client.plant_owned(
        kind="vm",
        name="leaky",
        reservation_id=RES_A,
        annotation=RES_A,
        attributes={"references": (uplink.id,)},
    )
    assert verify.UPLINK_NOT_APPROVED in readback(world)


def test_read_back_rejects_a_nic_bound_outside_the_reservation() -> None:
    world = make_world(policy=make_policy())
    other = plant_pg(world, "cr-res_000002-lan", RES_B, vlan=VLAN + 1)
    vm = world.client.plant_owned(kind="vm", name="web", reservation_id=RES_A, annotation=RES_A)
    world.client.plant_owned(
        kind="port_binding",
        name="web:eth0",
        reservation_id=RES_A,
        annotation=RES_A,
        attributes={"portgroup": other.id},
    )
    assert vm.id and verify.PORT_GROUP_SHARED in readback(world)


def test_the_adapter_reads_back_what_the_engine_made_and_fails_on_a_violation() -> None:
    """With no plan gate (an engine that misbehaves) the adapter's own read-back refuses."""
    world = make_world(policy=make_policy(), plan_gate=False)
    receipt = segment(world, [{"resource": "portgroup", "plane": "management"}])
    assert receipt.status is ReceiptStatus.FAILED and receipt.error is not None
    assert receipt.error.code == FAILED_CODE
    assert verify.PLANES_MERGED in codes(receipt)
    # what was created is recorded for teardown, not hidden
    assert any(ref.kind == "portgroup" for ref in receipt.resources_created)


def _starter_switch_plan_json(description: str | None, *, vlan: int = VLAN) -> dict[str, Any]:
    """Realistic ``tofu show -json`` output for the starter OpenTofu switch definition
    (``catalog/vsphere_starters.py``): data sources for datacenter and VDS, plus one managed
    ``vsphere_distributed_port_group`` carrying ``description`` and no ``plane`` attribute."""
    switch_pkg = next(p for p in vsphere_starter_packages("opentofu") if p.manifest.id == "switch")
    hcl = switch_pkg.files[TOFU_ENTRY].decode("utf-8")
    assert 'description                     = "cr plane=${var.cr_context.segment.plane}"' in hcl
    after: dict[str, Any] = {
        "allow_forged_transmits": False,
        "allow_mac_changes": False,
        "allow_promiscuous": False,
        "custom_attributes": {"101": RES_A},
        "distributed_virtual_switch_uuid": "50 12 34 56-78 9a bc de",
        "name": f"cr-{RES_A}-lan",
        "type": "earlyBinding",
        "vlan_id": vlan,
    }
    if description is not None:
        after["description"] = description
    return {
        "format_version": "1.2",
        "terraform_version": "1.8.5",
        "resource_changes": [
            {
                "address": "data.vsphere_datacenter.dc",
                "mode": "data",
                "type": "vsphere_datacenter",
                "name": "dc",
                "change": {"actions": ["read"], "before": None, "after": {"name": "dc-lab"}},
            },
            {
                "address": "data.vsphere_distributed_virtual_switch.vds",
                "mode": "data",
                "type": "vsphere_distributed_virtual_switch",
                "name": "vds",
                "change": {"actions": ["read"], "before": None, "after": {"name": "vds-lab"}},
            },
            {
                "address": "vsphere_distributed_port_group.segment",
                "mode": "managed",
                "type": "vsphere_distributed_port_group",
                "name": "segment",
                "change": {
                    "actions": ["create"],
                    "before": None,
                    "after": after,
                },
            },
        ],
    }


def test_opentofu_plan_for_starter_switch_passes_verify_plan_and_rejects_wrong_plane() -> None:
    policy = make_policy()
    plan_doc = _starter_switch_plan_json("cr plane=lab_data")
    changes = OpenTofuEngine._changes(plan_doc)
    assert len(changes) == 1
    assert changes[0].kind == "segment"
    assert changes[0].attributes == {
        "name": f"cr-{RES_A}-lan",
        "vlan": VLAN,
        "plane": "lab_data",
    }
    assert "description" not in changes[0].attributes
    assert (
        verify.verify_plan(
            reservation=RES_A,
            node="lan",
            changes=changes,
            inventory=[],
            policy=policy,
            expected_plane="lab_data",
            expected_vlan=VLAN,
        )
        == []
    )

    for bad_description in (
        "cr plane=management",
        "cr plane=internet",
        "cr plane=",
        "cr no-plane-token",
        "cr plane=lab_data plane=management",
        None,
    ):
        bad_changes = OpenTofuEngine._changes(_starter_switch_plan_json(bad_description))
        findings = verify.verify_plan(
            reservation=RES_A,
            node="lan",
            changes=bad_changes,
            inventory=[],
            policy=policy,
            expected_plane="lab_data",
            expected_vlan=VLAN,
        )
        assert [f.code for f in findings] == [verify.PLANES_MERGED], bad_description

    # disagreeing explicit plane and description token also fail closed
    disagree = _plan_attributes(
        {
            "name": f"cr-{RES_A}-lan",
            "vlan_id": VLAN,
            "plane": "lab_data",
            "description": "plane=access",
        }
    )
    assert "plane" not in disagree
