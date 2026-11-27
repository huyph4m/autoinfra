"""T30: ESXi (vCenter + VDS) sites composed through the API root.

Everything runs on :class:`FakeVSphereClient` (or a recording stub standing in for the real
client); no test contacts a vCenter.
"""

from __future__ import annotations

import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from cyberrange.adapters.backend import OverlayBackend, SiteRoutedBackend
from cyberrange.api import Services, Settings, build_services
from cyberrange.api.settings import EsxiSiteSettings
from cyberrange.domain import (
    DEFAULT_EPOCH,
    DomainValidationError,
    FixedClock,
    SequentialIdFactory,
)
from cyberrange.evidence import verify_package_zip
from cyberrange.inventory import sample_inventory, sample_inventory_text
from cyberrange.providers.esxi import COLLECTOR_TEMPLATE, FakeVSphereClient, PyVmomiClient

from .conftest import (
    ADMIN,
    BIG_QUOTA,
    OPERATOR,
    OTHER_TENANT,
    TENANT,
    TRAINER,
    Env,
    MakeEnv,
    approve_run,
    approved_revision,
    reservation,
    resolve,
)

ESXI_SITE = "lab-east"


def esxi_inventory_file(tmp_path: Path, *, mixed: bool = False) -> Path:
    data = sample_inventory("esxi").to_data()
    if mixed:
        mock = sample_inventory("mock").to_data()
        mock["sites"][0]["network"]["ip_pools"].append(
            {
                "name": "access",
                "prefix": "10.83.0.0/16",
                "plane": "access",
                "shared": True,
                "min_prefix_length": 24,
                "max_prefix_length": 29,
            }
        )
        data["sites"] = [*mock["sites"], *data["sites"]]
    path = tmp_path / "inventory.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def esxi_settings(tmp_path: Path, **extra: Any) -> Settings:
    return Settings(
        identity="test_headers",
        job_executor="inline",
        inventory_file=esxi_inventory_file(tmp_path, mixed=extra.pop("mixed", False)),
        tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
        **extra,
    )


def esxi_active_range(env: Env, *, site: str = ESXI_SITE) -> tuple[dict[str, Any], str]:
    """revision -> approved reservation -> (collector VM) -> provisioned range on ``site``.

    KNOWN GAP (reported with T30): the compiler never emits a compute step for a topology's
    collector node, but the ESXi telemetry adapter attaches to a collector *VM* that must
    already exist in the reservation (``docs/providers/esxi.md``: "cloned by the compute
    adapter"). Until the compiler plans that clone, this helper stands the VM in with the
    fake vCenter's test seeding, tagged to the reservation exactly as a clone would be."""
    api = env.api
    revision = approved_revision(api)
    held = reservation(api, revision["id"], env)
    assert held["site"] == site
    client = env.services.sites[site].client
    assert isinstance(client, FakeVSphereClient)
    client.plant_owned(
        kind="vm",
        name="collector",
        reservation_id=held["id"],
        tenant=TENANT,
        annotation=held["id"],
        attributes={"template": COLLECTOR_TEMPLATE},
    )
    job = api.job_of(api.post("/ranges", TRAINER, {"reservation_id": held["id"]}), TRAINER)
    assert job["result"]["state"] == "active", job
    return held, job["result"]["range_id"]


@pytest.fixture
def esxi_env(make_env: MakeEnv, tmp_path: Path) -> Env:
    return make_env(settings=esxi_settings(tmp_path))


# ------------------------------------------------------------------ acceptance 1


def test_esxi_range_provisions_runs_and_tears_down(esxi_env: Env, tmp_path: Path) -> None:
    env, api = esxi_env, esxi_env.api
    infra = env.services.sites[ESXI_SITE]
    client = infra.client
    assert isinstance(client, FakeVSphereClient)  # the default: never the real client
    shared_before = client.inventory(None)

    held, range_id = esxi_active_range(env)
    owned = client.inventory(held["id"])
    assert {r.kind for r in owned} >= {"vm", "portgroup", "folder", "resource_pool"}
    # the only thing reconcile calls foreign is the stand-in collector VM, which no receipt
    # records (never destroyed outside the manifest, invariant 3); everything built through
    # the adapters matches its receipts
    report = api.post(f"/ranges/{range_id}/reconcile", OPERATOR).json()
    assert [o["name"] for o in report["orphans"]] == ["collector"] and not report["missing"]

    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    requested = api.post(
        "/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id, "seed": 7}
    )
    assert requested.status_code == 201, requested.text
    run = approve_run(api, requested.json())
    job = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert job["status"] == "succeeded", job
    assert job["result"]["state"] == "closed" and job["result"]["validity"] == "valid"

    exported = api.get(f"/runs/{run['id']}/evidence/export", ADMIN)
    assert exported.status_code == 200
    archive = tmp_path / "evidence.zip"
    archive.write_bytes(exported.content)
    assert verify_package_zip(archive).ok
    assert "package.json" in zipfile.ZipFile(archive).namelist()

    torn = api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
    assert torn["status"] == "succeeded", torn
    assert torn["result"]["state"] == "archived" and torn["result"]["reconciliation"]["clean"]
    # only the reservation's objects were removed; shared infrastructure is untouched, and
    # the distributed switch itself was never modified (amendment A1)
    assert client.inventory(held["id"]) == ()
    assert client.inventory(None) == shared_before
    assert client.vds_mutations() == ()
    assert env.services.provider.inventory(held["id"]) == ()


