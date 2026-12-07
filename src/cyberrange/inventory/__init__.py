"""Inventory, IPAM, reservations and quotas (task T05; plan §4.2, §4.3 steps 2-3, §9).

Public surface (import from ``cyberrange.inventory``):

* Site inventory - :class:`Inventory`, :class:`Site`, :class:`ProviderKind` (``esxi`` /
  ``mock``), the ESXi description (:class:`EsxiSiteConfig`, :class:`VCenterEndpoint`,
  :class:`EsxiCluster`, :class:`Datastore`, :class:`TemplateLocation`,
  :class:`DistributedSwitch`), :class:`MockSiteConfig`, physical resources
  (:class:`PhysicalDut`, :class:`ApplianceInterface`, :class:`GeneratorPort`,
  :class:`License`), :class:`MaintenanceWindow`, network pools (:class:`SiteNetwork`,
  :class:`IpPool`, :class:`IdRange`) and :class:`Capacity`; loaders
  :func:`load_inventory`, :func:`sample_inventory`, :func:`sample_inventory_text`.
* Reservations - :class:`ReservationService` with :class:`ReservationRequest`,
  :class:`ResourceClaim`, :class:`ReservationRecord`, :class:`ReservationState`,
  :class:`ReserveResult`, :class:`SiteAvailability`.
* Allocations - :class:`AllocationService`, :class:`AllocationRequest`,
  :class:`Allocation`, :class:`AllocationKind`.
* Quotas and approval - :class:`QuotaLimits` (protocol), :class:`StaticQuotaLimits`,
  :class:`ApprovalGate` (protocol), :class:`RequireApproval`, :class:`NoApprovalRequired`.
* Stores - :class:`InventoryStore` / :class:`InventoryTransaction` (protocols),
  :class:`InMemoryInventoryStore`, :class:`SqliteInventoryStore`.
* Pure helpers - :func:`first_free_subnet`, :func:`peak_usage`.
"""

from cyberrange.inventory.accounting import peak_count, peak_usage
from cyberrange.inventory.allocations import AllocationService
from cyberrange.inventory.ipam import first_free_subnet, vrf_name
from cyberrange.inventory.models import (
    SAMPLE_INVENTORIES,
    ApplianceInterface,
    Capacity,
    Datastore,
    DistributedSwitch,
    EsxiCluster,
    EsxiSiteConfig,
    GeneratorPort,
    IdRange,
    Inventory,
    IpPool,
    License,
    MaintenanceWindow,
    MockSiteConfig,
    PhysicalDut,
    ProviderKind,
    Site,
    SiteNetwork,
    TemplateLocation,
    VCenterEndpoint,
    load_inventory,
    sample_inventory,
    sample_inventory_text,
)
from cyberrange.inventory.quotas import (
    ApprovalGate,
    DynamicQuotaLimits,
    NoApprovalRequired,
    QuotaLimits,
    RequireApproval,
    StaticQuotaLimits,
)
from cyberrange.inventory.records import (
    Allocation,
    AllocationKind,
    AllocationRequest,
    ReservationRecord,
    ReservationRequest,
    ReservationState,
    ReserveResult,
    ResourceClaim,
    SiteAvailability,
)
from cyberrange.inventory.reservations import DEFAULT_APPROVAL_TIMEOUT, ReservationService
from cyberrange.inventory.store import (
    InMemoryInventoryStore,
    InventoryStore,
    InventoryTransaction,
    SqliteInventoryStore,
)

__all__ = [
    "DEFAULT_APPROVAL_TIMEOUT",
    "SAMPLE_INVENTORIES",
    "Allocation",
    "AllocationKind",
    "AllocationRequest",
    "AllocationService",
    "ApplianceInterface",
    "ApprovalGate",
    "Capacity",
    "Datastore",
    "DistributedSwitch",
    "DynamicQuotaLimits",
    "EsxiCluster",
    "EsxiSiteConfig",
    "GeneratorPort",
    "IdRange",
    "InMemoryInventoryStore",
    "Inventory",
    "InventoryStore",
    "InventoryTransaction",
    "IpPool",
    "License",
    "MaintenanceWindow",
    "MockSiteConfig",
    "NoApprovalRequired",
    "PhysicalDut",
    "ProviderKind",
    "QuotaLimits",
    "RequireApproval",
    "ReservationRecord",
    "ReservationRequest",
    "ReservationService",
    "ReservationState",
    "ReserveResult",
    "ResourceClaim",
    "Site",
    "SiteAvailability",
    "SiteNetwork",
    "SqliteInventoryStore",
    "StaticQuotaLimits",
    "TemplateLocation",
    "VCenterEndpoint",
    "first_free_subnet",
    "load_inventory",
    "peak_count",
    "peak_usage",
    "sample_inventory",
    "sample_inventory_text",
    "vrf_name",
]
