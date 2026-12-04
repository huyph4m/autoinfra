"""``ConnectionService.probe_as_system`` / ``target_as_system`` and the scheduler thread."""

from __future__ import annotations

import logging
import threading

import pytest

from cyberrange.connections import ConnectionScope, SecretUnresolvedError
from cyberrange.domain import HealthStatus, NotFoundError
from cyberrange.integrations import HealthScheduler, SchedulerThread

from .conftest import ADMIN, MARKER, ROOT, Harness, build

REF = "secret://tenants/acme/vc1"


def _vcenter(h: Harness, **kw: object) -> str:
    body = {
        "name": "vc1",
        "connection_type": "vcenter",
        "endpoint": "vc1.lab.example:443",
        "settings": {"username": "svc-cyberrange"},
        "credential": REF,
        **kw,
    }
    return h.connections.create(ADMIN, **body).id  # type: ignore[arg-type]


def test_probe_as_system_probes_without_a_principal_and_never_leaks_the_secret(
    h: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    cid = _vcenter(h)
    h.adapter.push(cid, "raise")
    seen = [h.connections.probe_as_system(cid)]  # adapter raises: sanitised
    seen.append(h.connections.probe_as_system(cid))
    assert seen[0].reason == "probe_error" and seen[1].status is HealthStatus.HEALTHY
    target = h.connections.target_as_system(cid)
    assert target.credential is not None and target.credential() == MARKER  # lazily, by the adapter
    text = (
        "".join(r.to_json() for r in seen)
        + repr(target)
        + "".join(r.getMessage() for r in caplog.records)
    )
    assert MARKER not in text and "vc1.lab.example" not in text
    assert not any(MARKER in e.model_dump_json() for e in h.audit.events)


def test_probe_as_system_keeps_the_guards(h: Harness) -> None:
    cid = _vcenter(h)
    # a reference outside the connection's namespace is refused like an unresolved one
    stored = h.connections.store.get(cid)
    from cyberrange.connections import CredentialVersion
    from cyberrange.domain import SecretRef

    foreign = SecretRef.parse({"ref": "secret://tenants/globex/vc1"})
    h.connections.store.update(
        stored.evolve(credentials=(CredentialVersion(version=1, ref=foreign),)),
        expected_revision=stored.revision,
    )
    result = h.connections.probe_as_system(cid)
    assert (result.status, result.reason) == (HealthStatus.DOWN, "credential_unresolved")
    with pytest.raises(SecretUnresolvedError) as err:
        h.connections.target_as_system(cid)
    assert err.value.code == "secret_unresolved" and MARKER not in str(err.value)
    # unknown or malformed IDs are the one not-found
    for bad in ("con_missing", "garbage"):
        with pytest.raises(NotFoundError):
            h.connections.probe_as_system(bad)
        with pytest.raises(NotFoundError):
            h.connections.target_as_system(bad)


def test_probe_as_system_reaches_platform_connections_nobody_is_shared_with(h: Harness) -> None:
    cid = h.connections.create(
        ROOT, name="plat", connection_type="simulated", scope=ConnectionScope.PLATFORM
    ).id
    assert h.connections.probe_as_system(cid).status is HealthStatus.HEALTHY


def test_probe_as_system_honours_the_probe_cap(h: Harness, monkeypatch: pytest.MonkeyPatch) -> None:
    import cyberrange.connections.probe as probe

    cid = h.sim()
    monkeypatch.setattr(probe, "_SLOTS", threading.BoundedSemaphore(1))
    assert probe._SLOTS.acquire(blocking=False)  # the only slot is taken
    result = h.connections.probe_as_system(cid)
    assert (result.status, result.reason) == (HealthStatus.DOWN, "probe_capacity")


def test_scheduler_thread_ticks_and_stops_with_fake_sleep(tmp_path) -> None:  # type: ignore[no-untyped-def]
    h = build(tmp_path, "memory")
    cid = h.sim()
    ticked = threading.Event()
    proceed = threading.Event()
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        ticked.set()
        proceed.wait(5)  # hold the loop here until the test lets it go

    runner = SchedulerThread(HealthScheduler(h.health), period_seconds=2.5, sleep=fake_sleep)
    runner.start()
    assert ticked.wait(10)  # one tick has run before the first sleep
    assert h.store.find(cid) is not None and sleeps == [2.5]
    proceed.set()
    assert runner.stop(join_seconds=10) is True and not runner.alive