def test_esxi_snapshot_receipts_come_from_the_site_receipt_store(esxi_env: Env) -> None:
    env = esxi_env
    held, _ = esxi_active_range(env)
    receipts = env.services.compute_receipts.receipts(reservation_id=held["id"])
    assert any(r.operation == "compute.workload.snapshot" for r in receipts)


# ------------------------------------------------------------------ acceptance 3


def test_mixed_inventory_composes_both_sites(make_env: MakeEnv, tmp_path: Path) -> None:
    env = make_env(settings=esxi_settings(tmp_path, mixed=True))
    sites = env.services.sites
    assert set(sites) == {"mock-1", ESXI_SITE}
    assert sites["mock-1"].client is None and sites[ESXI_SITE].client is not None
    for name, infra in sites.items():
        assert {a.site for a in infra.platform_adapters} == {name}
        assert {a.site for a in infra.stimulus_adapters} == {name}
    assert isinstance(env.services.provider, SiteRoutedBackend)
    assert env.services.provider.sites == ("lab-east", "mock-1")


def test_mixed_inventory_provisions_on_the_esxi_site_while_mock_is_idle(
    make_env: MakeEnv, tmp_path: Path
) -> None:
    env = make_env(settings=esxi_settings(tmp_path, mixed=True))
    api = env.api
    held, range_id = esxi_active_range(env)
    assert env.services.sites[ESXI_SITE].backend.inventory(held["id"])
    assert env.services.sites["mock-1"].backend.inventory(held["id"]) == ()
    torn = api.job_of(api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)
    assert torn["status"] == "succeeded", torn


def test_mixed_inventory_run_uses_the_adapters_of_the_runs_own_site(
    make_env: MakeEnv, tmp_path: Path
) -> None:
    """Both sites register stimulus adapters under the same names; the run controller must
    pick the one bound to the run's site (never the other site's)."""
    env = make_env(settings=esxi_settings(tmp_path, mixed=True))
    api = env.api
    held, range_id = esxi_active_range(env)
    plan = resolve(api, held["id"])
    env.clock.set(DEFAULT_EPOCH + timedelta(days=1))
    run = approve_run(
        api,
        api.post(
            "/runs", TRAINER, {"stimulus_plan_id": plan["plan_id"], "range_id": range_id}
        ).json(),
    )
    job = api.job_of(api.post(f"/runs/{run['id']}/start", TRAINER), TRAINER)
    assert job["status"] == "succeeded" and job["result"]["validity"] == "valid", job
    # the simulated engines lived on the ESXi site's overlay, none on the mock site
    assert env.services.sites["mock-1"].backend.inventory(held["id"]) == ()


def test_mock_only_behaviour_is_unchanged(env: Env) -> None:
    from .conftest import active_range

    assert set(env.services.sites) == {"mock-1"}
    _, held, range_id = active_range(env.api, env)
    assert held["site"] == "mock-1"
    assert env.services.provider.inventory(held["id"])
    assert (
        env.api.job_of(env.api.post(f"/ranges/{range_id}/teardown", TRAINER, {}), TRAINER)[
            "result"
        ]["state"]
        == "archived"
    )
    assert env.services.provider.inventory() == ()


# ------------------------------------------------------------------ acceptance 2


def test_pyvmomi_without_the_explicit_opt_in_is_refused() -> None:
    with pytest.raises(DomainValidationError) as raised:
        EsxiSiteSettings(client="pyvmomi")
    assert raised.value.code == "real_vcenter_not_opted_in"
    with pytest.raises(DomainValidationError) as raised:
        Settings(esxi_sites={ESXI_SITE: {"client": "pyvmomi"}})  # type: ignore[dict-item]
    assert raised.value.code == "real_vcenter_not_opted_in"
    with pytest.raises(DomainValidationError) as raised:
        EsxiSiteSettings(client="fake", allow_real_vcenter=True)  # a half-set opt-in
    assert raised.value.code == "invalid_settings"


