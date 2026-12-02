"""World for the POC tests: the T14 run world (real controller, resolver, evidence, approvals)
plus every T15 service, over an in-memory or sqlite POC store.

The run world and its approved range topologies come from ``tests/runs`` (loaded read-only
through a synthetic package so its relative imports work); nothing there is modified.
"""

from __future__ import annotations

import importlib
import sys
import types
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from cyberrange.adapters.testing import SITE
from cyberrange.domain import (
    DEFAULT_EPOCH,
    AccessGrantSpec,
    AccessKind,
    ApprovalStatus,
    ControlClass,
    Link,
    Node,
    Port,
    PortType,
    Principal,
    Reservation,
    Role,
    SafetyClass,
    SecretRef,
    TimeWindow,
    Topology,
)
from cyberrange.poc import (
    BakeOffService,
    BaselineCheck,
    BaselineReading,
    BypassTest,
    CharterService,
    CloseoutService,
    DataClass,
    DataHandling,
    DutAgreements,
    FailMode,
    InMemoryPocStore,
    PocCharter,
    PocScope,
    PocSessionService,
    PocStore,
    ProductBaseline,
    ScorecardDefinition,
    ScoreMeasure,
    SqlitePocStore,
    StopAuthority,
    TopologyMode,
    VendorAccessService,
)
from cyberrange.poc.models import VendorAccessTerms
from cyberrange.poc.session import PocReservationGuard
from cyberrange.testcases import EnforcementMode, ResolveRequest

_RUNS_DIR = Path(__file__).resolve().parent.parent / "runs"
_PKG = "_t14_runs_world"


def _runs() -> tuple[Any, Any]:
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_RUNS_DIR)]  # type: ignore[attr-defined]
        sys.modules[_PKG] = pkg
    return (
        importlib.import_module(f"{_PKG}.conftest"),
        importlib.import_module(f"{_PKG}._fixtures"),
    )


runs_conftest, runs_fixtures = _runs()

TENANT = runs_fixtures.TENANT
RESERVATION = runs_conftest.RESERVATION
RESERVATION_2 = "res_000002"

CREATOR = Principal(id="poc-lead", tenant=TENANT, roles=(Role.TRAINER,))
SECURITY = Principal(id="sec-1", tenant=TENANT, roles=(Role.SECURITY_APPROVER,))
NETWORK = Principal(id="net-1", tenant=TENANT, roles=(Role.NETWORK_APPROVER,))
VENDOR = Principal(id="vendor-1", tenant=TENANT, roles=(Role.VENDOR_OPERATOR,))
OPERATOR = Principal(id="operator-1", tenant=TENANT, roles=(Role.RANGE_OPERATOR,))
OTHER_TENANT = Principal(id="x-1", tenant="tenant-b", roles=(Role.TRAINER,))

WINDOW = TimeWindow(
    start=DEFAULT_EPOCH - timedelta(hours=1), end=DEFAULT_EPOCH + timedelta(days=30)
)

MEASURES = tuple(ScoreMeasure)

# class -> (scope targets, dut nodes, topology mode, benign case, negative case)
CLASS_SPECS: dict[ControlClass, dict[str, Any]] = {
    ControlClass.IPS: {
        "targets": ("db", "sink"),
        "duts": ("dut",),
        "mode": TopologyMode.INLINE_TRANSPARENT,
        "benign": "tcs_ipsBaselineHttp",
        "negative": "tcs_ipsMalformedHeader",
    },
    ControlClass.IDS: {
        "targets": ("db", "sink"),
        "duts": ("sensor",),
        "mode": TopologyMode.PASSIVE_TAP,
        "benign": "tcs_idsBaselineVisibility",
        "negative": "tcs_idsScanDetection",
    },
    ControlClass.FIREWALL_NGFW: {
        "targets": ("db", "sink"),
        "duts": ("dut",),
        "mode": TopologyMode.INLINE_ROUTED,
        "benign": "tcs_ngfwAppidMix",
        "negative": "tcs_ngfwEnforcementBlock",
    },
    ControlClass.DATABASE_FIREWALL: {
        "targets": ("db", "sink"),
        "duts": ("dut",),
        "mode": TopologyMode.INLINE_TRANSPARENT,
        "benign": "tcs_dbfwBaselineSql",
        "negative": "tcs_dbfwInjectionVariation",
    },
    ControlClass.EDR: {
        "targets": ("ep",),
        "duts": ("ep",),
        "mode": TopologyMode.AGENT,
        "benign": "tcs_edrDiscovery",
        "negative": "tcs_edrEndpointAction",
    },
}


