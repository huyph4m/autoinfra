"""Parametrized suite for InMemorySettingsStore and SqliteSettingsStore (T70 c8, c7)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    IdempotencyConflictError,
    IdPrefix,
    SequentialIdFactory,
)
from cyberrange.platform_settings import (
    InMemorySettingsStore,
    SettingRevisionConflictError,
    SettingsStore,
    SqliteSettingsStore,
    StoredSettingInvalidError,
)


@pytest.fixture(params=["memory", "sqlite"])
def store_factory(request: pytest.FixtureRequest, tmp_path: Path) -> Callable[[], SettingsStore]:
    if request.param == "memory":
        shared = InMemorySettingsStore()
        return lambda: shared
    db_path = tmp_path / "settings.db"
    return lambda: SqliteSettingsStore(db_path)


def test_store_put_get_list_unset_and_persistence(
    store_factory: Callable[[], SettingsStore],
) -> None:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    store = store_factory()
    try:
        assert isinstance(store, SettingsStore)
        assert store.get("job_workers") is None
        assert store.has_key("job_workers") is False
        assert store.current_revision("job_workers") == 0
        assert store.list_all() == ()

        first, replayed = store.put(
            key="job_workers",
            value=8,
            expected_revision=0,
            change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=clock.now(),
            updated_by="usr_admin",
        )
        assert not replayed
        assert first.revision == 1
        assert first.value == 8
        assert first.change_id == "stg_000001"
        assert store.has_key("job_workers") is True
        assert store.current_revision("job_workers") == 1

        clock.advance(10)
        second, replayed2 = store.put(
            key="health_scheduler",
            value=True,
            expected_revision=None,
            change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=clock.now(),
            updated_by="usr_admin",
        )
        assert not replayed2 and second.revision == 1
        assert [r.key for r in store.list_all()] == ["health_scheduler", "job_workers"]
    finally:
        store.close()

    # Reopening preserves records and revision counters (durable on sqlite; shared in memory).
    reopened = store_factory()
    try:
        loaded = reopened.get("job_workers")
        assert loaded is not None and loaded.value == 8 and loaded.revision == 1
        had_stored, rev_after_unset = reopened.unset("job_workers", expected_revision=1)
        assert had_stored is True and rev_after_unset == 2
        assert reopened.get("job_workers") is None
        assert reopened.current_revision("job_workers") == 2

        # Unsetting an already-absent key is idempotent and does not bump revision further.
        had_again, rev_again = reopened.unset("job_workers")
        assert had_again is False and rev_again == 2
    finally:
        reopened.close()


def test_store_compare_and_set_rejects_stale_and_aba_revisions(
    store_factory: Callable[[], SettingsStore],
) -> None:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    store = store_factory()
    try:
        with pytest.raises(SettingRevisionConflictError) as err0:
            store.put(
                key="job_workers",
                value=8,
                expected_revision=1,
                change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
                updated_at=clock.now(),
                updated_by="usr_admin",
            )
        assert err0.value.code == "revision_conflict"

        rec1, _ = store.put(
            key="job_workers",
            value=8,
            expected_revision=0,
            change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=clock.now(),
            updated_by="usr_admin",
        )
        assert rec1.revision == 1

        # Stale revision 0 fails now that revision is 1.
        with pytest.raises(SettingRevisionConflictError) as err1:
            store.put(
                key="job_workers",
                value=12,
                expected_revision=0,
                change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
                updated_at=clock.now(),
                updated_by="usr_admin",
            )
        assert err1.value.details["current_revision"] == 1

        # Stale unset revision also fails.
        with pytest.raises(SettingRevisionConflictError):
            store.unset("job_workers", expected_revision=0)

        # ABA protection: after unset (rev 1 -> 2), writing with old expected_revision=0 or 1 fails!
        store.unset("job_workers", expected_revision=1)
        for stale in (0, 1):
            with pytest.raises(SettingRevisionConflictError):
                store.put(
                    key="job_workers",
                    value=16,
                    expected_revision=stale,
                    change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
                    updated_at=clock.now(),
                    updated_by="usr_admin",
                )
        rec3, _ = store.put(
            key="job_workers",
            value=16,
            expected_revision=2,
            change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=clock.now(),
            updated_by="usr_admin",
        )
        assert rec3.revision == 3 and rec3.value == 16
    finally:
        store.close()


def test_store_idempotency_replay_and_conflict(
    store_factory: Callable[[], SettingsStore],
) -> None:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    store = store_factory()
    try:
        first, replayed1 = store.put(
            key="audit_page_max",
            value=1000,
            expected_revision=0,
            change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=clock.now(),
            updated_by="usr_admin",
            idempotency_key="idem-1",
            payload_hash="sha256:aaa",
        )
        assert replayed1 is False and first.revision == 1

        # Repeating with the same idempotency key and payload replays revision 1 even though
        # expected_revision=0 is passed again.
        clock.advance(60)
        second, replayed2 = store.put(
            key="audit_page_max",
            value=1000,
            expected_revision=0,
            change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
            updated_at=clock.now(),
            updated_by="usr_admin",
            idempotency_key="idem-1",
            payload_hash="sha256:aaa",
        )
        assert replayed2 is True
        assert second == first
        assert store.current_revision("audit_page_max") == 1

        # Reusing the same idempotency key with a different payload raises idempotency_conflict.
        with pytest.raises(IdempotencyConflictError) as conflict:
            store.put(
                key="audit_page_max",
                value=2000,
                expected_revision=0,
                change_id=ids.new_id(IdPrefix.SETTING_CHANGE),
                updated_at=clock.now(),
                updated_by="usr_admin",
                idempotency_key="idem-1",
                payload_hash="sha256:bbb",
            )
        assert conflict.value.code == "idempotency_conflict"
    finally:
        store.close()


def test_corrupt_stored_row_fails_closed_without_echoing_and_unset_recovers(
    store_factory: Callable[[], SettingsStore],
) -> None:
    marker = "CORRUPT-SECRET-PAYLOAD-99182"
    store = store_factory()
    try:
        store.seed_raw("job_workers", "{bad json " + marker)  # type: ignore[attr-defined]
        assert store.has_key("job_workers") is True
        with pytest.raises(StoredSettingInvalidError) as err:
            store.get("job_workers")
        assert err.value.code == "stored_setting_invalid"
        assert err.value.details["key"] == "job_workers"
        assert marker not in str(err.value) and marker not in repr(err.value.details)

        had_stored, _ = store.unset("job_workers")
        assert had_stored is True
        assert store.get("job_workers") is None
    finally:
        store.close()
