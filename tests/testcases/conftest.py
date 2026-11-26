"""Shared fixtures for the test-case catalog and resolver tests (T12).

The resolver always resolves against the capability manifests in the adapter registry,
never against hard-coded tool names, so every fixture builds the registry from the real T11
manifests (trex, ostinato, atomic-red-team, caldera) via
:mod:`cyberrange.testcases.fixtures`; there are no stand-in manifests.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from cyberrange.adapters import AdapterRegistry
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    NullAuditSink,
    RecordingAuditSink,
    SequentialIdFactory,
)
from cyberrange.policy import PolicyEngine, load_default_bundle
from cyberrange.testcases import StimulusResolver, TestCaseCatalog, load_default_catalog
from cyberrange.testcases.fixtures import approve, build_stimulus_registry, stimulus_manifests

from . import _fixtures as fx


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(DEFAULT_EPOCH)


@pytest.fixture
def ids() -> SequentialIdFactory:
    return SequentialIdFactory()


@pytest.fixture
def engine() -> PolicyEngine:
    return PolicyEngine(load_default_bundle())


@pytest.fixture
def catalog(clock: FixedClock, ids: SequentialIdFactory) -> TestCaseCatalog:
    return load_default_catalog(clock=clock, ids=ids)


@pytest.fixture
def registry(clock: FixedClock, ids: SequentialIdFactory) -> AdapterRegistry:
    return build_stimulus_registry(clock=clock, ids=ids)


@pytest.fixture
def audit() -> RecordingAuditSink:
    return RecordingAuditSink()


@pytest.fixture
def make_resolver(
    clock: FixedClock,
    ids: SequentialIdFactory,
    engine: PolicyEngine,
) -> Callable[..., StimulusResolver]:
    """Build a resolver, defaulting the catalog/registry but letting a test override them."""

    def _make(
        *,
        catalog: TestCaseCatalog | None = None,
        registry: AdapterRegistry | None = None,
        audit: RecordingAuditSink | None = None,
    ) -> StimulusResolver:
        cat = catalog if catalog is not None else load_default_catalog(clock=clock, ids=ids)
        reg = registry if registry is not None else build_stimulus_registry(clock=clock, ids=ids)
        return StimulusResolver(
            catalog=cat,
            registry=reg,
            policy=engine,
            clock=clock,
            ids=ids,
            approvals=fx.lookup(),
            audit=audit if audit is not None else RecordingAuditSink(),
        )

    return _make


def registry_in_order(order, *, site: str | None = None) -> AdapterRegistry:
    """A registry whose manifests are registered in the given name order (determinism)."""
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    by_name = {m.name: m for m in stimulus_manifests()}
    reg = AdapterRegistry(clock=clock, ids=ids, audit=NullAuditSink())
    for name in order:
        reg.register(approve(by_name[name], clock=clock, ids=ids), site=site)
    return reg
