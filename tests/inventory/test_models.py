"""Site inventory models and YAML loading (scope: sites, ESXi/mock provider, samples)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    AdapterFamily,
    DomainValidationError,
    NotFoundError,
    ResourceKind,
    SecretRef,
    dump_yaml,
)
from cyberrange.inventory import (
    Capacity,
    Inventory,
    ProviderKind,
    load_inventory,
    sample_inventory,
    sample_inventory_text,
)

from .conftest import SITE_A, SITE_B, inventory_data


def _codes(exc: DomainValidationError) -> set[str]:
    return {e["type"] for e in exc.details["errors"]}


def _parse_site(site: dict[str, Any]) -> Inventory:
    return Inventory.parse({"sites": [site]})


def test_esxi_sample_models_vcenter_clusters_datastores_templates_vds() -> None:
    inventory = sample_inventory("esxi")
    (site,) = inventory.sites
    assert site.provider is ProviderKind.ESXI
    esxi = site.esxi
    assert esxi is not None and site.mock is None
    assert esxi.vcenter.endpoint == "vcenter-east.lab.example.internal"
    assert isinstance(esxi.vcenter.credentials, SecretRef)
    assert esxi.vcenter.verify_tls is True
    assert esxi.datacenter == "dc-east"
    assert [c.name for c in esxi.clusters] == ["range-cluster-a", "range-cluster-b"]
    assert [d.name for d in esxi.datastores_for("range-cluster-b")] == ["ds-range-02"]
    assert esxi.template_locations[0].folder == "/dc-east/vm/templates/approved"
    assert esxi.distributed_switch.name == "vds-range"
    assert site.range_vlans[0].first == 2000 and site.range_vlans[0].last == 2999
    # capacity is the sum of clusters (cpu/memory) and datastores' free space
    assert site.capacity == Capacity(vcpu=384, memory_mb=1572864, storage_gb=12000)
    assert site.resource_ids(ResourceKind.GENERATOR_PORT) == (
        "ostinato-01-p0",
        "trex-01-p0",
        "trex-01-p1",
    )
    assert site.maintenance and site.isolation_tier == 3


def test_mock_sample_is_expressible() -> None:
    (site,) = sample_inventory("mock").sites
    assert site.provider is ProviderKind.MOCK
    assert site.esxi is None
    assert site.capacity == Capacity(vcpu=64, memory_mb=262144, storage_gb=2000)
    assert site.network.vxlan_vnis


def test_samples_contain_no_secret_values() -> None:
    for name in ("esxi", "mock"):
        text = sample_inventory_text(name)
        assert "password" not in text.lower()
        for line in text.splitlines():
            if "credentials" in line:
                assert "secret://" in line


def test_free_text_inventory_fields_are_screened_for_secrets() -> None:
    # Nit 10: Site/TemplateLocation descriptions, DUT model and maintenance reason are
    # free text, so they run the domain secret screen at load like any other free-form field.
    bad_site = copy.deepcopy(SITE_A)
    bad_site["description"] = "contact ops with password=hunter2"
    with pytest.raises(DomainValidationError) as err:
        _parse_site(bad_site)
    assert "forbidden_content" in _codes(err.value)

    bad_dut = copy.deepcopy(SITE_A)
    bad_dut["duts"][0]["model"] = "ghp_0123456789abcdefABCDEF0123456789abcd"
    with pytest.raises(DomainValidationError):
        _parse_site(bad_dut)

    bad_maint = copy.deepcopy(SITE_A)
    bad_maint["maintenance"][0]["reason"] = "-----BEGIN OPENSSH PRIVATE KEY-----"
    with pytest.raises(DomainValidationError):
        _parse_site(bad_maint)

    bad_tpl = copy.deepcopy(SITE_B)
    bad_tpl["esxi"]["template_locations"][0]["description"] = (
        "token=ghp_0123456789abcdefABCDEF0123456789abcd"
    )
    with pytest.raises(DomainValidationError):
        _parse_site(bad_tpl)

    # an ordinary description still loads
    ok = copy.deepcopy(SITE_A)
    ok["description"] = "east-coast lab, tier 2"
    _parse_site(ok)


def test_unknown_sample_is_rejected() -> None:
    with pytest.raises(DomainValidationError) as err:
        sample_inventory("vsphere")
    assert err.value.code == "unknown_sample_inventory"


def test_load_inventory_from_file_round_trip(tmp_path: Path) -> None:
    inventory = Inventory.parse(inventory_data())
    path = tmp_path / "inv.yaml"
    path.write_text(dump_yaml(inventory.to_data()), encoding="utf-8")
    assert load_inventory(path) == inventory
    assert inventory.site("site-b").provider is ProviderKind.ESXI
    with pytest.raises(NotFoundError) as err:
        inventory.site("nowhere")
    assert err.value.code == "site_not_found"


def test_duplicate_yaml_keys_and_unknown_fields_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "dup.yaml"
    path.write_text("sites: []\nsites: []\n", encoding="utf-8")
    with pytest.raises(DomainValidationError):
        load_inventory(path)
    site = copy.deepcopy(SITE_A)
    site["surprise"] = 1
    with pytest.raises(DomainValidationError):
        _parse_site(site)


def test_vcenter_connection_is_endpoint_name_plus_secret_ref_only() -> None:
    site = copy.deepcopy(SITE_B)
    site["esxi"]["vcenter"]["password"] = "hunter2"
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "extra_forbidden" in _codes(err.value)

    site = copy.deepcopy(SITE_B)
    site["esxi"]["vcenter"]["credentials"] = "hunter2"
    with pytest.raises(DomainValidationError):
        _parse_site(site)

    for endpoint in ("https://vc.example", "admin:pw@vc.example", "vc.example:443"):
        site = copy.deepcopy(SITE_B)
        site["esxi"]["vcenter"]["endpoint"] = endpoint
        with pytest.raises(DomainValidationError):
            _parse_site(site)


def test_provider_section_must_match_provider() -> None:
    site = copy.deepcopy(SITE_B)
    site["provider"] = "mock"
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "provider_config_mismatch" in _codes(err.value)

    site = copy.deepcopy(SITE_A)
    site["esxi"] = copy.deepcopy(SITE_B["esxi"])
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "provider_config_mismatch" in _codes(err.value)

    site = copy.deepcopy(SITE_A)
    site["provider"] = "hyperv"
    with pytest.raises(DomainValidationError):
        _parse_site(site)


def test_esxi_datastore_must_name_known_cluster_and_vlans_stay_in_bounds() -> None:
    site = copy.deepcopy(SITE_B)
    site["esxi"]["datastores"][0]["clusters"] = ["ghost"]
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "unknown_cluster" in _codes(err.value)

    site = copy.deepcopy(SITE_B)
    site["esxi"]["distributed_switch"]["range_vlans"] = [{"first": 4000, "last": 4095}]
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "id_range_out_of_bounds" in _codes(err.value)

    site = copy.deepcopy(SITE_B)
    site["esxi"]["distributed_switch"]["range_vlans"] = [
        {"first": 100, "last": 200},
        {"first": 150, "last": 250},
    ]
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "overlapping_id_ranges" in _codes(err.value)

    for folder in ("/dc1/../etc", "relative/path", "/dc1/./vm", "/dc1//vm"):
        site = copy.deepcopy(SITE_B)
        site["esxi"]["template_locations"][0]["folder"] = folder
        with pytest.raises(DomainValidationError):
            _parse_site(site)


def test_pools_must_not_overlap_and_must_declare_tenancy() -> None:
    site = copy.deepcopy(SITE_A)
    site["network"]["ip_pools"].append(
        {"name": "dup", "prefix": "10.0.1.0/24", "plane": "evidence", "shared": True}
    )
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "overlapping_pools" in _codes(err.value)

    site = copy.deepcopy(SITE_A)
    site["network"]["ip_pools"][0]["shared"] = False
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "pool_tenancy_required" in _codes(err.value)

    site = copy.deepcopy(SITE_A)
    site["network"]["ip_pools"][0]["prefix"] = "10.0.0.1/22"  # host bits set
    with pytest.raises(DomainValidationError):
        _parse_site(site)

    site = copy.deepcopy(SITE_A)
    site["network"]["ip_pools"][0]["min_prefix_length"] = 16  # shorter than the pool
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "invalid_prefix_bounds" in _codes(err.value)


def test_resources_unique_and_interfaces_reference_real_dut_ports() -> None:
    site = copy.deepcopy(SITE_A)
    site["generator_ports"][1]["id"] = "dut-1"
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "duplicate_resource_id" in _codes(err.value)

    site = copy.deepcopy(SITE_A)
    site["appliance_interfaces"][0]["interface"] = "e9"
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "unknown_dut_interface" in _codes(err.value)


def test_site_requires_compute_family_and_unique_site_names() -> None:
    site = copy.deepcopy(SITE_A)
    site["adapter_families"] = ["network"]
    with pytest.raises(DomainValidationError) as err:
        _parse_site(site)
    assert "compute_family_required" in _codes(err.value)

    with pytest.raises(DomainValidationError) as err:
        Inventory.parse({"sites": [SITE_A, copy.deepcopy(SITE_A)]})
    assert "duplicate_site" in _codes(err.value)


def test_inventory_listing_is_sorted_and_queryable() -> None:
    data = inventory_data()
    data["sites"].reverse()
    inventory = Inventory.parse(data)
    assert inventory.site_names == ("site-a", "site-b")
    assert [s.name for s in inventory.sites_for(ProviderKind.ESXI)] == ["site-b"]
    site = inventory.site("site-a")
    assert AdapterFamily.PHYSICAL_LAB in site.adapter_families
    assert site.mirroring_sessions_allowed
