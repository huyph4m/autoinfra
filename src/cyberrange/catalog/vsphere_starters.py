"""The vSphere implementation of the starter switch and VM definitions (task T57).

Same definition IDs and parameter schemas as the simulated starters in
:mod:`cyberrange.catalog.starters`, published as version 1.1.0 beside their 1.0.0; what
differs is the IaC the definition carries and so its package digest:

* ``implementation="simulated"`` - ``iac/main.vsphere.sim.yaml``, declarative metadata the
  in-repo fake-vCenter engine interprets (default gate; nothing runs);
* ``implementation="opentofu"`` - ``iac/main.tf``, OpenTofu with the pinned ``hashicorp/vsphere``
  provider, run only by the live engine against a configured vCenter connection.

The switch creates one VLAN-tagged distributed port group on the site's existing distributed
switch; it never creates, changes or removes the switch or its uplinks. The VM clones the
approved template the adapter resolved, into the reservation's folder and resource pool, and
writes the reservation tag as part of the clone. Neither creates a route, an uplink or a NIC on
a shared network; data NICs are bound by the platform's network adapter (plane separation).
The adapter passes everything environmental in ``var.cr_context`` (``vsphere``: datacenter,
distributed switch, folder, resource pool, template, tag fields; ``segment``: name, VLAN,
plane); a definition holds no credential (the connection's reaches the engine's environment).
"""

from __future__ import annotations

from typing import Literal

from cyberrange.catalog.package import ICON_FILE, README_FILE, DefinitionPackage
from cyberrange.catalog.registry import DefinitionRegistry
from cyberrange.catalog.starters import (
    _SPECS,
    STARTER_APPROVER,
    STARTER_AUTHOR,
    STARTER_VERSION,
    _package,
    make_icon,
)
from cyberrange.domain import dump_yaml

Implementation = Literal["simulated", "opentofu"]
VSPHERE_IDS = ("switch", "vm")
SIM_ENTRY = "iac/main.vsphere.sim.yaml"
TOFU_ENTRY = "iac/main.tf"
PROVIDER_VERSION = "2.9.1"
VSPHERE_VERSION = "1.1.0"
"""The version the vSphere implementation is published as: same definition IDs and schemas as
the simulated starters (1.0.0), different IaC and so a different package digest."""

_SWITCH_OUTPUTS = ("segment_name", "vlan")
_VM_OUTPUTS = ("console_reference", "credential_reference", "management_address")

_HEADER = f"""terraform {{
  required_providers {{
    vsphere = {{
      source  = "hashicorp/vsphere"
      version = "= {PROVIDER_VERSION}"
    }}
  }}
}}

variable "cr_context" {{
  type = any
}}

data "vsphere_datacenter" "dc" {{
  name = var.cr_context.vsphere.datacenter
}}
"""

_SWITCH_TF = (
    _HEADER
    + """
variable "hostname" {
  type = string
}

variable "mtu" {
  type    = number
  default = 1500
}

variable "spanning_tree" {
  type    = bool
  default = true
}

data "vsphere_distributed_virtual_switch" "vds" {
  name          = var.cr_context.vsphere.vds
  datacenter_id = data.vsphere_datacenter.dc.id
}

# One port group per range network, on the existing distributed switch. The switch itself is
# only read. The plane travels in the description so the platform can read it back.
resource "vsphere_distributed_port_group" "segment" {
  name                            = var.cr_context.segment.name
  distributed_virtual_switch_uuid = data.vsphere_distributed_virtual_switch.vds.id
  vlan_id                         = var.cr_context.segment.vlan
  description                     = "cr plane=${var.cr_context.segment.plane}"
  allow_promiscuous               = false
  allow_forged_transmits          = false
  allow_mac_changes               = false
  custom_attributes = {
    (tostring(var.cr_context.vsphere.tag_fields.reservation)) = var.cr_context.reservation
  }
}

output "segment_name" {
  value = vsphere_distributed_port_group.segment.name
}

output "vlan" {
  value = vsphere_distributed_port_group.segment.vlan_id
}
"""
)

