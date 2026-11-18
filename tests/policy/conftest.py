from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    AccessKind,
    ApprovalStatus,
    FixedClock,
    Principal,
    RecordingAuditSink,
    Reservation,
    Role,
    SequentialIdFactory,
    TimeWindow,
)
from cyberrange.policy import (
    ApprovalService,
    InMemoryApprovalStore,
    PolicyEngine,
    ResourceContext,
    SqliteApprovalStore,
    load_default_bundle,
)

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
PROJECT = "proj-x"
SITE = "site-1"

WINDOW_START = DEFAULT_EPOCH + timedelta(hours=1)
WINDOW_END = DEFAULT_EPOCH + timedelta(hours=9)
INSIDE = DEFAULT_EPOCH + timedelta(hours=2)
BEFORE = DEFAULT_EPOCH + timedelta(minutes=30)
AFTER = DEFAULT_EPOCH + timedelta(hours=10)


@pytest.fixture(scope="session")
def engine() -> PolicyEngine:
    return PolicyEngine(load_default_bundle())


def make_principal(
    pid: str,
    *roles: Role,
    tenant: str = TENANT,
    projects: tuple[str, ...] = (PROJECT,),
) -> Principal:
    return Principal(id=pid, tenant=tenant, roles=roles, projects=projects)


def make_reservation(
    *,
    rid: str = "res_1",
    tenant: str = TENANT,
    owner: str = "owner-1",
    grants: tuple[tuple[str, Role], ...] = (),
    approved: bool = True,
    project: str | None = PROJECT,
    site: str | None = SITE,
    start: datetime = WINDOW_START,
    end: datetime = WINDOW_END,
) -> Reservation:
    return Reservation(
        id=rid,
        tenant=tenant,
        owner=owner,
        project=project,
        site=site,
        window=TimeWindow(start=start, end=end),
        access_grants=tuple(
            {
                "principal": p,
                "role": role,
                "kind": AccessKind.JUMP_HOST,
                "targets": ["jump-1"],
            }
            for p, role in grants
        ),
        approval_status=ApprovalStatus.APPROVED if approved else ApprovalStatus.PENDING,
        correlation_id="cor_1",
        created_at=DEFAULT_EPOCH,
    )


def make_resource(reservation: Reservation | None = None, **overrides: Any) -> ResourceContext:
    data: dict[str, Any] = {
        "tenant": TENANT,
        "resource_type": "range",
        "resource_id": "rng_1",
        "project": PROJECT,
        "site": SITE,
        "reservation": reservation,
    }
    data.update(overrides)
    return ResourceContext(**data)


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture
def audit() -> RecordingAuditSink:
    return RecordingAuditSink()


@pytest.fixture(params=["memory", "sqlite"])
def store_factory(request: pytest.FixtureRequest, tmp_path: Any) -> Iterator[Callable[[], Any]]:
    stores: list[Any] = []

    def factory() -> Any:
        if request.param == "memory":
            store: Any = InMemoryApprovalStore()
        else:
            store = SqliteApprovalStore(tmp_path / "approvals.db")
        stores.append(store)
        return store

    yield factory
    for store in stores:
        if isinstance(store, SqliteApprovalStore):
            store.close()


@pytest.fixture
def service(
    store_factory: Callable[[], Any], clock: FixedClock, audit: RecordingAuditSink
) -> ApprovalService:
    return ApprovalService(
        load_default_bundle(),
        store_factory(),
        clock=clock,
        ids=SequentialIdFactory(),
        audit=audit,
    )
