"""VMware ESXi (vCenter + VDS) provider adapters (amendment A1, plan §4.4, §4.3 steps 5-6).

Compute, network and telemetry adapters that realise a range on VMware vCenter with distributed
switches, implementing the T06 contract and capability manifest under provider name
``esxi``. They speak only to a narrow :class:`VSphereClient`; the real
:class:`PyVmomiClient` is the sole code that reaches a live vCenter, and
:class:`FakeVSphereClient` is the deterministic in-memory backend every test runs against.

Importing this package never imports ``pyVmomi``: the real client pulls it in lazily, only
when it connects. See :mod:`cyberrange.providers.esxi.client` for the protocol and the
ownership/inventory model, and ``docs/providers/esxi.md`` for operation and prerequisites.
"""

from __future__ import annotations

from cyberrange.providers.esxi.base import EsxiAdapter
from cyberrange.providers.esxi.client import (
    OWNED_KINDS,
    PROVIDER,
    SHARED_KINDS,
    AboutInfo,
    FakeVSphereClient,
    VSphereClient,
    VSphereConnectionError,
    VSphereError,
)
from cyberrange.providers.esxi.compute import EsxiComputeAdapter
from cyberrange.providers.esxi.credentials import (
    CredentialResolutionError,
    VSphereCredentials,
    env_var_names,
    resolve_vcenter_credentials,
)
from cyberrange.providers.esxi.iac import IacRealiser, PlanBindings
from cyberrange.providers.esxi.manifests import (
    COLLECTOR_TEMPLATE,
    ESXI_PROVIDER,
    ESXI_VERSION,
    MIRRORING_NOT_PERMITTED,
    NOT_A_COLLECTOR,
    TEMPLATE_NOT_FOUND,
    VLAN_OUT_OF_RANGE,
    esxi_compute_manifest,
    esxi_network_manifest,
    esxi_telemetry_manifest,
)
from cyberrange.providers.esxi.network import EsxiNetworkAdapter
from cyberrange.providers.esxi.pyvmomi_client import PyVmomiClient
from cyberrange.providers.esxi.site import EsxiSite, build_esxi_adapters
from cyberrange.providers.esxi.telemetry import (
    CollectionStore,
    EsxiTelemetryAdapter,
    InMemoryCollectionStore,
)
from cyberrange.providers.esxi.templates import TemplateMap, image_reference
from cyberrange.providers.esxi.verify import Finding, NetworkPolicy, verify_inventory, verify_plan

__all__ = [
    "COLLECTOR_TEMPLATE",
    "ESXI_PROVIDER",
    "ESXI_VERSION",
    "MIRRORING_NOT_PERMITTED",
    "NOT_A_COLLECTOR",
    "OWNED_KINDS",
    "PROVIDER",
    "SHARED_KINDS",
    "TEMPLATE_NOT_FOUND",
    "VLAN_OUT_OF_RANGE",
    "AboutInfo",
    "CollectionStore",
    "CredentialResolutionError",
    "EsxiAdapter",
    "EsxiComputeAdapter",
    "EsxiNetworkAdapter",
    "EsxiSite",
    "EsxiTelemetryAdapter",
    "FakeVSphereClient",
    "Finding",
    "IacRealiser",
    "InMemoryCollectionStore",
    "NetworkPolicy",
    "PlanBindings",
    "PyVmomiClient",
    "TemplateMap",
    "VSphereClient",
    "VSphereConnectionError",
    "VSphereCredentials",
    "VSphereError",
    "build_esxi_adapters",
    "env_var_names",
    "esxi_compute_manifest",
    "esxi_network_manifest",
    "esxi_telemetry_manifest",
    "image_reference",
    "resolve_vcenter_credentials",
    "verify_inventory",
    "verify_plan",
]
