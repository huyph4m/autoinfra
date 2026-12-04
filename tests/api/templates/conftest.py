# ruff: noqa: F811  (fixtures are re-exported from the session harness and used as arguments)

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
def carol(sapp: SessionApp, root: Person) -> Person:
    return sapp.invite(root, "carol", "trainer")