_VM_TF = (
    _HEADER
    + """
variable "hostname" {
  type = string
}

variable "template" {
  type = string
}

variable "vcpu" {
  type    = number
  default = 2
}

variable "memory_mb" {
  type    = number
  default = 2048
}

data "vsphere_virtual_machine" "template" {
  name          = var.cr_context.vsphere.template
  datacenter_id = data.vsphere_datacenter.dc.id
}

data "vsphere_datastore" "store" {
  name          = var.cr_context.vsphere.datastore
  datacenter_id = data.vsphere_datacenter.dc.id
}

data "vsphere_network" "holding" {
  name          = var.cr_context.vsphere.holding_network
  datacenter_id = data.vsphere_datacenter.dc.id
}

# The machine is cloned into the reservation's folder and resource pool and tagged as part of
# the clone. Its data NICs are bound later by the platform's network adapter.
resource "vsphere_virtual_machine" "vm" {
  name             = var.cr_context.names.node
  resource_pool_id = var.cr_context.vsphere.resource_pool_id
  datastore_id     = data.vsphere_datastore.store.id
  folder           = var.cr_context.vsphere.folder
  num_cpus         = var.vcpu
  memory           = var.memory_mb
  guest_id         = data.vsphere_virtual_machine.template.guest_id
  scsi_type        = data.vsphere_virtual_machine.template.scsi_type
  firmware         = data.vsphere_virtual_machine.template.firmware

  network_interface {
    network_id = data.vsphere_network.holding.id
  }

  disk {
    label = "disk0"
    size  = data.vsphere_virtual_machine.template.disks[0].size
  }

  clone {
    template_uuid = data.vsphere_virtual_machine.template.id
  }

  custom_attributes = {
    (tostring(var.cr_context.vsphere.tag_fields.reservation)) = var.cr_context.reservation
  }

  wait_for_guest_net_timeout = 0
}

output "console_reference" {
  value = "vsphere-console://${vsphere_virtual_machine.vm.moid}"
}

output "credential_reference" {
  value = var.cr_context.credential_reference
}

output "management_address" {
  value = vsphere_virtual_machine.vm.default_ip_address
}
"""
)


def _sim_file(spec_id: str) -> str:
    if spec_id == "switch":
        creates = [{"resource": "portgroup"}]
        outputs = list(_SWITCH_OUTPUTS)
    else:
        creates = [{"resource": "vm"}]
        outputs = list(_VM_OUTPUTS)
    return dump_yaml(
        {"engine": "simulated", "provider": "vsphere", "creates": creates, "outputs": outputs}
    )


def vsphere_starter_packages(implementation: Implementation) -> tuple[DefinitionPackage, ...]:
    """The switch and VM packages carrying the chosen vSphere implementation, sorted by ID."""
    ordered = sorted(_SPECS, key=lambda s: s.id)
    packages: list[DefinitionPackage] = []
    for index, spec in enumerate(ordered):
        if spec.id not in VSPHERE_IDS:
            continue
        base = _package(index, spec)
        manifest = base.manifest.model_dump(mode="json")
        outputs = list(_SWITCH_OUTPUTS if spec.id == "switch" else _VM_OUTPUTS)
        if implementation == "simulated":
            entry, body = SIM_ENTRY, _sim_file(spec.id)
            engine = "simulated"
        else:
            entry = TOFU_ENTRY
            body = _SWITCH_TF if spec.id == "switch" else _VM_TF
            engine = "opentofu"
        manifest["engine"] = {
            "name": engine,
            "entry_point": entry,
            "inputs": sorted(spec.properties),
            "outputs": outputs,
        }
        manifest["status"] = "draft"
        manifest["version"] = VSPHERE_VERSION
        readme = (
            f"# {spec.name} (vSphere)\n\n{spec.description}\n\n"
            "vSphere implementation: creates this node on the site's vCenter through the "
            f"{engine} engine. It never changes the distributed switch or its uplinks.\n"
        )
        packages.append(
            DefinitionPackage.create(
                manifest,
                {
                    entry: body.encode("utf-8"),
                    ICON_FILE: make_icon(spec.color, index),
                    README_FILE: readme.encode("utf-8"),
                },
            )
        )
    return tuple(packages)


def install_vsphere_starters(
    registry: DefinitionRegistry, implementation: Implementation
) -> tuple[str, ...]:
    """Register and approve the vSphere switch and VM (platform scope, second identity).
    The vSphere pair is version ``1.1.0``, installed beside the simulated ``1.0.0``
    starters; a scenario pins the one it means."""
    records = registry.install_builtin(
        vsphere_starter_packages(implementation),
        author=STARTER_AUTHOR,
        approver=STARTER_APPROVER,
    )
    return tuple(r.definition_id for r in records)


__all__ = [
    "PROVIDER_VERSION",
    "SIM_ENTRY",
    "STARTER_VERSION",
    "TOFU_ENTRY",
    "VSPHERE_IDS",
    "VSPHERE_VERSION",
    "Implementation",
    "install_vsphere_starters",
    "vsphere_starter_packages",
]
