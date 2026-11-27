"""Charter model safety (live fire, screening), store parity, determinism and audit."""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest

import cyberrange.poc as poc_package
from cyberrange.access import DnsMode, DnsPolicy, RouteEntry, RouteMatrix
from cyberrange.domain import (
    AuditOutcome,
    ConflictError,
    ControlClass,
    DomainValidationError,
    NotFoundError,
    PolicyDeniedError,
    Role,
    SafetyClass,
    TimeWindow,
    TransportProtocol,
    VpnProtocol,
)
from cyberrange.poc import (
    BaselineCheck,
    BaselineReading,
    InMemoryPocStore,
    PocSession,
    SiteToSiteRoute,
    SqlitePocStore,
    StopAuthority,
)

from ._world import CREATOR, NETWORK, SECURITY, WINDOW, make_charter, runs_fixtures

NOW = WINDOW.start + timedelta(hours=1)


def matrix(**changes):
    data = {
        "poc_id": "poc_000001",
        "tenant": "tenant-a",
        "protocol": VpnProtocol.WIREGUARD,
        "entries": (
            RouteEntry(
                source_prefix="198.51.100.0/28",
                destination_prefix="10.10.0.0/28",
                protocol=TransportProtocol.TCP,
                ports=(443,),
                bandwidth_mbps=50,
                rate_limit_pps=10_000,
            ),
        ),
        "dns": DnsPolicy(mode=DnsMode.NONE),
        "mtu": 1380,
        "owner": "range-team",
        "remote_owner": "partner-team",
        "window": TimeWindow(start=NOW, end=NOW + timedelta(hours=3)),
        "expires_at": NOW + timedelta(hours=3),
        "stop_authority": ("poc-lead",),
    }
    data.update(changes)
    return RouteMatrix(**data)


def live(**overrides):
    base = {
        "safety_mode": SafetyClass.LIVE_FIRE_POC,
        "active_operator": "operator-1",
        "route_matrices": (SiteToSiteRoute(link_id="l-s2s", matrix=matrix()),),
    }
    base.update(overrides)
    return make_charter(**base)


# ---- live fire ---------------------------------------------------------------------------


def test_live_fire_charter_needs_operator_matrix_and_stop_authority_agreement() -> None:
    assert live().safety_mode is SafetyClass.LIVE_FIRE_POC
    with pytest.raises(DomainValidationError):
        live(active_operator=None)
    with pytest.raises(DomainValidationError):
        live(route_matrices=())
    for bad in (
        matrix(poc_id="poc_000099"),  # another charter's matrix
        matrix(tenant="tenant-b"),
        matrix(stop_authority=("stranger",)),  # a stopper the charter does not name
        matrix(window=TimeWindow(start=WINDOW.end, end=WINDOW.end + timedelta(hours=1))),
    ):
        with pytest.raises(DomainValidationError):
            live(route_matrices=(SiteToSiteRoute(link_id="l-s2s", matrix=bad),))
    with pytest.raises(DomainValidationError):  # one matrix per link
        live(
            route_matrices=(
                SiteToSiteRoute(link_id="l-s2s", matrix=matrix()),
                SiteToSiteRoute(link_id="l-s2s", matrix=matrix()),
            )
        )


