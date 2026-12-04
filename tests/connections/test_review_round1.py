"""T46 review round 1: unknown secret version, reference namespaces, probe cap, rights-first."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from cyberrange.adapters import ConnectionRef, ProbeResult, ProbeTarget
from cyberrange.adapters.mock import MockComputeAdapter
from cyberrange.connections import ConnectionPermissionError, SecretUnresolvedError, probe
from cyberrange.domain import ConflictError, FixedClock, HealthStatus, NotFoundError

from .conftest import ADMIN, ADMIN_B, MARKER, OTHER, REF, ROOT, TENANT, VIEWER, Harness


def test_an_unknown_secret_version_is_refused_before_any_adapter_call(h: Harness) -> None:
    cid = h.vcenter()
    called: list[int] = []

    class Spy(MockComputeAdapter):
        def probe(self, target: ProbeTarget | None = None, **_: Any) -> ProbeResult:
            called.append(1)
            raise AssertionError("no adapter call expected")

    h.service.adapters = {"vcenter": Spy}  # type: ignore[dict-item]
    ref = ConnectionRef(connection_id=cid, connection_type="vcenter", secret_version=9)
    with pytest.raises(ConflictError) as err:
        h.service.target_for(ref, tenant=TENANT, new_launch=True)
    assert err.value.code == "connection_secret_version_unknown"
    assert err.value.details == {"connection_id": cid, "secret_version": 9}
    assert MARKER not in str(err.value.to_dict())
    assert called == []
    # teardown path fails closed as well
    with pytest.raises(ConflictError):
        h.service.target_for(ref, tenant=TENANT, new_launch=False)


def test_a_type_without_credentials_still_resolves_any_version(h: Harness) -> None:
    cid = h.simulated()
    ref = ConnectionRef(connection_id=cid, connection_type="simulated", secret_version=1)
    assert h.service.target_for(ref, tenant=TENANT, new_launch=True).credential is None


# ------------------------------------------------------------ reference namespaces


FOREIGN = "secret://tenants/globex/vcenter"
PLATFORM_REF = "secret://platform/vcenter"


def _missing_error(h: Harness) -> dict[str, Any]:
    with pytest.raises(SecretUnresolvedError) as missing:
        h.service.rotate(ADMIN, h.vcenter(), new_ref="secret://tenants/acme/never-provisioned")
    return missing.value.to_dict()


def test_a_foreign_reference_on_create_looks_like_a_missing_one(h: Harness) -> None:
    h.secrets.put(FOREIGN, MARKER)
    with pytest.raises(SecretUnresolvedError) as err:
        h.vcenter(credential=FOREIGN, name="x")
    assert err.value.code == "secret_unresolved"
    assert err.value.details["reason"] == "no such secret"  # the in-memory store's own wording
    assert MARKER not in str(err.value.to_dict())
    assert h.service.list_for(ADMIN) == ()


def test_a_foreign_reference_on_update_ca_ref_is_refused(h: Harness) -> None:
    cid = h.vcenter()
    with pytest.raises(SecretUnresolvedError):
        h.service.update(ADMIN, cid, ca_ref=FOREIGN)
    h.service.update(ADMIN, cid, ca_ref="secret://tenants/acme/ca")


def test_a_foreign_reference_on_rotate_looks_like_a_missing_one(h: Harness) -> None:
    h.secrets.put(FOREIGN, MARKER)
    cid = h.vcenter()
    with pytest.raises(SecretUnresolvedError) as foreign:
        h.service.rotate(ADMIN, cid, new_ref=FOREIGN)
    with pytest.raises(SecretUnresolvedError) as missing:
        h.service.rotate(ADMIN, cid, new_ref="secret://tenants/acme/nope")
    f, m = foreign.value.to_dict(), missing.value.to_dict()
    assert f["code"] == m["code"]
    assert f["details"]["reason"] == m["details"]["reason"]
    assert len(h.service.get(ADMIN, cid)[0].credentials) == 1


def test_a_tenant_cannot_use_another_tenants_reference_from_either_side(h: Harness) -> None:
    h.secrets.put("secret://tenants/acme/vcenter", MARKER)
    with pytest.raises(SecretUnresolvedError):
        h.vcenter(ADMIN_B, credential="secret://tenants/acme/vcenter", name="steal")


def test_platform_connections_use_platform_references_only(h: Harness) -> None:
    h.secrets.put(PLATFORM_REF, MARKER)
    from cyberrange.connections import ConnectionScope

    with pytest.raises(SecretUnresolvedError):
        h.vcenter(ROOT, scope=ConnectionScope.PLATFORM, credential=REF, name="p1")
    cid = h.vcenter(ROOT, scope=ConnectionScope.PLATFORM, credential=PLATFORM_REF, name="p2")
    with pytest.raises(SecretUnresolvedError):
        h.service.rotate(ROOT, cid, new_ref=REF)
    h.secrets.put(PLATFORM_REF, MARKER, 2)
    h.service.rotate(ROOT, cid, new_ref=PLATFORM_REF)


def test_the_error_for_a_missing_reference_is_the_same_shape(h: Harness) -> None:
    assert _missing_error(h)["code"] == "secret_unresolved"
    assert OTHER == "globex"


# ----------------------------------------------------------------- probe capacity


def test_forty_hanging_probes_never_exceed_the_cap(h: Harness) -> None:
    release = threading.Event()
    lock = threading.Lock()
    running = 0
    peak = 0

    class Hangs(MockComputeAdapter):
        def probe(self, target: ProbeTarget | None = None, **_: Any) -> ProbeResult:
            nonlocal running, peak
            with lock:
                running += 1
                peak = max(peak, running)
            release.wait(10)
            with lock:
                running -= 1
            raise AssertionError("unreachable")

    clock = FixedClock()
    target = ProbeTarget(
        ref=ConnectionRef(connection_id="con_000001", connection_type="simulated"),
        endpoint=None,
        settings={},
        tls_verify=True,
        ca_ref=None,
        credential=None,
    )
    adapter = Hangs.__new__(Hangs)
    results: list[ProbeResult] = []
    try:
        for _ in range(40):
            results.append(probe.run_probe(adapter, target, timeout_seconds=0.05, clock=clock))
        assert peak <= probe.MAX_CONCURRENT_PROBES
        reasons = [r.reason for r in results]
        assert reasons.count("timeout") == probe.MAX_CONCURRENT_PROBES
        assert reasons.count("probe_capacity") == 40 - probe.MAX_CONCURRENT_PROBES
        assert all(r.status is HealthStatus.DOWN for r in results)
    finally:
        release.set()
    # slots come back once the adapters return
    for _ in range(200):
        with lock:
            if running == 0:
                break
        threading.Event().wait(0.01)
    assert probe._SLOTS.acquire(blocking=False)
    probe._SLOTS.release()


# ------------------------------------------------------------ rights before visibility


def test_no_existence_oracle_for_a_caller_without_rights(h: Harness) -> None:
    cid = h.vcenter()
    calls = (
        lambda i: h.service.get(VIEWER, i),
        lambda i: h.service.select_for_launch(VIEWER, i),
        lambda i: h.service.update(VIEWER, i, description="x"),
        lambda i: h.service.delete(VIEWER, i),
        lambda i: h.service.rotate(VIEWER, i),
        lambda i: h.service.test(VIEWER, i),
    )
    for call in calls:
        with pytest.raises(ConnectionPermissionError) as existing:
            call(cid)
        with pytest.raises(ConnectionPermissionError) as missing:
            call("con_999999")
        assert existing.value.to_dict() == missing.value.to_dict()
    with pytest.raises(NotFoundError):  # a caller with rights still gets the plain 404
        h.service.get(ADMIN_B, cid)
