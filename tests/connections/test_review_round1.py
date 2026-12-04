"""T46 review round 1: unknown secret version, reference namespaces, probe cap, rights-first."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from cyberrange.adapters import ConnectionRef, ProbeResult, ProbeTarget
from cyberrange.adapters.mock import MockComputeAdapter
from cyberrange.connections import (
    ConnectionPermissionError,
    ConnectionScope,
    SecretUnresolvedError,
    probe,
)
from cyberrange.connections.secrets import reference_segments, secret_variable, tenant_segment
from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    FixedClock,
    HealthStatus,
    NotFoundError,
    Principal,
    Role,
)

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
        h.service.rotate(ADMIN, h.vcenter(), new_ref="secret://tenants/acme/neverprovisioned")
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


# ------------------------------------------------- round 2 (finding 7): injective keys

_PLATFORM = ConnectionScope.PLATFORM


def _same_as_missing(err: SecretUnresolvedError, h: Harness) -> None:
    with pytest.raises(SecretUnresolvedError) as missing:
        h.service.rotate(ADMIN, h.vcenter(name="probe-missing"), new_ref="secret://tenants/acme/zz")
    assert err.to_dict()["code"] == missing.value.to_dict()["code"] == "secret_unresolved"
    assert err.details["reason"] == missing.value.details["reason"]
    assert set(err.details) == set(missing.value.details)


def _tenant(name: str) -> Principal:
    return Principal(id=f"admin-{name}", tenant=name, roles=(Role.TENANT_ADMIN.value,))


# the reviewer's three reproductions (tenant acme against a victim acme-x / globex)
BYPASSES = [
    ("acme", "secret://tenants/acme/../x/y"),
    ("acme", "secret://tenants/acme//x/y"),
    ("acme", "secret://tenants/acme/./y"),
    ("acme", "secret://tenants/acme-x/y"),
    ("acme", "secret://tenants/acme_x/y"),
    ("acme", "secret://tenants/acme/vc-1"),
]


@pytest.mark.parametrize(("tenant", "ref"), BYPASSES)
def test_bypass_references_are_refused_on_every_reference_field(
    h: Harness, tenant: str, ref: str
) -> None:
    admin = _tenant(tenant)
    own = h.vcenter(admin, credential="secret://tenants/acme/own", name="own")
    with pytest.raises(SecretUnresolvedError) as on_create:
        h.vcenter(admin, credential=ref, name="c1")
    _same_as_missing(on_create.value, h)
    with pytest.raises(SecretUnresolvedError):
        h.vcenter(admin, ca_ref=ref, name="c2")
    with pytest.raises(SecretUnresolvedError):
        h.service.update(admin, own, ca_ref=ref)
    with pytest.raises(SecretUnresolvedError):
        h.service.rotate(admin, own, new_ref=ref)


def test_acme_slash_x_slash_y_no_longer_aliases_acme_dash_x(h: Harness) -> None:
    """The reviewer's reproduction: ``tenants/acme/x/y`` used to share a variable with
    ``tenants/acme-x/y``. It is still acme's own (deeper) name, but acme-x's keys are under its
    hex segment, so the two are different variables."""
    from cyberrange.domain import SecretRef

    mine = secret_variable(SecretRef.parse({"ref": "secret://tenants/acme/x/y"}))
    theirs = secret_variable(
        SecretRef.parse({"ref": f"secret://tenants/{tenant_segment('acme-x')}/y"})
    )
    assert mine != theirs
    h.vcenter(_tenant("acme"), credential="secret://tenants/acme/x/y", name="deep")


def test_a_hyphenated_tenant_cannot_read_a_prefix_tenants_keys(h: Harness) -> None:
    # tenant "acme-x" owns the variable of "tenants/acme-x/y"; "acme" cannot name it, and
    # "acme-x" itself uses the hex segment, so its keys never meet "acme"'s.
    assert tenant_segment("acme") == "acme"
    segs = {tenant_segment(t) for t in ("acme", "acme-x", "acme_x", "acme.x")}
    assert len(segs) == 4
    victim = _tenant("acme-x")
    ref = f"secret://tenants/{tenant_segment('acme-x')}/y"
    h.secrets.put(ref, MARKER)
    h.vcenter(victim, credential=ref, name="v")
    with pytest.raises(SecretUnresolvedError):
        h.vcenter(_tenant("acme"), credential=ref, name="thief")
    with pytest.raises(SecretUnresolvedError):
        h.vcenter(_tenant("acme_x"), credential=ref, name="thief2")
    with pytest.raises(SecretUnresolvedError):  # the raw ID is not an accepted segment
        h.vcenter(victim, credential="secret://tenants/acme-x/y", name="raw")


PLATFORM_BYPASSES = [
    "secret://tenants.acme-x/y",
    "secret://tenants-acme/y",
    "secret://tenants/acme/y",
    "secret://tenants//acme/y",
    "secret://tenants/../acme/y",
    "secret://TENANTS/acme/y",
    "secret://platform/../tenants/acme/y",
]


@pytest.mark.parametrize("ref", PLATFORM_BYPASSES)
def test_platform_connections_refuse_anything_keyed_into_the_tenant_namespace(
    h: Harness, ref: str
) -> None:
    for call in (
        lambda: h.vcenter(ROOT, scope=_PLATFORM, credential=ref, name="p"),
        lambda: h.vcenter(ROOT, scope=_PLATFORM, ca_ref=ref, credential=PLATFORM_REF, name="q"),
    ):
        with pytest.raises((SecretUnresolvedError, DomainValidationError)):
            call()


def test_no_two_accepted_references_of_different_tenants_share_a_store_key() -> None:
    import itertools
    import random

    from cyberrange.domain import SecretRef

    rng = random.Random(46)
    alphabet = "ab1-_.x/"
    tenants = {"acme", "acme-x", "acme_x", "acme.x", "acmex", "a", "h616263", "abc", "ACME", "x/y"}
    tenants |= {"".join(rng.choice("ab-_.1") for _ in range(rng.randint(1, 6))) for _ in range(60)}
    names = {"".join(rng.choice(alphabet) for _ in range(rng.randint(1, 7))) for _ in range(80)}
    names |= {"x/y", "x//y", "../x", "y", "x", "x-y", "x_y"}
    owners: dict[str, set[str]] = {}
    paths: dict[str, set[str]] = {}
    accepted = 0
    for tenant, name in itertools.product(sorted(tenants), sorted(names)):
        text = f"secret://tenants/{tenant_segment(tenant)}/{name}"
        try:
            ref = SecretRef.parse({"ref": text})
        except DomainValidationError:
            continue
        segments = reference_segments(ref)
        if segments is None or len(segments) < 3:
            continue
        # accepted by the tenant check for this tenant
        if segments[:2] != ("tenants", tenant_segment(tenant)):
            continue
        accepted += 1
        key = secret_variable(ref)
        owners.setdefault(key, set()).add(tenant)
        paths.setdefault(key, set()).add(text)
    assert accepted > 200
    assert all(len(t) == 1 for t in owners.values())  # one tenant per key
    assert all(len(p) == 1 for p in paths.values())  # one reference per key (injective)