def test_live_fire_safety_rule_allows_only_an_approved_complete_charter(world) -> None:
    charter = live()
    record = world.create(charter)
    unapproved = world.charters.safety_decision(record)
    assert unapproved.denied
    assert any("not approved" in r for r in unapproved.reasons)
    with pytest.raises(PolicyDeniedError):
        world.charters.require_safe(record)

    world.charters.submit(charter.id, principal=CREATOR)
    world.charters.approve(charter.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
    assert not world.charters.safety_decision(record).allowed  # one approval of two
    world.charters.approve(charter.id, approver=NETWORK, role=Role.NETWORK_APPROVER)
    decision = world.charters.require_safe(record)
    assert decision.allowed
    assert "safety.live_fire_poc" in decision.rule_ids
    # the same charter over the live-fire duration limit is denied by T03 with no override
    long = live(
        charter_id="poc_000002",
        max_run_duration_seconds=30_000,
        route_matrices=(SiteToSiteRoute(link_id="l-s2s", matrix=matrix(poc_id="poc_000002")),),
    )
    world.approve_charter(long)
    with pytest.raises(Exception) as err:
        world.charters.require_safe(world.charters.require_approved(long.id))
    assert err.value.code == "policy_denied"


def test_prohibited_safety_mode_has_no_representation_and_no_approval_path(world) -> None:
    with pytest.raises(DomainValidationError):
        make_charter(safety_mode=SafetyClass.PROHIBITED)
    with pytest.raises(DomainValidationError):
        make_charter(safety_mode=SafetyClass.STANDARD_TRAINING)


# ---- no secrets or commands in free text ----------------------------------------------------


@pytest.mark.parametrize("field", ["title", "notes", "observe_waiver_reason"])
def test_charter_free_text_is_screened(field) -> None:
    extra = {"observe_first": False} if field != "observe_waiver_reason" else {}
    make_charter(**{field: "a plain sentence", **extra, "observe_waiver_reason": "agreed"})
    for bad in ("password=hunter2hunter2", "-----BEGIN PRIVATE KEY-----\nabc"):
        with pytest.raises(DomainValidationError):
            make_charter(**{**extra, "observe_waiver_reason": "agreed", field: bad})


def test_free_text_in_records_is_screened() -> None:
    with pytest.raises(DomainValidationError):
        BaselineReading.parse(
            {"check": BaselineCheck.TELEMETRY, "passed": True, "detail": "token=abcdef123456"}
        )


def test_credentials_are_only_references() -> None:
    with pytest.raises(DomainValidationError):
        from cyberrange.poc import DataHandling

        DataHandling.parse(
            {
                "data_class": "synthetic",
                "evidence_retention_days": 1,
                "evidence_access": ("a",),
                "credential_refs": ("hunter2",),
            }
        )
    assert make_charter().data_handling.credential_refs[0].ref.startswith("secret://")


# ---- store parity ---------------------------------------------------------------------------


@pytest.fixture(params=["memory", "sqlite"])
def store(request, tmp_path):
    if request.param == "memory":
        yield InMemoryPocStore()
    else:
        s = SqlitePocStore(tmp_path / "s.db")
        yield s
        s.close()


def test_store_insert_replace_unique_and_listing(store) -> None:
    a = make_charter(charter_id="poc_000001")
    b = make_charter(charter_id="poc_000002", title="b")
    from cyberrange.poc import CharterRecord

    def record(c, key):
        return CharterRecord(
            charter=c,
            charter_hash=c.compute_hash(),
            tenant=c.tenant,
            idempotency_key=key,
            created_by="x",
            created_at=NOW,
            correlation_id="cor_000001",
        )

    ra, rb = record(a, "ka"), record(b, "kb")
    store.insert("charter", a.id, ra, group="g1", unique="t|ka")
    store.insert("charter", b.id, rb, group="g2", unique="t|kb")
    with pytest.raises(ConflictError):
        store.insert("charter", a.id, ra)  # same id
    with pytest.raises(ConflictError):
        store.insert("charter", "poc_000003", ra, unique="t|ka")  # same unique key
    assert store.fetch("charter", a.id, CharterRecord) == ra
    assert store.fetch("charter", "poc_000009", CharterRecord) is None
    assert store.find_unique("charter", "t|kb", CharterRecord) == rb
    assert store.find_unique("charter", "t|zz", CharterRecord) is None
    assert store.fetch_all("charter", CharterRecord) == (ra, rb)  # insertion order
    assert store.fetch_all("charter", CharterRecord, group="g2") == (rb,)
    updated = ra.evolve(approval_request_id="apq_000001")
    store.replace("charter", a.id, updated, unique="t|ka")
    assert store.fetch("charter", a.id, CharterRecord) == updated
    with pytest.raises(NotFoundError):
        store.replace("charter", "poc_000009", ra)
    with pytest.raises(ConflictError):
        store.replace("charter", a.id, updated, unique="t|kb")  # another doc's key


def test_sqlite_state_survives_reopening(tmp_path) -> None:
    from cyberrange.poc import CharterRecord

    path = tmp_path / "durable.db"
    charter = make_charter()
    rec = CharterRecord(
        charter=charter,
        charter_hash=charter.compute_hash(),
        tenant="tenant-a",
        idempotency_key="k",
        created_by="x",
        created_at=NOW,
        correlation_id="cor_000001",
    )
    first = SqlitePocStore(path)
    first.insert("charter", charter.id, rec, unique="t|k")
    first.close()
    second = SqlitePocStore(path)
    try:
        assert second.fetch("charter", charter.id, CharterRecord) == rec
        with pytest.raises(ConflictError):
            second.insert("charter", "poc_000002", rec, unique="t|k")
    finally:
        second.close()


def test_a_session_persists_with_its_baseline_and_observations(world) -> None:
    world.open_session(ControlClass.IPS)
    world.baseline()
    stored = world.store.fetch("session", "res_000001", PocSession)
    assert stored is not None and stored.baseline_healthy
    assert stored == world.sessions.get("res_000001", tenant="tenant-a")


# ---- determinism and audit ------------------------------------------------------------------

FORBIDDEN_CALLS = {
    ("datetime", "now"),
    ("datetime", "utcnow"),
    ("time", "time"),
    ("uuid", "uuid4"),
    ("random", "random"),
}


def test_package_never_reads_the_wall_clock_or_unseeded_randomness() -> None:
    root = Path(poc_package.__file__).parent
    offenders = []
    for path in sorted(root.glob("*.py")):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                offenders += [
                    f"{path.name}: import {a.name}"
                    for a in node.names
                    if a.name in {"random", "uuid"}
                ]
            if isinstance(node, ast.ImportFrom) and node.module in {"random", "uuid"}:
                offenders.append(f"{path.name}: from {node.module}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and (node.func.value.id, node.func.attr) in FORBIDDEN_CALLS
            ):
                offenders.append(f"{path.name}: {node.func.value.id}.{node.func.attr}()")
    assert offenders == []


def test_state_changes_are_audited_with_a_correlation_id(world) -> None:
    revision = runs_fixtures.approved(runs_fixtures.range_topology(ControlClass.IPS))
    charter = make_charter(topology=revision, stop_authority=StopAuthority(primary="poc-lead"))
    world.open_session(ControlClass.IPS, charter=charter, revision=revision)
    world.baseline()
    world.sessions.attach_range("res_000001", "rng_000001", tenant="tenant-a")
    actions = {e.action for e in world.events() if e.action.startswith("poc.")}
    assert {
        "poc.charter.create",
        "poc.charter.submit",
        "poc.charter.approve",
        "poc.charter.bind",
        "poc.session.open",
        "poc.baseline.record",
        "poc.session.range",
    } <= actions
    assert all(e.correlation_id.startswith("cor_") for e in world.events())
    # a denial is audited as denied
    with pytest.raises(PolicyDeniedError):
        world.charters.approve(charter.id, approver=CREATOR, role=Role.SECURITY_APPROVER)
    denied = [e for e in world.events("poc.charter.approve") if e.outcome is AuditOutcome.DENIED]
    assert denied and denied[0].actor == CREATOR.id
