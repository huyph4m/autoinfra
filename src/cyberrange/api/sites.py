"""Per-site infrastructure composition for the API root (task T30; amendment A1).

For each site of the inventory this builds the platform adapters (compute, network, physical
lab, telemetry) and the simulated stimulus adapters on the right backend:

* ``provider: mock`` - one in-memory :class:`MockProvider` per site (as before).
* ``provider: esxi`` - the ESXi adapters on one :class:`VSphereClient`: the in-memory
  :class:`FakeVSphereClient` by default, or the real :class:`PyVmomiClient` only when the
  site's settings opt in explicitly. There is no fallback between them. The stimulus
  adapters (simulated TRex/Ostinato/Atomic/Caldera) keep their engines and planted range
  nodes in an :class:`OverlayBackend` over the vCenter inventory: they read what vCenter
  has and can change only their own simulated rows.

Misconfiguration is refused at startup with a stable code; nothing is ever defaulted to
the real client.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from cyberrange.adapters import Adapter, CapabilityManifest
from cyberrange.adapters.backend import OverlayBackend, RangeNodeStore, SimulatedBackend
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.adapters.store import ReceiptStore
from cyberrange.api.settings import EsxiSiteSettings, Settings
from cyberrange.catalog import ComponentCatalog
from cyberrange.domain import (
    ApprovalStatus,
    AuditSink,
    Clock,
    CyberRangeError,
    DomainValidationError,
    IdFactory,
    load_yaml,
)
from cyberrange.inventory import Inventory, ProviderKind, Site
from cyberrange.providers.esxi import (
    COLLECTOR_TEMPLATE,
    FakeVSphereClient,
    PyVmomiClient,
    VSphereClient,
    build_esxi_adapters,
)
from cyberrange.stimulus import build_stimulus_adapters

_Approve = Callable[[CapabilityManifest], CapabilityManifest]
_MakeReceipts = Callable[[], ReceiptStore]
ClientFactory = Callable[[Site, EsxiSiteSettings], VSphereClient]

DEFAULT_CONNECT_TIMEOUT_SECONDS = 30.0
"""How long startup waits for one vCenter to answer ``connect()`` before refusing to start."""


class VCenterConnectTimeoutError(CyberRangeError):
    """A vCenter did not answer ``connect()`` within the startup timeout (fail closed)."""

    default_code = "vcenter_connect_timeout"


def connect_with_timeout(client: VSphereClient, site: str, timeout_seconds: float) -> None:
    """``client.connect()`` bounded by ``timeout_seconds``.

    The call runs on a daemon thread so a hung vCenter cannot also hang interpreter exit. On
    timeout the client is told to disconnect (best effort) and startup is refused; any error
    ``connect`` itself raises propagates unchanged."""
    outcome: list[BaseException] = []
    lock = threading.Lock()
    abandoned = False

    def run() -> None:
        try:
            client.connect()
        except BaseException as exc:  # handed to the caller below, never dropped
            outcome.append(exc)
            return
        with lock:
            late = abandoned
        if late:
            # Startup already gave up on this site: never leave a live session behind.
            with contextlib.suppress(Exception):
                client.disconnect()

    worker = threading.Thread(target=run, name=f"vcenter-connect-{site}", daemon=True)
    worker.start()
    worker.join(timeout_seconds)
    with lock:
        timed_out = worker.is_alive()
        if timed_out:
            abandoned = True
    if timed_out:
        # Releases a half-open session now; a connect that completes later disconnects itself.
        with contextlib.suppress(Exception):
            client.disconnect()
        raise VCenterConnectTimeoutError(
            "vCenter did not answer within the startup timeout",
            details={"site": site, "timeout_seconds": timeout_seconds},
        )
    if outcome:
        raise outcome[0]


@dataclass(frozen=True)
class SiteInfra:
    """One site's composed infrastructure."""

    site: str
    provider_kind: ProviderKind
    platform_adapters: tuple[Adapter, ...]
    stimulus_adapters: tuple[Adapter, ...]
    backend: SimulatedBackend
    """Provider truth plus the simulated rows (planted nodes, engines) of the site."""
    compute_receipts: Any
    client: VSphereClient | None = None


def screen_inventory_data(data: object) -> None:
    """Refuse an ESXi site whose credential is not a ``secret://`` reference, with a stable
    code, before the inventory model parses it. Only the site name is reported, never the
    value (invariant 8)."""
    sites = data.get("sites") if isinstance(data, dict) else None
    for site in sites if isinstance(sites, list) else []:
        if not isinstance(site, dict) or site.get("provider") != "esxi":
            continue
        esxi = site.get("esxi")
        vcenter = esxi.get("vcenter") if isinstance(esxi, dict) else None
        creds = vcenter.get("credentials") if isinstance(vcenter, dict) else None
        ref = creds.get("ref") if isinstance(creds, dict) else None
        if not (isinstance(ref, str) and ref.startswith("secret://")):
            raise DomainValidationError(
                "an ESXi site's vCenter credentials must be a secret:// reference",
                code="invalid_credential_reference",
                details={"site": str(site.get("name"))},
            )


def load_inventory_checked(text: str) -> Inventory:
    """Parse inventory YAML after the credential-reference screen."""
    data = load_yaml(text)  # kernel loader: size limit, no aliases, no duplicate keys
    screen_inventory_data(data)
    return Inventory.parse(data)


