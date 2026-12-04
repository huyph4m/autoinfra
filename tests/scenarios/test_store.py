"""The scenario store: one suite over the in-memory and the sqlite implementation."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    ConflictError,
    InvariantViolationError,
)
from cyberrange.scenarios import (
    InMemoryScenarioStore,
    Scenario,
    ScenarioNotFoundError,
    ScenarioStatus,
    ScenarioStore,
    ScenarioVersionConflictError,
    SqliteScenarioStore,
)


def make(n: int = 1, tenant: str = "acme", **over: Any) -> Scenario:
    data: dict[str, Any] = {
        "id": f"scn_{n:06d}",
        "tenant": tenant,
        "owner": "alice",
        "created_by": "alice",
        "created_at": DEFAULT_EPOCH + timedelta(minutes=n),
        "updated_at": DEFAULT_EPOCH + timedelta(minutes=n),
        "title": f"Scenario {n}",
        "topology_id": f"top_{n:06d}",
        "draft_revision_id": f"rev_{n:06d}",
    }
    data.update(over)
    return Scenario.parse(data)


@pytest.fixture(params=["memory", "sqlite"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[ScenarioStore]:
    built: ScenarioStore = (
        InMemoryScenarioStore()
        if request.param == "memory"
        else SqliteScenarioStore(tmp_path / "scenarios.db")
    )
    yield built
    close = getattr(built, "close", None)
    if close:
        close()


def test_add_get_and_duplicate_ids(store: ScenarioStore) -> None:
    scenario = make()
    store.add(scenario)
    assert store.get(scenario.id) == scenario
    with pytest.raises(ConflictError) as exc:
        store.add(scenario)
    assert exc.value.code == "scenario_exists"
    with pytest.raises(ScenarioNotFoundError) as missing:
        store.get("scn_999999")
    assert missing.value.details == {} and missing.value.code == "scenario_not_found"


def test_update_is_a_compare_and_set_on_both_versions(store: ScenarioStore) -> None:
    first = make()
    store.add(first)
    second = first.evolve(title="renamed", version=2)
    store.update(second, expected=(1, 0))
    assert store.get(first.id).title == "renamed"
    with pytest.raises(ScenarioVersionConflictError) as exc:
        store.update(first.evolve(title="late", version=2), expected=(1, 0))
    assert exc.value.details["current_version"] == 2
    assert store.get(first.id).title == "renamed"
    laid = second.evolve(layout_version=1)
    store.update(laid, expected=(2, 0))
    with pytest.raises(ScenarioVersionConflictError) as layout:
        store.update(laid.evolve(layout_version=2), expected=(2, 0))  # layout moved on
    assert layout.value.details["current_layout_version"] == 1


def test_identity_cannot_change(store: ScenarioStore) -> None:
    scenario = make()
    store.add(scenario)
    for field, value in (
        ("tenant", "globex"),
        ("topology_id", "top_000099"),
        ("created_by", "eve"),
    ):
        with pytest.raises(ConflictError) as exc:
            store.update(scenario.evolve(version=2, **{field: value}), expected=(1, 0))
        assert exc.value.code == "scenario_identity_changed"
    assert store.get(scenario.id) == scenario


def test_list_is_tenant_scoped_and_ordered(store: ScenarioStore) -> None:
    for n, tenant in ((3, "acme"), (1, "acme"), (2, "globex")):
        store.add(make(n, tenant))
    assert [s.id for s in store.list(tenant="acme")] == ["scn_000001", "scn_000003"]
    assert [s.id for s in store.list(tenant="globex")] == ["scn_000002"]
    assert store.list(tenant="nobody") == ()


def test_delete_removes_only_that_record(store: ScenarioStore) -> None:
    store.add(make(1))
    store.add(make(2))
    store.delete("scn_000001")
    assert [s.id for s in store.list(tenant="acme")] == ["scn_000002"]
    with pytest.raises(ScenarioNotFoundError):
        store.delete("scn_000001")


def test_a_full_record_round_trips(store: ScenarioStore) -> None:
    scenario = make(
        project="p1",
        tags=("b", "a"),
        summary="x",
        status=ScenarioStatus.ARCHIVED,
        restore_status=ScenarioStatus.DRAFT,
        layout={"nodes": {"r1": {"x": 1.0, "y": 2.0}}, "notes": [], "view": {"zoom": 2.0}},
        layout_version=3,
        sharing={"audience": "users", "right": "edit", "users": ["bob", "carol"]},
        origin={"kind": "library_entry", "id": "lib_000001"},
        version=4,
    )
    store.add(scenario)
    assert store.get(scenario.id) == scenario


def test_the_sqlite_store_survives_a_reopen_and_detects_tampering(tmp_path: Path) -> None:
    path = tmp_path / "s.db"
    first = SqliteScenarioStore(path)
    scenario = make(layout={"nodes": {"r1": {"x": 1.0, "y": 2.0}}}, layout_version=1)
    first.add(scenario)
    first.close()
    reopened = SqliteScenarioStore(path)
    assert reopened.get(scenario.id) == scenario
    reopened.close()
    db = sqlite3.connect(path)
    db.execute("UPDATE scenarios SET owner = 'mallory' WHERE id = ?", (scenario.id,))
    db.commit()
    db.close()
    again = SqliteScenarioStore(path)
    with pytest.raises(InvariantViolationError) as exc:
        again.get(scenario.id)
    assert exc.value.code == "scenario_corrupt"
    with pytest.raises(InvariantViolationError):
        again.list(tenant="acme")
    again.close()


@pytest.mark.parametrize(
    "change",
    [
        {"status": ScenarioStatus.ARCHIVED},  # archived without restore_status
        {"restore_status": ScenarioStatus.DRAFT},  # restore_status while not archived
        {"draft_revision_id": None},  # a draft scenario needs its working draft
        {"status": ScenarioStatus.APPROVED},  # approved with a draft and no approved revision
        {"tags": tuple(f"t{i}" for i in range(21))},
        {"title": "   "},
        {"sharing": {"audience": "users"}},
        {"sharing": {"audience": "private", "right": "edit"}},
    ],
)
def test_inconsistent_records_are_refused(change: dict[str, Any]) -> None:
    from cyberrange.domain import DomainValidationError

    with pytest.raises(DomainValidationError):
        make(**change)


def test_delete_retires_the_topology_and_topology_access_follows(world) -> None:
    from cyberrange.scenarios import Right

    from .conftest import ADMIN, ALICE, BOB

    scenario = world.create()
    tid = scenario.topology_id
    assert not world.store.retired(tid)
    assert world.service.topology_access(BOB, [tid, "top_none"]) == {
        tid: Right.VIEW,
        "top_none": True,
    }
    world.service.delete(ALICE, scenario.id)
    assert world.store.retired(tid)
    assert world.service.topology_access(BOB, [tid]) == {tid: None}
    assert world.service.topology_access(ADMIN, [tid]) == {tid: Right.EDIT}
