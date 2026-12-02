"""A POC world built only through the HTTP API: revision, charter (created, submitted,
approved), reservation, plan and the provisioned POC session."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH, ControlClass, Role, SafetyClass, SecretRef, TimeWindow
from cyberrange.poc import (
    BaselineCheck,
    BypassTest,
    DataClass,
    DataHandling,
    DutAgreements,
    FailMode,
    PocCharter,
    PocScope,
    ProductBaseline,
    ScorecardDefinition,
    ScoreMeasure,
    StopAuthority,
    TopologyMode,
)
from cyberrange.poc.models import VendorAccessTerms

from .conftest import (
    OPERATOR,
    TRAINER,
    Env,
    Who,
    approve_run,
    approved_revision,
    reservation,
    resolve,
)

NET_APPROVER = Who("net-1", (Role.NETWORK_APPROVER,))
SEC_APPROVER = Who("sec-1", (Role.SECURITY_APPROVER,))
EVALUATOR_WHO = Who("evaluator-1", (Role.TRAINEE,))  # named as the charter's evaluator only
VENDOR = Who("vendor-1", (Role.VENDOR_OPERATOR,))
BENIGN = "tcs_ipsBaselineHttp"
NEGATIVE = "tcs_ipsMalformedHeader"
SECRET_REF = "secret://tenant-a/poc/vendor-api"
LICENCE = "shield-eval-licence"


def charter_content(**overrides: Any) -> dict[str, Any]:
    """An IPS controlled-validation charter for the ``inline-dut`` template, as a request body
    (no id, tenant or topology: the server owns those)."""
    data: dict[str, Any] = {
        "id": "poc_000001",
        "tenant": "tenant-a",
        "title": "IPS proof of concept",
        "sponsor": "sponsor-1",
        "evaluator": EVALUATOR_WHO.id,
        "control_class": ControlClass.IPS,
        "product": ProductBaseline(
            vendor="acme",
            product="shield",
            version="7.2.1",
            firmware_version="fw-3.1",
            policy_version="pol-1",
        ),
        "topology_mode": TopologyMode.INLINE_TRANSPARENT,
        "scope": PocScope(target_nodes=("target",), dut_nodes=("dut",)),
        "permitted_test_cases": (BENIGN, NEGATIVE),
        "scorecard": ScorecardDefinition(version="sc-1", measures=tuple(ScoreMeasure)),
        "data_handling": DataHandling(
            data_class=DataClass.SYNTHETIC,
            evidence_retention_days=90,
            evidence_access=("evaluator-1",),
            temporary_secret_refs=(SecretRef(ref=SECRET_REF),),
            temporary_licences=(LICENCE,),
        ),
        "window": TimeWindow(
            start=DEFAULT_EPOCH - timedelta(hours=1), end=DEFAULT_EPOCH + timedelta(days=30)
        ),
        "max_run_duration_seconds": 3600,
        "safety_mode": SafetyClass.CONTROLLED_VALIDATION,
        "stop_authority": StopAuthority(primary=TRAINER.id, deputies=(OPERATOR.id,)),
        "agreements": DutAgreements(
            fail_mode=FailMode.FAIL_CLOSED,
            agreed_by=(TRAINER.id, VENDOR.id),
            bypass_test=BypassTest(
                path="hw-bypass", induced_failure="power_loss", expected=FailMode.FAIL_CLOSED
            ),
        ),
        "vendor": VendorAccessTerms(max_access_seconds=3600, operators=(VENDOR.id,)),
    }
    data.update(overrides)
    body = PocCharter.parse(data).to_data()
    for owned in ("id", "tenant", "topology"):
        body.pop(owned)
    return body


def healthy_readings() -> list[dict[str, Any]]:
    return [{"check": check.value, "passed": True} for check in BaselineCheck]


@dataclass
class PocApiWorld:
    env: Env
    revision: dict[str, Any]
    charter_id: str
    reservation_id: str
    plan_id: str
    range_id: str
    ids: dict[str, str] = field(default_factory=dict)

    @property
    def api(self):  # type: ignore[no-untyped-def]
        return self.env.api

    @property
    def services(self):  # type: ignore[no-untyped-def]
        return self.env.services


def create_charter(
    api, revision_id: str | None = None, who: Who = TRAINER, **overrides: Any
) -> Any:  # type: ignore[no-untyped-def]
    body: dict[str, Any] = {"charter": charter_content(**overrides)}
    if revision_id is not None:
        body["topology_revision_id"] = revision_id
    return api.post("/poc/charters", who, body)


def approve_charter(api, charter_id: str) -> None:  # type: ignore[no-untyped-def]
    assert api.post(f"/poc/charters/{charter_id}/submit", TRAINER).status_code == 200
    for who, role in ((SEC_APPROVER, "security_approver"), (NET_APPROVER, "network_approver")):
        done = api.post(f"/poc/charters/{charter_id}/approve", who, {"role": role})
        assert done.status_code == 200, done.text


def prepare_reservation(env: Env, revision: dict[str, Any], *, days: int = 1):  # type: ignore[no-untyped-def]
    held = reservation(env.api, revision["id"], env, TRAINER, days=days)
    return held, resolve(env.api, held["id"], BENIGN)


def provision_session(env: Env, revision, held, plan, charter_id: str) -> PocApiWorld:  # type: ignore[no-untyped-def]
    submitted = env.api.post(
        f"/poc/reservations/{held['id']}/provision", TRAINER, {"charter_id": charter_id}
    )
    job = env.api.job_of(submitted, TRAINER)
    assert job["status"] == "succeeded", job
    return PocApiWorld(
        env,
        revision,
        charter_id,
        held["id"],
        plan["plan_id"],
        job["result"]["range_id"],
        {"job": job["id"]},
    )


def approved_charter(env: Env, revision: dict[str, Any], **overrides: Any) -> str:
    created = create_charter(env.api, revision["id"], **overrides)
    assert created.status_code == 201, created.text
    approve_charter(env.api, created.json()["id"])
    return created.json()["id"]


def open_session(env: Env, *, days: int = 1, **charter_overrides: Any) -> PocApiWorld:
    """An approved charter, a held reservation, a plan, and the provisioned POC session
    (the clock ends inside the reservation window)."""
    revision = approved_revision(env.api)
    held, plan = prepare_reservation(env, revision, days=days)
    enter_window(env, days)  # approvals last a day: the charter is approved inside the window
    charter_id = approved_charter(env, revision, **charter_overrides)
    return provision_session(env, revision, held, plan, charter_id)


def enter_window(env: Env, days: int = 1) -> None:
    env.clock.set(DEFAULT_EPOCH + timedelta(days=days, hours=1))


def record_baseline(w: PocApiWorld, who: Who = OPERATOR) -> Any:
    return w.api.post(
        f"/poc/reservations/{w.reservation_id}/baseline", who, {"readings": healthy_readings()}
    )


def request_run(w: PocApiWorld, who: Who = TRAINER, plan_id: str | None = None, **body: Any) -> Any:
    return w.api.post(
        f"/poc/reservations/{w.reservation_id}/runs",
        who,
        {"stimulus_plan_id": plan_id or w.plan_id, "seed": 3, **body},
    )


def run_to_close(w: PocApiWorld, plan_id: str | None = None) -> dict[str, Any]:
    """Request, approve and start one POC run through the POC routes; the closed run view."""
    requested = request_run(w, plan_id=plan_id)
    assert requested.status_code == 201, requested.text
    run = approve_run(w.api, requested.json())
    started = w.api.post(f"/poc/runs/{run['id']}/start", TRAINER)
    job = w.api.job_of(started, TRAINER)
    assert job["status"] == "succeeded", job
    return w.api.get(f"/runs/{run['id']}", TRAINER).json()


def inject_vendor_member(env: Env, reservation_id: str) -> None:
    """Make the vendor operator a member of the reservation (the API has no route for
    reservation grants yet; the policy needs membership before it will even ask for approval)."""
    from cyberrange.domain import AccessGrantSpec, AccessKind

    store = env.services.reservations._store
    with store.transaction() as txn:
        record = txn.get_reservation(reservation_id)
        grants = (
            AccessGrantSpec(
                principal=VENDOR.id,
                role=Role.VENDOR_OPERATOR,
                kind=AccessKind.VENDOR_MANAGEMENT,
                targets=("dut",),
            ),
        )
        txn.update_reservation(
            record.evolve(reservation=record.reservation.evolve(access_grants=grants))
        )


def inject_vendor_grant(env: Env, w: PocApiWorld) -> str:
    """A requested vendor grant with a real approval request. The ``inline-dut`` template's
    management boundary is not separate (the policy refuses a request for it, which a test
    asserts), so the grant is stored directly to exercise approval, activation and revocation."""
    from cyberrange.domain import IdPrefix, Principal, canonical_hash
    from cyberrange.poc.records import VendorGrant
    from cyberrange.poc.vendor import K_VENDOR_GRANT, SUBJECT_VENDOR

    services = env.services
    now = env.clock.now()
    gid = services.ids.new_id(IdPrefix.ACCESS_GRANT)
    digest = canonical_hash({"grant": gid})
    requester = Principal(id=VENDOR.id, tenant="tenant-a", roles=(Role.VENDOR_OPERATOR,))
    approval = services.approvals.request(
        requester=requester,
        subject_type=SUBJECT_VENDOR,
        subject_id=gid,
        subject_hash=digest,
        correlation_id=services.ids.new_id(IdPrefix.CORRELATION),
        required_roles=(Role.SECURITY_APPROVER,),
        reason="just-in-time vendor management access",
    )
    session = services.poc_sessions.get(w.reservation_id, tenant="tenant-a")
    grant = VendorGrant(
        id=gid,
        reservation_id=w.reservation_id,
        charter_id=w.charter_id,
        tenant="tenant-a",
        principal=VENDOR.id,
        targets=("dut",),
        boundary_nodes=("dut",),
        requested_seconds=600,
        latest_expiry=now + timedelta(hours=2),
        requested_at=now,
        request_hash=digest,
        approval_request_id=approval.id,
        correlation_id=session.correlation_id,
    )
    services.poc_store.insert(K_VENDOR_GRANT, gid, grant, group=w.reservation_id)
    return gid


def open_bakeoff(w: PocApiWorld, second: PocApiWorld, *, later_hours: int = 1) -> dict[str, Any]:
    """Prepare a bake-off between two sessions of one charter (their own ranges)."""
    body = {
        "charter_id": w.charter_id,
        "test_case_id": BENIGN,
        "seed": 5,
        "candidates": [
            {
                "id": "cand-a",
                "vendor": "acme",
                "product": "shield",
                "version": "7.2.1",
                "reservation_id": w.reservation_id,
            },
            {
                "id": "cand-b",
                "vendor": "other",
                "product": "guard",
                "version": "1.0",
                "reservation_id": second.reservation_id,
                "starts_at": (w.env.clock.now() + timedelta(hours=later_hours)).isoformat(),
            },
        ],
    }
    created = w.api.post("/poc/bakeoffs", TRAINER, body)
    assert created.status_code == 201, created.text
    return created.json()