def validate_site_settings(inventory: Inventory, settings: Settings) -> None:
    """Refuse settings that name a site the inventory does not have as an ESXi site."""
    esxi = {s.name for s in inventory.sites if s.provider is ProviderKind.ESXI}
    known = {s.name for s in inventory.sites}
    for name in sorted(settings.esxi_sites):
        if name not in known:
            raise DomainValidationError(
                "esxi_sites names a site that is not in the inventory",
                code="unknown_esxi_site",
                details={"site": name},
            )
        if name not in esxi:
            raise DomainValidationError(
                "esxi_sites names a site whose provider is not esxi",
                code="not_an_esxi_site",
                details={"site": name},
            )


def approved_template_names(components: ComponentCatalog) -> tuple[str, ...]:
    """The vCenter template names the compiler asks for (``name:version``) for every approved
    catalog image: the template library the in-memory fake vCenter is seeded with."""
    return tuple(
        sorted(
            {
                COLLECTOR_TEMPLATE,
                *(
                    f"{image.name}:{image.version}"
                    for component in components.components()
                    for image in component.images
                    if image.status is ApprovalStatus.APPROVED
                ),
            }
        )
    )


def default_client_factory(
    clock: Clock,
    ids: IdFactory,
    env: Mapping[str, str] | None = None,
    *,
    templates: Iterable[str] = (),
) -> ClientFactory:
    """Choose the client per the site's settings, explicitly. The real client is built only
    on the two-key opt-in (already enforced by :class:`EsxiSiteSettings`), re-checked here."""

    def make(site: Site, setting: EsxiSiteSettings) -> VSphereClient:
        config = site.esxi
        if config is None:  # unreachable: the inventory enforces it
            raise DomainValidationError("esxi site has no esxi section", code="invalid_inventory")
        if setting.client == "pyvmomi":
            if not setting.allow_real_vcenter:
                raise DomainValidationError(
                    "the real vCenter client needs an explicit per-site opt-in",
                    code="real_vcenter_not_opted_in",
                    details={"site": site.name},
                )
            return PyVmomiClient(config, site=site.name, env=env)
        return FakeVSphereClient(config, site=site.name, ids=ids, templates=tuple(templates))

    return make


def build_site(
    site: Site,
    setting: EsxiSiteSettings,
    *,
    client_factory: ClientFactory,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    approve: _Approve,
    receipts: _MakeReceipts,
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    os_customizer: object | None = None,
) -> SiteInfra:
    """Build one site's adapters and backend."""
    if site.provider is ProviderKind.MOCK:
        provider = MockProvider(site=site.name, ids=ids)
        mock = build_mock_adapters(
            provider,
            clock=clock,
            ids=ids,
            audit=audit,
            approve=approve,
            receipts=receipts,
            os_customizer=os_customizer,
        )
        stimulus = build_stimulus_adapters(
            provider, clock=clock, ids=ids, audit=audit, approve=approve, receipts=receipts
        )
        return SiteInfra(
            site=site.name,
            provider_kind=ProviderKind.MOCK,
            platform_adapters=mock.adapters,
            stimulus_adapters=stimulus.adapters,
            backend=provider,
            compute_receipts=mock.compute.receipt_store,
        )
    # ProviderKind has exactly two members (a test pins that), so this is the ESXi site.
    client = client_factory(site, setting)
    # Fails closed: not vCenter, no VDS, credentials unresolved, or no answer in time.
    connect_with_timeout(client, site.name, connect_timeout_seconds)
    try:
        esxi = build_esxi_adapters(
            client,
            clock=clock,
            ids=ids,
            audit=audit,
            approve=approve,
            receipts=receipts,
            os_customizer=os_customizer,
        )
        overlay = MockProvider(site=site.name, ids=ids)
        backend = OverlayBackend(base=client.inventory, overlay=overlay)
        stimulus = build_stimulus_adapters(
            backend, clock=clock, ids=ids, audit=audit, approve=approve, receipts=receipts
        )
    except BaseException:
        client.disconnect()  # connected, but the site did not compose: do not leak the session
        raise
    return SiteInfra(
        site=site.name,
        provider_kind=ProviderKind.ESXI,
        platform_adapters=esxi.adapters,
        stimulus_adapters=stimulus.adapters,
        backend=backend,
        compute_receipts=esxi.compute.receipt_store,
        client=client,
    )


class MergedReceipts:
    """Read-only union of several receipt stores (one per site), in store order."""

    def __init__(self, stores: tuple[Any, ...]) -> None:
        self._stores = stores

    def receipts(self, *, adapter: str | None = None, reservation_id: str | None = None) -> Any:
        out: list[Any] = []
        for store in self._stores:
            out.extend(store.receipts(adapter=adapter, reservation_id=reservation_id))
        return tuple(out)


__all__ = [
    "DEFAULT_CONNECT_TIMEOUT_SECONDS",
    "ClientFactory",
    "MergedReceipts",
    "RangeNodeStore",
    "SiteInfra",
    "VCenterConnectTimeoutError",
    "approved_template_names",
    "build_site",
    "connect_with_timeout",
    "default_client_factory",
    "load_inventory_checked",
    "screen_inventory_data",
    "validate_site_settings",
]