def test_opt_in_for_a_site_that_is_not_esxi_or_not_in_the_inventory_is_refused(
    tmp_path: Path,
) -> None:
    opted = EsxiSiteSettings(client="pyvmomi", allow_real_vcenter=True)
    for name, code in (("mock-1", "not_an_esxi_site"), ("nowhere", "unknown_esxi_site")):
        settings = esxi_settings(tmp_path, mixed=True, esxi_sites={name: opted})
        with pytest.raises(DomainValidationError) as raised:
            build_services(settings, clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory())
        assert raised.value.code == code


def test_a_non_secret_credential_is_refused_at_startup(tmp_path: Path) -> None:
    text = sample_inventory_text("esxi").replace(
        '{ref: "secret://sites/lab-east/vcenter-service-account"}', '{ref: "hunter2-not-a-ref"}'
    )
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")
    opted = {ESXI_SITE: EsxiSiteSettings(client="pyvmomi", allow_real_vcenter=True)}
    for esxi_sites in ({}, opted):  # refused whichever client the site would use
        with pytest.raises(DomainValidationError) as raised:
            build_services(Settings(inventory_file=path, esxi_sites=esxi_sites))
        assert raised.value.code == "invalid_credential_reference"
        assert "hunter2" not in str(raised.value) and "hunter2" not in repr(raised.value.details)


def test_real_client_is_built_only_on_opt_in_and_resolves_credentials_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real client class is selected for an opted-in site; with no credentials in the
    environment it refuses to start before any connection is attempted."""
    for name in list(__import__("os").environ):
        if name.startswith("CR_SECRET_"):
            monkeypatch.delenv(name)
    settings = esxi_settings(
        tmp_path, esxi_sites={ESXI_SITE: {"client": "pyvmomi", "allow_real_vcenter": True}}
    )
    built: list[Any] = []
    original = PyVmomiClient.__init__

    def recording_init(self: PyVmomiClient, *args: Any, **kwargs: Any) -> None:
        original(self, *args, **kwargs)
        built.append(self)

    monkeypatch.setattr(PyVmomiClient, "__init__", recording_init)
    with pytest.raises(Exception) as raised:
        build_services(settings, clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory())
    assert built and raised.value.code == "credential_unresolved"  # type: ignore[attr-defined]
    details = raised.value.details  # type: ignore[attr-defined]
    assert details["expected_env"]  # names the variables, never a value


def test_a_site_without_settings_uses_the_fake_never_the_real_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("the real client must not be constructed")

    monkeypatch.setattr(PyVmomiClient, "__init__", forbidden)
    services = build_services(
        esxi_settings(tmp_path), clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory()
    )
    assert isinstance(services.sites[ESXI_SITE].client, FakeVSphereClient)
    services.close()


def test_a_failing_client_connect_refuses_to_start(tmp_path: Path) -> None:
    def broken(site: Any, setting: Any) -> Any:
        return FakeVSphereClient(
            site.esxi, site=site.name, ids=SequentialIdFactory(), present_vds=False
        )

    with pytest.raises(Exception) as raised:
        build_services(
            esxi_settings(tmp_path),
            clock=FixedClock(DEFAULT_EPOCH),
            ids=SequentialIdFactory(),
            client_factory=broken,
        )
    assert raised.value.code == "vds_not_found"  # type: ignore[attr-defined]


def test_settings_from_env_opt_in_is_explicit_per_site() -> None:
    settings = Settings.from_env({"CYBERRANGE_ESXI_REAL_SITES": "lab-east, lab-west"})
    assert {k: v.client for k, v in settings.esxi_sites.items()} == {
        "lab-east": "pyvmomi",
        "lab-west": "pyvmomi",
    }
    assert all(v.allow_real_vcenter for v in settings.esxi_sites.values())
    assert Settings.from_env({}).esxi_sites == {}


# ------------------------------------------------------------------ overlay backend safety


def test_overlay_backend_never_mutates_infrastructure_rows(tmp_path: Path) -> None:
    services = build_services(
        esxi_settings(tmp_path),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    backend = services.sites[ESXI_SITE].backend
    assert isinstance(backend, OverlayBackend)
    template = next(r for r in backend.inventory() if r.kind == "template")
    for action in (lambda: backend.remove(template.id), lambda: backend.replace(template)):
        with pytest.raises(DomainValidationError) as raised:
            action()
        assert raised.value.code == "infrastructure_object_read_only"
    assert backend.find(template.id) == template
    services.close()


# ------------------------------------------------------------------ T29 nit 1


@pytest.mark.parametrize("mixed", [False, True])
def test_build_services_wires_the_same_poc_guard_into_controller_and_lifecycle(
    tmp_path: Path, mixed: bool
) -> None:
    for settings in (Settings(job_executor="inline"), esxi_settings(tmp_path, mixed=mixed)):
        services: Services = build_services(
            settings, clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory()
        )
        assert services.poc_guard is not None
        assert services.controller._poc_guard is services.poc_guard
        assert services.lifecycle._poc_guard is services.poc_guard
        services.close()
