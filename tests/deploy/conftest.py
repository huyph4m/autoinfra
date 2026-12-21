"""Shared helpers for the T58 deployment suites."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
OPERATIONS = ROOT / "docs" / "operations"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "container: builds and runs the container image; needs a container runtime and "
        "CYBERRANGE_RUN_CONTAINER_TESTS=1 (opt-in, never in the default gate)",
    )


def load_script(name: str) -> ModuleType:
    """Import ``deploy/<name>.py`` (the deploy directory is not a package)."""
    spec = importlib.util.spec_from_file_location(f"deploy_{name}", DEPLOY / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="session")
def render_module() -> ModuleType:
    return load_script("render_configuration")


@pytest.fixture(scope="session")
def entrypoint_module() -> ModuleType:
    return load_script("entrypoint")
