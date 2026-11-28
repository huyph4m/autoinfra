"""T32 item 5 (T30 nits 5-7): startup connect timeout and cleanup after a part-way failure, a
run on the mock site of a mixed inventory, and the provider-kind tripwire that stands in for
the removed ``unsupported_site_provider`` branch."""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from cyberrange.api import Settings, build_services
from cyberrange.api.sites import VCenterConnectTimeoutError, connect_with_timeout
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.inventory import ProviderKind, sample_inventory
from cyberrange.providers.esxi import FakeVSphereClient

from .conftest import BIG_QUOTA, OTHER_TENANT, TENANT, TRAINER, MakeEnv, approve_run, resolve
from .test_esxi_composition import esxi_active_range, esxi_settings


def test_provider_kind_has_exactly_the_kinds_build_site_handles() -> None:
    """``build_site`` treats every non-mock site as ESXi. Adding a provider kind must make
    someone revisit it, so this fails until they do."""
    assert set(ProviderKind) == {ProviderKind.MOCK, ProviderKind.ESXI}


def test_build_site_has_no_unreachable_provider_branch() -> None:
    import cyberrange.api.sites as sites

    assert "unsupported_site_provider" not in Path(sites.__file__).read_text("utf-8")


# --------------------------------------------------------------------------- connect timeout


class HangingClient:
    """A vCenter that never answers ``connect``."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.disconnected = 0

    def connect(self) -> Any:
        self.release.wait(timeout=30)

    def disconnect(self) -> None:
        self.disconnected += 1


class LateClient:
    """A vCenter that answers ``connect`` only after startup has given up."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.finished = threading.Event()
        self.connected = False

    def connect(self) -> Any:
        self.release.wait(timeout=30)
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False
        if self.release.is_set():
            self.finished.set()


def test_a_connect_that_completes_after_the_timeout_leaves_no_live_session() -> None:
    client = LateClient()
    with pytest.raises(VCenterConnectTimeoutError):
        connect_with_timeout(client, "lab-east", 0.2)  # type: ignore[arg-type]
    client.release.set()
    assert client.finished.wait(timeout=5), "the late connect never disconnected itself"
    assert client.connected is False


def test_a_hung_vcenter_connect_is_refused_after_the_timeout() -> None:
    client = HangingClient()
    started = time.monotonic()
    with pytest.raises(VCenterConnectTimeoutError) as raised:
        connect_with_timeout(client, "lab-east", 0.2)  # type: ignore[arg-type]
    client.release.set()
    assert time.monotonic() - started < 5
    assert raised.value.code == "vcenter_connect_timeout"
    assert raised.value.details["site"] == "lab-east"
    assert client.disconnected >= 1  # the late completion may disconnect once more


def test_connect_errors_propagate_unchanged_within_the_timeout() -> None:
    client = FakeVSphereClient(
        sample_inventory("esxi").sites[0].esxi,
        site="lab-east",
        ids=SequentialIdFactory(),
        present_vds=False,
    )
    with pytest.raises(Exception) as raised:
        connect_with_timeout(client, "lab-east", 5)
    assert raised.value.code == "vds_not_found"  # type: ignore[attr-defined]


def test_startup_with_a_hung_vcenter_refuses_to_start(tmp_path: Path) -> None:
    client = HangingClient()

    def factory(site: Any, setting: Any) -> Any:
        return client

    with pytest.raises(VCenterConnectTimeoutError):
        build_services(
            esxi_settings(tmp_path),
            clock=FixedClock(DEFAULT_EPOCH),
            ids=SequentialIdFactory(),
            client_factory=factory,
            connect_timeout_seconds=0.2,
        )
    client.release.set()


# ------------------------------------------------------------- cleanup after partial failure


class TrackedClient(FakeVSphereClient):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.disconnects = 0

    def disconnect(self) -> None:
        self.disconnects += 1
        super().disconnect()


