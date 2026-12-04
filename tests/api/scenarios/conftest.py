# ruff: noqa: F811  (fixtures are re-exported from the session harness and used as arguments)
from typing import Any

import pytest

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
    return sapp.invite(root, "alice", "template_owner")


@pytest.fixture
def bob(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "bob", "template_owner")


@pytest.fixture
def viewer(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "vee", "viewer")


@pytest.fixture
def zed(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "zed", "template_owner", tenants=[OTHER_TENANT], scope="platform")


@pytest.fixture
def document(sapp: SessionApp, alice: Person) -> dict[str, Any]:
    response = sapp.post("/catalog/templates/inline-dut/instantiate", alice, {})
    assert response.status_code == 200, response.text
    return response.json()["topology"]


@pytest.fixture
def carol(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "carol", "trainer")
