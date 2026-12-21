# ruff: noqa: F811  (fixtures are re-exported from the session harness and used as arguments)
"""Sharing an instance, on the session-authenticated harness (members come from identity)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from cyberrange.domain import DEFAULT_EPOCH

from ..core.harness import (  # noqa: F401
    OTHER_TENANT,
    Person,
    SessionApp,
    make_session_app,
    root,
    sapp,
)


@pytest.fixture
def alice(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "alice", "template_owner", "trainer")


@pytest.fixture
def bob(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "bob", "trainee")


@pytest.fixture
def zed(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "zed", "tenant_admin", tenants=[OTHER_TENANT], scope="platform")


def window() -> dict[str, str]:
    start = DEFAULT_EPOCH + timedelta(hours=1)
    return {"start": start.isoformat(), "end": (start + timedelta(hours=4)).isoformat()}


@pytest.fixture
def instance(sapp: SessionApp, alice: Person) -> dict[str, Any]:
    document = sapp.post("/catalog/templates/inline-dut/instantiate", alice, {}).json()["topology"]
    made = sapp.post("/scenarios", alice, {"title": "Lab", "topology": document})
    sid = made.json()["id"]
    assert sapp.post(f"/scenarios/{sid}/submit", alice, {}).status_code == 200
    assert sapp.post(f"/scenarios/{sid}/approve", alice, {}).status_code == 200
    for inv_site in sapp.services.inventory.sites:
        sapp.services.ipam.assign_user_ranges_from_site(
            actor="test-bootstrap",
            tenant=alice.tenant,
            user=alice.id,
            site=inv_site,
        )
    launched = sapp.post("/instances", alice, {"scenario_id": sid, "window": window()})
    assert launched.status_code == 202, launched.text
    return launched.json()["instance"]


def test_a_shared_member_can_view_but_not_change_or_read_access(
    sapp: SessionApp, alice: Person, bob: Person, instance: dict[str, Any]
) -> None:
    path = f"/instances/{instance['id']}"
    assert sapp.get(path, bob).status_code == 404  # not shared yet: no hint it exists
    assert sapp.get("/instances", bob).json()["total"] == 0

    shared = sapp.call("PUT", f"{path}/sharing", alice, json={"users": [bob.id]})
    assert shared.status_code == 200, shared.text
    assert shared.json()["instance"]["shared_with"] == [bob.id]

    assert sapp.get(path, bob).status_code == 200
    assert sapp.get(f"{path}/status", bob).status_code == 200
    assert [i["id"] for i in sapp.get("/instances", bob).json()["items"]] == [instance["id"]]
    assert sapp.get(f"{path}/access", bob).status_code == 403
    assert sapp.post(f"{path}/teardown", bob, {}).status_code == 403
    changed = sapp.call("PUT", f"{path}/sharing", bob, json={"users": []})
    assert changed.status_code == 403 and changed.json()["code"] == "instance_manage_required"

    unshared = sapp.call("PUT", f"{path}/sharing", alice, json={"users": []})
    assert unshared.status_code == 200
    assert sapp.get(path, bob).status_code == 404


def test_sharing_names_tenant_members_only(
    sapp: SessionApp, alice: Person, instance: dict[str, Any], zed: Person
) -> None:
    path = f"/instances/{instance['id']}/sharing"
    for users in (["ghost"], [zed.id]):  # unknown, and a user of another tenant
        refused = sapp.call("PUT", path, alice, json={"users": users})
        assert refused.status_code == 422 and refused.json()["code"] == "sharing_invalid"
        assert refused.json()["details"] == {"not_members": 1}
    assert sapp.call("PUT", path, alice, json={"users": ["a" * 200]}).status_code == 422


def test_another_tenant_cannot_see_or_share_the_instance(
    sapp: SessionApp, instance: dict[str, Any], zed: Person
) -> None:
    other = sapp.call("PUT", f"/instances/{instance['id']}/sharing", zed, json={"users": []})
    missing = sapp.call("PUT", "/instances/ins_999999/sharing", zed, json={"users": []})
    assert other.status_code == missing.status_code == 404
    assert other.json()["details"] == missing.json()["details"] == {}
