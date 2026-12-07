"""Parametrized unit tests for virtualization models and in-memory / sqlite stores (task T75)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    ConflictError,
    DomainValidationError,
    FixedClock,
    HealthStatus,
    InvariantViolationError,
)
from cyberrange.providers.esxi import (
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    MonitorPlatformMetadata,
    MonitorVm,
    VmPowerState,
    VmToolsStatus,
    VSphereMonitorSnapshot,
)
from cyberrange.virtualization import (
    InMemoryPlatformSnapshotStore,
    InMemoryVirtualizationPlatformStore,
    MetricGroups,
    PlatformKind,
    PlatformNotFoundError,
    PlatformProbeOutcome,
    PlatformRevisionConflictError,
    PlatformSnapshotRecord,
    PlatformSnapshotStore,
    PlatformSource,
    PlatformStatus,
    PlatformVisibility,
    SqlitePlatformSnapshotStore,
    SqliteVirtualizationPlatformStore,
    VirtualizationPlatform,
    VirtualizationPlatformStore,
)


def _sample_platform(
    platform_id: str = "vpl_000001",
    *,
    name: str = "lab-east vCenter",
    kind: PlatformKind = PlatformKind.VCENTER,
    source: PlatformSource = PlatformSource.CONNECTION,
    connection_id: str | None = "con_000001",
    linked_site: str | None = None,
    endpoint: str = "vcenter-east.lab.internal",
    simulated: bool = True,
) -> VirtualizationPlatform:
    now = FixedClock().now()
    return VirtualizationPlatform(
        id=platform_id,
        name=name,
        kind=kind,
        source=source,
        connection_id=connection_id,
        linked_site=linked_site,
        endpoint=endpoint,
        visibility=PlatformVisibility.PLATFORM_ADMINS,
        polling_interval_seconds=300,
        metric_groups=MetricGroups(),
        enabled=True,
        real_vcenter_opted_in=True,
        simulated=simulated,
        status=PlatformStatus.NO_DATA,
        last_probe=PlatformProbeOutcome(
            ok=True,
            status=HealthStatus.HEALTHY,
            reason="ok",
            latency_ms=12,
            product_version="8.0.2",
            api_type="VirtualCenter",
            simulated=simulated,
            observed_at=now,
        ),
        created_at=now,
        updated_at=now,
    )


def _sample_snapshot(
    platform_id: str = "vpl_000001",
    *,
    endpoint: str = "vcenter-east.lab.internal",
    vm_name: str = "web-01",
) -> PlatformSnapshotRecord:
    now = FixedClock().now()
    snapshot = VSphereMonitorSnapshot(
        platform=MonitorPlatformMetadata(
            endpoint=endpoint,
            api_type="VirtualCenter",
            product_version="8.0.2",
            product_name="VMware vCenter Server",
            instance_uuid="uuid-1",
            polled_at=now,
            simulated=True,
        ),
        datacenters=("dc-east",),
        resource_pool_count=2,
        clusters=(
            MonitorCluster(
                name="cluster-a",
                datacenter="dc-east",
                host_count=1,
                physical_cores=16,
                cpu_capacity_mhz=38_400,
                cpu_used_mhz=9_600,
                cpu_usage_percent=25.0,
                memory_capacity_mb=65_536,
                memory_used_mb=16_384,
                memory_usage_percent=25.0,
            ),
        ),
        hosts=(
            MonitorHost(
                name="esx-01.lab.internal",
                datacenter="dc-east",
                cluster="cluster-a",
                physical_cores=16,
                logical_threads=32,
                cpu_capacity_mhz=38_400,
                cpu_used_mhz=9_600,
                cpu_usage_percent=25.0,
                memory_total_mb=65_536,
                memory_used_mb=16_384,
                memory_usage_percent=25.0,
                running_vms=1,
                total_vms=1,
            ),
        ),
        datastores=(
            MonitorDatastore(
                name="vsan-01",
                datacenter="dc-east",
                datastore_type="vsan",
                capacity_bytes=1024**4,
                free_bytes=512 * 1024**3,
                used_bytes=512 * 1024**3,
                used_percent=50.0,
                clusters=("cluster-a",),
            ),
        ),
        vms=(
            MonitorVm(
                moid="vm-101",
                name=vm_name,
                power_state=VmPowerState.POWERED_ON,
                folder_path="/dc-east/vm/cyber-range/res_000001",
                datacenter="dc-east",
                cluster="cluster-a",
                host="esx-01.lab.internal",
                resource_pool="rp-1",
                vcpu=4,
                memory_mb=8192,
                storage_provisioned_bytes=40 * 1024**3,
                storage_used_bytes=20 * 1024**3,
                powered_on_since=DEFAULT_EPOCH,
                running_seconds=120,
                guest_os_family="linuxGuest",
                tools_status=VmToolsStatus.RUNNING,
                reservation_id="res_000001",
            ),
        ),
    )
    return PlatformSnapshotRecord(
        platform_id=platform_id,
        snapshot=snapshot,
        polled_at=now,
        duration_ms=35,
        partial=False,
    )


@pytest.fixture(params=["memory", "sqlite"])
def platform_store(request: pytest.FixtureRequest, tmp_path: Path) -> VirtualizationPlatformStore:
    if request.param == "memory":
        store: VirtualizationPlatformStore = InMemoryVirtualizationPlatformStore()
    else:
        store = SqliteVirtualizationPlatformStore(tmp_path / "virt.db")
    yield store
    store.close()


@pytest.fixture(params=["memory", "sqlite"])
def snapshot_store(request: pytest.FixtureRequest, tmp_path: Path) -> PlatformSnapshotStore:
    if request.param == "memory":
        store: PlatformSnapshotStore = InMemoryPlatformSnapshotStore()
    else:
        store = SqlitePlatformSnapshotStore(tmp_path / "virt.db")
    yield store
    store.close()


def test_model_validation_bounds_visibility_and_secret_screens() -> None:
    # Capacity metric group is always enabled.
    with pytest.raises(DomainValidationError) as exc_info:
        MetricGroups.parse({"capacity": False})
    assert exc_info.value.details["errors"][0]["type"] == "capacity_always_enabled"

    # Polling interval bounds 60..3600.
    for bad_interval in (59, 3601, 0, -10):
        with pytest.raises(DomainValidationError):
            _sample_platform().evolve(polling_interval_seconds=bad_interval)

    # Endpoint refuses scheme, path, and user info.
    for bad_ep in (
        "https://vc.lab.internal",
        "vc.lab.internal/sdk",
        "admin:pass@vc.lab.internal",
    ):
        with pytest.raises(DomainValidationError):
            _sample_platform().evolve(endpoint=bad_ep)

    # Visibility consistency with shared_with.
    with pytest.raises(DomainValidationError) as vis_err:
        _sample_platform().evolve(visibility=PlatformVisibility.SHARED, shared_with=())
    assert vis_err.value.details["errors"][0]["type"] == "shared_tenants_required"

    with pytest.raises(DomainValidationError) as vis_err2:
        _sample_platform().evolve(
            visibility=PlatformVisibility.PLATFORM_ADMINS,
            shared_with=("acme",),
        )
    assert vis_err2.value.details["errors"][0]["type"] == "shared_tenants_forbidden"

    shared = _sample_platform().evolve(
        visibility=PlatformVisibility.SHARED,
        shared_with=("globex", "acme", "acme"),
    )
    assert shared.shared_with == ("acme", "globex")
    assert shared.shares_vms_with_tenant("acme") is True
    assert shared.shares_vms_with_tenant("initech") is False

    # Secret-like text and secret:// references are rejected in platform name.
    with pytest.raises(DomainValidationError):
        _sample_platform().evolve(name="vc secret://vcenter/lab/prod")


def test_platform_store_crud_concurrency_uniqueness_and_ordering(
    platform_store: VirtualizationPlatformStore,
) -> None:
    p_b = _sample_platform("vpl_000002", name="Zulu vCenter", connection_id="con_000002")
    p_a = _sample_platform("vpl_000001", name="Alpha vCenter", connection_id="con_000001")
    inv = _sample_platform(
        "vpl_000003",
        name="mock-site",
        kind=PlatformKind.SIMULATED,
        source=PlatformSource.INVENTORY_SITE,
        connection_id=None,
        linked_site="mock-site",
        endpoint="mock-site.mock.internal",
        simulated=True,
    )

    platform_store.add(p_b)
    platform_store.add(p_a)
    platform_store.add(inv)

    assert [p.id for p in platform_store.list_all()] == [
        "vpl_000001",
        "vpl_000003",
        "vpl_000002",
    ]
    assert platform_store.get("vpl_000001") == p_a
    assert platform_store.find_by_connection("con_000002") == p_b
    assert platform_store.find_by_inventory_site("mock-site") == inv

    # Duplicate ID, connection, or inventory site is rejected.
    with pytest.raises(ConflictError) as dup_id:
        platform_store.add(p_a)
    assert dup_id.value.code == "platform_exists"

    with pytest.raises(ConflictError) as dup_conn:
        platform_store.add(
            _sample_platform("vpl_000099", name="Dup Conn", connection_id="con_000001")
        )
    assert dup_conn.value.code == "platform_connection_in_use"

    with pytest.raises(ConflictError) as dup_site:
        platform_store.add(inv.evolve(id="vpl_000098", name="dup-site"))
    assert dup_site.value.code == "inventory_site_platform_exists"

    # Optimistic concurrency update.
    updated = p_a.evolve(name="Alpha Updated", revision=2)
    platform_store.update(updated, expected_revision=1)
    assert platform_store.get("vpl_000001").name == "Alpha Updated"

    with pytest.raises(PlatformRevisionConflictError) as rev_err:
        platform_store.update(updated.evolve(name="Stale Write", revision=3), expected_revision=1)
    assert rev_err.value.code == "revision_conflict"

    # Delete and verify 404 on missing record.
    platform_store.delete("vpl_000002")
    assert platform_store.find("vpl_000002") is None
    with pytest.raises(PlatformNotFoundError):
        platform_store.get("vpl_000002")
    with pytest.raises(PlatformNotFoundError):
        platform_store.delete("vpl_000002")


def test_snapshot_store_put_replace_list_and_clean_delete(
    snapshot_store: PlatformSnapshotStore,
) -> None:
    assert snapshot_store.get("vpl_000001") is None
    assert snapshot_store.list_all() == ()

    s2 = _sample_snapshot("vpl_000002", endpoint="vc2.lab.internal", vm_name="db-01")
    s1 = _sample_snapshot("vpl_000001", endpoint="vc1.lab.internal", vm_name="web-01")
    snapshot_store.put(s2)
    snapshot_store.put(s1)

    assert [r.platform_id for r in snapshot_store.list_all()] == ["vpl_000001", "vpl_000002"]
    loaded = snapshot_store.get("vpl_000001")
    assert loaded == s1

    replaced = _sample_snapshot("vpl_000001", endpoint="vc1.lab.internal", vm_name="web-02")
    snapshot_store.put(replaced)
    got = snapshot_store.get("vpl_000001")
    assert got is not None and got.snapshot.vms[0].name == "web-02"

    snapshot_store.delete("vpl_000001")
    assert snapshot_store.get("vpl_000001") is None
    # Idempotent delete on absent platform_id.
    snapshot_store.delete("vpl_000001")


def test_sqlite_stores_survive_reopen_and_detect_tampering(tmp_path: Path) -> None:
    db_path = tmp_path / "durable.db"
    p_store = SqliteVirtualizationPlatformStore(db_path)
    s_store = SqlitePlatformSnapshotStore(db_path)

    p = _sample_platform("vpl_000010")
    s = _sample_snapshot("vpl_000010")
    p_store.add(p)
    s_store.put(s)
    p_store.close()
    s_store.close()

    # Reopen and verify exact round-trip.
    p_reopened = SqliteVirtualizationPlatformStore(db_path)
    s_reopened = SqlitePlatformSnapshotStore(db_path)
    assert p_reopened.get("vpl_000010") == p
    assert s_reopened.get("vpl_000010") == s
    p_reopened.close()
    s_reopened.close()

    # Tamper with indexed revision column -> detected as InvariantViolationError.
    raw_db = sqlite3.connect(str(db_path))
    raw_db.execute("UPDATE virtualization_platforms SET revision = 99 WHERE id = 'vpl_000010'")
    raw_db.commit()
    raw_db.close()

    p_tampered = SqliteVirtualizationPlatformStore(db_path)
    with pytest.raises(InvariantViolationError) as p_err:
        p_tampered.get("vpl_000010")
    assert p_err.value.code == "virtualization_platform_corrupt"
    p_tampered.close()

    # Tamper with snapshot document platform_id -> detected as InvariantViolationError.
    raw_db = sqlite3.connect(str(db_path))
    doc_str = raw_db.execute(
        "SELECT document FROM virtualization_snapshots WHERE platform_id = 'vpl_000010'"
    ).fetchone()[0]
    tampered_doc = json.loads(doc_str)
    tampered_doc["platform_id"] = "vpl_999999"
    raw_db.execute(
        "UPDATE virtualization_snapshots SET document = ? WHERE platform_id = 'vpl_000010'",
        (json.dumps(tampered_doc),),
    )
    raw_db.commit()
    raw_db.close()

    s_tampered = SqlitePlatformSnapshotStore(db_path)
    with pytest.raises(InvariantViolationError) as s_err:
        s_tampered.get("vpl_000010")
    assert s_err.value.code == "virtualization_snapshot_corrupt"
    s_tampered.close()