def make_charter(
    control: ControlClass = ControlClass.IPS,
    *,
    charter_id: str = "poc_000001",
    topology: Any = None,
    **overrides: Any,
) -> PocCharter:
    """A conforming controlled-validation charter for ``control`` (override any field)."""
    spec = CLASS_SPECS[control]
    agreements = DutAgreements()
    if control is ControlClass.IPS:
        agreements = DutAgreements(
            fail_mode=FailMode.FAIL_CLOSED,
            agreed_by=("poc-lead", "vendor-1"),
            bypass_test=BypassTest(
                path="hw-bypass", induced_failure="power_loss", expected=FailMode.FAIL_CLOSED
            ),
        )
    data: dict[str, Any] = {
        "id": charter_id,
        "tenant": TENANT,
        "title": f"{control.value} POC",
        "sponsor": "sponsor-1",
        "evaluator": "evaluator-1",
        "control_class": control,
        "product": ProductBaseline(
            vendor="acme",
            product="shield",
            version="7.2.1",
            firmware_version="fw-3.1",
            policy_version="pol-1",
        ),
        "topology_mode": spec["mode"],
        "topology": None
        if topology is None
        else {"id": topology.id, "number": topology.number, "content_hash": topology.content_hash},
        "scope": PocScope(target_nodes=spec["targets"], dut_nodes=spec["duts"]),
        "permitted_test_cases": (spec["benign"], spec["negative"]),
        "scorecard": ScorecardDefinition(version="sc-1", measures=MEASURES),
        "data_handling": DataHandling(
            data_class=DataClass.SYNTHETIC,
            evidence_retention_days=90,
            evidence_access=("evaluator-1",),
            credential_refs=(SecretRef(ref="secret://tenant-a/poc/db-admin"),),
            temporary_secret_refs=(SecretRef(ref="secret://tenant-a/poc/vendor-api"),),
            temporary_licences=("shield-eval-licence",),
        ),
        "window": WINDOW,
        "max_run_duration_seconds": 3600,
        "safety_mode": SafetyClass.CONTROLLED_VALIDATION,
        "stop_authority": StopAuthority(primary="poc-lead", deputies=("operator-1",)),
        "agreements": agreements,
        "vendor": VendorAccessTerms(max_access_seconds=3600, operators=("vendor-1",)),
    }
    data.update(overrides)
    return PocCharter.parse(data)


def reservation_for(
    reservation_id: str = RESERVATION, *, members: Sequence[Principal] = (), start=None, end=None
) -> Reservation:
    """An approved reservation owned by the POC lead; ``members`` hold vendor grants."""
    return Reservation(
        id=reservation_id,
        tenant=TENANT,
        owner="poc-lead",
        window=TimeWindow(
            start=start or DEFAULT_EPOCH - timedelta(hours=1),
            end=end or DEFAULT_EPOCH + timedelta(days=2),
        ),
        access_grants=tuple(
            AccessGrantSpec(
                principal=m.id,
                role=Role.VENDOR_OPERATOR,
                kind=AccessKind.VENDOR_MANAGEMENT,
                targets=("dut",),
            )
            for m in members
        ),
        approval_status=ApprovalStatus.APPROVED,
        correlation_id="cor_000800",
        created_at=DEFAULT_EPOCH,
    )


def management_topology(*, shared_with_generator: bool = False) -> Topology:
    """The IPS range with a management plane: the DUT's management port on its own switch
    (a separate boundary), or, when ``shared_with_generator``, on the generator's switch."""
    base = runs_fixtures.range_topology(ControlClass.IPS)
    mgmt = Port(id="mgmt", type=PortType.MANAGEMENT)
    nodes = []
    for node in base.nodes:
        if node.id in ("dut", "gen", "sink"):
            node = node.evolve(ports=(*node.ports, mgmt))
        nodes.append(node)
    for name in ("oob-dut", "oob-lab"):
        nodes.append(
            Node(
                id=name,
                type="switch",
                role="forwarding",
                plane="management",
                ports=(
                    Port(id="m1", type=PortType.MANAGEMENT),
                    Port(id="m2", type=PortType.MANAGEMENT),
                ),
            )
        )
    nodes.append(
        Node(
            id="platform-ctl",
            type="vm",
            role="controller",
            plane="control",
            image=runs_fixtures._img("gen"),
            ports=(Port(id="c0", type=PortType.MANAGEMENT),),
        )
    )
    dut_switch = "oob-lab" if shared_with_generator else "oob-dut"
    dut_port = "m2" if shared_with_generator else "m1"
    links = (
        *base.links,
        Link(id="m-dut", type="oob_management", endpoints=("dut:mgmt", f"{dut_switch}:{dut_port}")),
        Link(id="m-gen", type="oob_management", endpoints=("gen:mgmt", "oob-lab:m1")),
        Link(id="m-sink", type="oob_management", endpoints=("sink:mgmt", "oob-lab:m2"))
        if not shared_with_generator
        else Link(id="m-sink", type="oob_management", endpoints=("sink:mgmt", "oob-dut:m1")),
    )
    return base.evolve(nodes=tuple(nodes), links=links)


def healthy_readings(*, fail: Sequence[BaselineCheck] = (), omit: Sequence[BaselineCheck] = ()):
    return [BaselineReading(check=c, passed=c not in fail) for c in BaselineCheck if c not in omit]


