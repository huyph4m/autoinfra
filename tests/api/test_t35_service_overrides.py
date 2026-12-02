"""T35 item 4: ``build_services(probe=..., artifacts=...)`` test-only overrides.

Production passes neither and gets the simulated probe and the default store; the overrides
replace (or wrap) exactly those two parts of the run controller."""

from __future__ import annotations

from typing import Any

from cyberrange.api import Settings, build_services
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.evidence import FilesystemArtifactStore, InMemoryArtifactStore
from cyberrange.runs import SimulatedRangeProbe


def _build(settings: Settings | None = None, **overrides: Any) -> Any:
    return build_services(
        settings or Settings(),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
        **overrides,
    )


def test_defaults_are_unchanged_when_no_override_is_given() -> None:
    services = _build()
    try:
        assert isinstance(services.probe, SimulatedRangeProbe)
        assert isinstance(services.artifacts, InMemoryArtifactStore)
        assert services.controller._probe is services.probe
        assert services.controller._artifacts is services.artifacts
    finally:
        services.close()


def test_the_sqlite_default_store_is_still_the_filesystem_store(tmp_path: Any) -> None:
    services = _build(Settings(storage="sqlite", data_dir=str(tmp_path)))
    try:
        assert isinstance(services.artifacts, FilesystemArtifactStore)
    finally:
        services.close()


def test_an_instance_replaces_the_probe_and_the_store_the_controller_uses() -> None:
    clock, ids = FixedClock(DEFAULT_EPOCH), SequentialIdFactory()
    probe = SimulatedRangeProbe(clock=clock, seed=3)
    store = InMemoryArtifactStore(clock=clock, ids=ids)
    services = _build(probe=probe, artifacts=store)
    try:
        assert services.probe is probe and services.controller._probe is probe
        assert services.artifacts is store and services.controller._artifacts is store
    finally:
        services.close()


def test_a_callable_receives_the_default_and_returns_the_replacement() -> None:
    seen: dict[str, Any] = {}

    class Wrapper:
        def __init__(self, inner: Any) -> None:
            self.inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

    def wrap_store(default: Any) -> Wrapper:
        seen["store"] = default
        return Wrapper(default)

    def wrap_probe(default: Any) -> Wrapper:
        seen["probe"] = default
        return Wrapper(default)

    services = _build(probe=wrap_probe, artifacts=wrap_store)
    try:
        assert isinstance(seen["store"], InMemoryArtifactStore)
        assert isinstance(seen["probe"], SimulatedRangeProbe)
        assert services.controller._artifacts.inner is seen["store"]
        assert services.controller._probe.inner is seen["probe"]
        assert services.artifacts is services.controller._artifacts
    finally:
        services.close()


def test_a_callable_store_object_is_a_replacement_not_a_factory() -> None:
    """A replacement store that happens to define ``__call__`` must not be misread as a
    factory and called with the default."""
    clock, ids = FixedClock(DEFAULT_EPOCH), SequentialIdFactory()

    class CallableStore(InMemoryArtifactStore):
        def __call__(self, default: Any) -> Any:  # pragma: no cover - must never run
            raise AssertionError("treated as a factory")

    store = CallableStore(clock=clock, ids=ids)
    services = _build(artifacts=store)
    try:
        assert services.artifacts is store
    finally:
        services.close()
