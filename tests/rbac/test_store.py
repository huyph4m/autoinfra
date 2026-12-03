"""Both stores obey one contract: versions, tombstones, assignments, durability."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from cyberrange.domain import DEFAULT_EPOCH, ConflictError
from cyberrange.rbac import (
    Assignment,
    AssignmentScope,
    RbacStore,
    RoleRecord,
    SqliteRbacStore,
    role_content_hash,
)

from .conftest import World


def record(version: int = 1, tenant: str | None = "acme", perms=("catalog.view",)) -> RoleRecord:
    return RoleRecord(
        id="acme.viewer",
        tenant=tenant,
        version=version,
        description="d",
        permissions=perms,
        content_hash=role_content_hash("acme.viewer", tenant, perms, "d"),
        created_by="usr_root",
        created_at=DEFAULT_EPOCH,
    )


def assignment(aid: str = "rol_1", user: str = "usr_a", role: str = "viewer") -> Assignment:
    return Assignment(
        id=aid,
        user_id=user,
        role=role,
        scope=AssignmentScope.TENANT,
        tenant="acme",
        role_hash="sha256:" + "0" * 64,
        created_by="usr_root",
        created_at=DEFAULT_EPOCH,
    )


def test_role_versions_append_in_order_and_refuse_gaps(world: World) -> None:
    store: RbacStore = world.store
    store.put_role(record(1))
    store.put_role(record(2, perms=("catalog.view", "topology.view")))
    assert [r.version for r in store.role_versions("acme", "acme.viewer")] == [1, 2]
    latest = store.latest_role("acme", "acme.viewer")
    assert latest is not None and latest.version == 2
    for bad in (record(2), record(4)):
        with pytest.raises(ConflictError) as info:
            store.put_role(bad)
        assert info.value.code == "version_conflict"
    assert store.latest_role("globex", "acme.viewer") is None  # keyed by tenant
    assert [r.version for r in store.latest_roles()] == [2]


def test_assignments_revoke_once_and_keep_history(world: World) -> None:
    store: RbacStore = world.store
    store.add_assignment(assignment("rol_1"))
    store.add_assignment(assignment("rol_2", role="auditor"))
    with pytest.raises(ConflictError):
        store.add_assignment(assignment("rol_1"))
    assert [a.id for a in store.active_for_user("usr_a")] == ["rol_1", "rol_2"]
    at = DEFAULT_EPOCH + timedelta(minutes=5)
    revoked = store.revoke_assignment("rol_1", "usr_root", at)
    assert revoked is not None and revoked.revoked_by == "usr_root" and not revoked.active
    assert store.revoke_assignment("rol_1", "usr_root", at) is None  # only once
    assert store.revoke_assignment("rol_missing", "usr_root", at) is None
    assert [a.id for a in store.active_for_user("usr_a")] == ["rol_2"]
    assert [a.id for a in store.assignments()] == ["rol_1", "rol_2"]  # history kept
    fetched = store.get_assignment("rol_1")
    assert fetched is not None and fetched.revoked_at == at


def test_sqlite_state_survives_closing_and_reopening(tmp_path: Path) -> None:
    path = tmp_path / "rbac.db"
    first = SqliteRbacStore(path)
    first.put_role(record(1))
    first.add_assignment(assignment())
    first.close()
    second = SqliteRbacStore(path)
    assert second.latest_role("acme", "acme.viewer") == record(1)
    assert [a.id for a in second.active_for_user("usr_a")] == ["rol_1"]
    second.close()


def test_a_role_record_with_a_wrong_hash_is_refused() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RoleRecord(
            id="acme.viewer",
            tenant="acme",
            version=1,
            permissions=("catalog.view",),
            content_hash="sha256:" + "0" * 64,
            created_by="u",
            created_at=DEFAULT_EPOCH,
        )


def test_assignment_scope_shape_is_enforced() -> None:
    from pydantic import ValidationError

    base = assignment().model_dump()
    for bad in (
        {"scope": AssignmentScope.PLATFORM},  # a platform assignment names no tenant
        {"scope": AssignmentScope.PROJECT},  # a project assignment needs a project
        {"project": "p1"},  # a tenant assignment has none
    ):
        with pytest.raises(ValidationError):
            Assignment(**{**base, **bad})