@dataclass
class PocWorld:
    run: Any
    store: PocStore
    charters: CharterService
    sessions: PocSessionService
    vendor: VendorAccessService
    closeout: CloseoutService
    bakeoff: BakeOffService
    extra: dict[str, Any] = field(default_factory=dict)

    # -- shortcuts ---------------------------------------------------------------
    @property
    def clock(self) -> Any:
        return self.run.clock

    @property
    def audit(self) -> Any:
        return self.run.audit

    def events(self, action: str | None = None) -> list[Any]:
        """Audit events (optionally of one action), in order."""
        return [
            r.event for r in self.run.audit.records() if action is None or r.event.action == action
        ]

    def revision(self, control: ControlClass = ControlClass.IPS) -> Any:
        return self.run.revisions[control.value]

    def create(self, charter: PocCharter) -> Any:
        return self.charters.create(charter, principal=CREATOR, idempotency_key=f"k-{charter.id}")

    def approve_charter(self, charter: PocCharter) -> Any:
        record = self.create(charter)
        self.charters.submit(charter.id, principal=CREATOR)
        self.charters.approve(charter.id, approver=SECURITY, role=Role.SECURITY_APPROVER)
        self.charters.approve(charter.id, approver=NETWORK, role=Role.NETWORK_APPROVER)
        return record

    def open_session(
        self,
        control: ControlClass = ControlClass.IPS,
        *,
        reservation_id: str = RESERVATION,
        charter: PocCharter | None = None,
        revision: Any = None,
    ) -> Any:
        revision = revision or self.revision(control)
        charter = charter or make_charter(control, topology=revision)
        self.create(charter)
        if not self.charters.is_approved(charter.id):
            self.approve_charter(charter)
        return self.sessions.authorize_provisioning(
            charter.id,
            reservation_id=reservation_id,
            revision=revision,
            actor=CREATOR,
            correlation_id="cor_000900",
        )

    def plan(
        self,
        test_case_id: str,
        mode: EnforcementMode = EnforcementMode.OBSERVATION,
        control: ControlClass | None = None,
        revision: Any = None,
    ) -> Any:
        case = self.run.resolver._catalog.get(test_case_id).test_case
        revision = revision or self.revision(control or case.control_class)
        resolution = self.run.resolver.resolve(
            ResolveRequest(
                test_case_id=test_case_id,
                topology_revision=revision,
                site=SITE,
                enforcement_mode=mode,
            )
        )
        return resolution.require_plan()

    def request(
        self,
        test_case_id: str,
        key: str = "run-1",
        mode: EnforcementMode = EnforcementMode.OBSERVATION,
        control: ControlClass | None = None,
        revision: Any = None,
        **overrides: Any,
    ) -> Any:
        plan = self.plan(test_case_id, mode, control, revision)
        revision = revision or self.revision(control or plan.control_class)
        data = {"topology_revision": revision, "reservation_id": RESERVATION}
        data.update(overrides)
        return self.run.request(plan, key, **data)

    def baseline(self, reservation_id: str = RESERVATION, **kw: Any) -> Any:
        return self.sessions.record_baseline(reservation_id, healthy_readings(**kw), actor=OPERATOR)


def build_poc_world(tmp_path: Path, store: PocStore | None = None) -> PocWorld:
    run = runs_conftest.build_world(tmp_path)
    runs_conftest.provision_workloads(
        run.provider, run.revisions[ControlClass.IPS.value], RESERVATION_2
    )
    store = store if store is not None else InMemoryPocStore()
    common = {"clock": run.clock, "ids": run.ids, "audit": run.audit}
    charters = CharterService(store=store, policy=run.policy, approvals=run.approvals, **common)
    guard = PocReservationGuard(charters=charters, store=store)
    run.controller._poc_guard = guard  # the composition root passes it to the constructor
    sessions = PocSessionService(
        store=store,
        charters=charters,
        approvals=run.approvals,
        policy=run.policy,
        runs=run.controller,
        guard=guard,
        **common,
    )
    vendor = VendorAccessService(
        store=store,
        charters=charters,
        sessions=sessions,
        policy=run.policy,
        approvals=run.approvals,
        **common,
    )
    closeout = CloseoutService(
        store=store, charters=charters, sessions=sessions, vendor=vendor, **common
    )
    bakeoff = BakeOffService(
        store=store, charters=charters, sessions=sessions, resolver=run.resolver, **common
    )
    return PocWorld(run, store, charters, sessions, vendor, closeout, bakeoff, {"guard": guard})


__all__ = [
    "CLASS_SPECS",
    "CREATOR",
    "NETWORK",
    "OPERATOR",
    "OTHER_TENANT",
    "RESERVATION",
    "RESERVATION_2",
    "SECURITY",
    "TENANT",
    "VENDOR",
    "WINDOW",
    "InMemoryPocStore",
    "PocWorld",
    "SqlitePocStore",
    "build_poc_world",
    "healthy_readings",
    "make_charter",
    "management_topology",
    "reservation_for",
    "runs_conftest",
    "runs_fixtures",
]
