"""State store: per tenant, instance and node; secret material; durable receipts."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from cyberrange.domain import DomainValidationError
from cyberrange.iac import FilesystemStateStore, InMemoryStateStore, StateKey, StateStore
from cyberrange.iac.testing import MARKER, OTHER_TENANT, TENANT, make_env


def build(kind: str, tmp_path: Path) -> StateStore:
    return InMemoryStateStore() if kind == "memory" else FilesystemStateStore(tmp_path / "state")


@pytest.fixture(params=["memory", "filesystem"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> StateStore:
    return build(request.param, tmp_path)


def test_state_is_scoped_by_tenant_instance_and_node(store: StateStore) -> None:
    a = StateKey(TENANT, "res_000001", "web")
    store.put(a, b"state-a")
    assert store.get(a) == b"state-a"
    assert store.get(StateKey(OTHER_TENANT, "res_000001", "web")) is None
    assert store.get(StateKey(TENANT, "res_000002", "web")) is None
    assert store.get(StateKey(TENANT, "res_000001", "db")) is None
    assert store.keys(OTHER_TENANT) == ()
    assert store.keys(TENANT) == (a,)


def test_listing_never_carries_state(store: StateStore) -> None:
    key = StateKey(TENANT, "res_000001", "web")
    store.put(key, MARKER.encode())
    listed = store.keys(TENANT)
    assert MARKER not in repr(listed) and MARKER not in str(listed)


def test_delete_is_idempotent(store: StateStore) -> None:
    key = StateKey(TENANT, "res_000001", "web")
    store.put(key, b"x")
    store.delete(key)
    store.delete(key)
    assert store.get(key) is None and store.keys(TENANT) == ()


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", " x", "x\x00y", "a" * 200])
def test_a_key_part_cannot_address_a_path(bad: str) -> None:
    with pytest.raises(DomainValidationError):
        StateKey(TENANT, bad, "web")


def test_filesystem_store_is_private_and_survives_reopen(tmp_path: Path) -> None:
    root = tmp_path / "state"
    first = FilesystemStateStore(root)
    key = StateKey(TENANT, "res_000001", "web")
    first.put(key, b"secret-state")
    assert stat.S_IMODE(os.stat(root).st_mode) == 0o700
    files = [p for p in root.rglob("*") if p.is_file()]
    assert files and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in files)
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o700 for p in root.rglob("*") if p.is_dir())
    reopened = FilesystemStateStore(root)
    assert reopened.get(key) == b"secret-state"
    assert reopened.keys(TENANT) == (key,)


def test_receipts_persist_so_idempotency_survives_a_restart(tmp_path: Path) -> None:
    root = tmp_path / "state"
    env = make_env(states=FilesystemStateStore(root), workdir_root=tmp_path / "work")
    record = env.publish()
    binding = env.binding(record, "web")
    first = env.runner.apply(env.request(binding, "k1"))
    env2 = make_env(states=FilesystemStateStore(root), workdir_root=tmp_path / "work2")
    env2.registry = env.registry  # same definitions
    env2.runner._source = env.runner._source
    again = env2.runner.apply(env.request(binding, "k1"))
    assert again == first
    assert env2.engine.runs == []  # the existing operation was returned; nothing ran


def test_filesystem_store_fsyncs_the_directory_after_the_atomic_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from cyberrange.iac import state as state_module

    store = state_module.FilesystemStateStore(tmp_path / "s")
    events: list[str] = []
    real_replace, real_fsync = os.replace, os.fsync
    synced_dirs: list[bool] = []

    def replace(src: object, dst: object) -> None:
        events.append("replace")
        real_replace(src, dst)  # type: ignore[arg-type]

    def fsync(fd: int) -> None:
        import stat

        is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        events.append("fsync-dir" if is_dir else "fsync-file")
        synced_dirs.append(is_dir)
        real_fsync(fd)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "fsync", fsync)
    store.put(StateKey("acme", "res_000001", "web"), b"{}")
    assert events.index("fsync-dir") > events.index("replace")
    assert events[-1] == "fsync-dir"