def _two_esxi_sites(tmp_path: Path) -> Settings:
    data = sample_inventory("esxi").to_data()
    second = yaml.safe_load(yaml.safe_dump(data["sites"][0]))
    second["name"] = "lab-west"
    data["sites"].append(second)
    path = tmp_path / "two.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return Settings(
        identity="test_headers",
        job_executor="inline",
        inventory_file=path,
        tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
    )


def test_a_failure_on_a_later_site_disconnects_the_clients_already_connected(
    tmp_path: Path,
) -> None:
    made: dict[str, TrackedClient] = {}

    def factory(site: Any, setting: Any) -> Any:
        client = TrackedClient(
            site.esxi,
            site=site.name,
            ids=SequentialIdFactory(),
            present_vds=site.name != "lab-west",  # the second site fails to connect
        )
        made[site.name] = client
        return client

    with pytest.raises(Exception) as raised:
        build_services(
            _two_esxi_sites(tmp_path),
            clock=FixedClock(DEFAULT_EPOCH),
            ids=SequentialIdFactory(),
            client_factory=factory,
        )
    assert raised.value.code == "vds_not_found"  # type: ignore[attr-defined]
    assert set(made) == {"lab-east", "lab-west"}
    assert made["lab-east"].disconnects == 1  # connected, then released on the failure


def test_a_failure_after_a_site_connected_disconnects_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The failure is inside the site's own composition, after ``connect`` succeeded."""
    import cyberrange.api.sites as sites

    made: list[TrackedClient] = []

    def factory(site: Any, setting: Any) -> Any:
        client = TrackedClient(site.esxi, site=site.name, ids=SequentialIdFactory())
        made.append(client)
        return client

    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("adapter composition failed")

    monkeypatch.setattr(sites, "build_esxi_adapters", boom)
    with pytest.raises(RuntimeError, match="adapter composition failed"):
        build_services(
            esxi_settings(tmp_path),
            clock=FixedClock(DEFAULT_EPOCH),
            ids=SequentialIdFactory(),
            client_factory=factory,
        )
    assert [c.disconnects for c in made] == [1]


# ------------------------------------------------------- mixed inventory, run on the mock site


def _mixed_mock_first(tmp_path: Path) -> Settings:
    """Mock site first in placement order (sites sort by name), ESXi site second."""
    settings = esxi_settings(tmp_path, mixed=True)
    path = Path(str(settings.inventory_file))
    data = yaml.safe_load(path.read_text("utf-8"))
    for site in data["sites"]:
        if site["provider"] == "esxi":
            site["name"] = "zz-esxi"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return settings


def test_mixed_inventory_run_on_the_mock_site_uses_the_mock_sites_adapters(
    make_env: MakeEnv, tmp_path: Path
) -> None:
    env = make_env(settings=_mixed_mock_first(tmp_path))
    api = env.api
    held, range_id = esxi_active_range(env, site="mock-1")
    assert held["site"] == "mock-1"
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
    sites = env.services.sites
    assert sites["mock-1"].backend.inventory(held["id"])  # the engines ran on the mock site
    assert sites["zz-esxi"].backend.inventory(held["id"]) == ()  # and left the ESXi site alone


def test_an_esxi_reservation_counts_the_collector_vm_in_its_compute_demand(
    make_env: MakeEnv, tmp_path: Path
) -> None:
    """T32 item 6: on an ESXi site the collector VM the compiler clones is capacity the
    reservation holds (a mock reservation of the same revision does not hold it)."""
    from cyberrange.compiler import total_compute
    from cyberrange.compiler.realize import collector_capacity
    from cyberrange.domain import NodeType

    env = make_env(settings=esxi_settings(tmp_path))
    held, _range_id = esxi_active_range(env)
    revision = env.services.revisions.get(held["topology_revision_id"])
    collectors = [n for n in revision.topology.nodes if n.type is NodeType.COLLECTOR]
    assert collectors, "the inline-dut template has a collector"
    base = total_compute(revision.topology)  # site-agnostic: no collector VM
    expected = base
    for node in collectors:
        expected = expected.plus(collector_capacity(node))
    stored = env.services.reservations.get(held["id"]).compute
    assert stored == expected and stored.vcpu > base.vcpu
