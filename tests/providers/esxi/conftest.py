"""Fixtures for the vCenter-under-IaC tests: one fake world per test."""

from __future__ import annotations

import pytest

from cyberrange.providers.esxi.iac_testing import World, make_world


@pytest.fixture
def world() -> World:
    return make_world()
