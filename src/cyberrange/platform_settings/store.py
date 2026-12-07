"""Settings stores: Protocol with in-memory and sqlite implementations (task T70).

Supports compare-and-set revisions (monotonic per key, preventing ABA races across resets)
and caller-scoped idempotency keys persisted alongside stored settings.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.domain import (
    CyberRangeError,
    IdempotencyConflictError,
    JsonData,
    SettingChangeId,
    canonical_json,
)
from cyberrange.platform_settings.errors import (
    SettingRevisionConflictError,
    StoredSettingInvalidError,
)
from cyberrange.platform_settings.models import StoredSetting


def _revision_conflict(key: str, expected: int, current: int) -> SettingRevisionConflictError:
    return SettingRevisionConflictError(
        f"setting {key!r} revision conflict: expected {expected}, current is {current}",
        details={"key": key, "expected_revision": expected, "current_revision": current},
    )


def _idempotency_conflict(key: str) -> IdempotencyConflictError:
    return IdempotencyConflictError(
        f"idempotency key was already used with a different value for setting {key!r}",
        details={"key": key},
    )


def _parse_stored(key: str, raw: str) -> StoredSetting:
    try:
        parsed = StoredSetting.from_json(raw)
    except CyberRangeError:
        raise StoredSettingInvalidError(key, reason_code="corrupt_stored_record") from None
    if parsed.key != key:
        raise StoredSettingInvalidError(key, reason_code="corrupt_stored_record")
    return parsed


@runtime_checkable
class SettingsStore(Protocol):
    """Durable or in-memory store of platform setting overrides."""

    def get(self, key: str) -> StoredSetting | None:
        """The stored override for ``key``, or ``None`` if unset."""
        ...

    def has_key(self, key: str) -> bool:
        """True if ``key`` currently has a stored row (even if corrupt before parsing)."""
        ...

    def list_all(self) -> tuple[StoredSetting, ...]:
        """Every stored override, sorted by ``key``."""
        ...

    def current_revision(self, key: str) -> int:
        """Current compare-and-set revision of ``key`` (``0`` if never modified)."""
        ...

    def put(
        self,
        *,
        key: str,
        value: JsonData,
        expected_revision: int | None,
        change_id: SettingChangeId,
        updated_at: datetime,
        updated_by: str,
        idempotency_key: str | None = None,
        payload_hash: str | None = None,
    ) -> tuple[StoredSetting, bool]:
        """Store ``value`` for ``key``. Returns ``(record, replayed)``."""
        ...

    def unset(
        self,
        key: str,
        *,
        expected_revision: int | None = None,
    ) -> tuple[bool, int]:
        """Remove any stored override for ``key`` (safe even on corrupt rows).

        Returns ``(had_stored_value, new_revision)``."""
        ...

    def close(self) -> None: ...


class InMemorySettingsStore:
    """Thread-safe in-memory :class:`SettingsStore`."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rows: dict[str, str] = {}
        self._revisions: dict[str, int] = {}
        self._idempotency: dict[tuple[str, str, str], tuple[str, StoredSetting]] = {}

    def seed_raw(self, key: str, raw_json: str, *, revision: int = 1) -> None:
        """Test helper: plant a raw JSON payload directly (for corrupt/invalid start-up tests)."""
        with self._lock:
            self._rows[key] = raw_json
            self._revisions[key] = max(revision, self._revisions.get(key, 0))

    def get(self, key: str) -> StoredSetting | None:
        with self._lock:
            raw = self._rows.get(key)
        if raw is None:
            return None
        return _parse_stored(key, raw)

    def has_key(self, key: str) -> bool:
        with self._lock:
            return key in self._rows

    def list_all(self) -> tuple[StoredSetting, ...]:
        with self._lock:
            items = sorted(self._rows.items())
        return tuple(_parse_stored(key, raw) for key, raw in items)

    def current_revision(self, key: str) -> int:
        with self._lock:
            return self._revisions.get(key, 0)

    def put(
        self,
        *,
        key: str,
        value: JsonData,
        expected_revision: int | None,
        change_id: SettingChangeId,
        updated_at: datetime,
        updated_by: str,
        idempotency_key: str | None = None,
        payload_hash: str | None = None,
    ) -> tuple[StoredSetting, bool]:
        fingerprint = payload_hash if payload_hash is not None else canonical_json(value)
        with self._lock:
            if idempotency_key is not None:
                idem_slot = (updated_by, key, idempotency_key)
                existing = self._idempotency.get(idem_slot)
                if existing is not None:
                    saved_fp, saved_record = existing
                    if saved_fp != fingerprint:
                        raise _idempotency_conflict(key)
                    return saved_record, True

            current = self._revisions.get(key, 0)
            if expected_revision is not None and expected_revision != current:
                raise _revision_conflict(key, expected_revision, current)

            next_rev = current + 1
            record = StoredSetting(
                key=key,
                value=value,
                revision=next_rev,
                change_id=change_id,
                updated_at=updated_at,
                updated_by=updated_by,
            )
            self._rows[key] = record.to_json()
            self._revisions[key] = next_rev
            if idempotency_key is not None:
                self._idempotency[(updated_by, key, idempotency_key)] = (fingerprint, record)
            return record, False

    def unset(
        self,
        key: str,
        *,
        expected_revision: int | None = None,
    ) -> tuple[bool, int]:
        with self._lock:
            current = self._revisions.get(key, 0)
            if expected_revision is not None and expected_revision != current:
                raise _revision_conflict(key, expected_revision, current)
            existed = self._rows.pop(key, None) is not None
            if existed:
                next_rev = current + 1
                self._revisions[key] = next_rev
                return True, next_rev
            return False, current

    def close(self) -> None:
        return None


class SqliteSettingsStore:
    """Thread-safe SQLite :class:`SettingsStore`."""

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS platform_settings (
        key TEXT PRIMARY KEY,
        revision INTEGER NOT NULL,
        data TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS platform_setting_revisions (
        key TEXT PRIMARY KEY,
        revision INTEGER NOT NULL
    );
    CREATE TABLE IF NOT EXISTS platform_setting_idempotency (
        actor TEXT NOT NULL,
        key TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        data TEXT NOT NULL,
        PRIMARY KEY (actor, key, idempotency_key)
    );
    """

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self._path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(self._SCHEMA)

    def seed_raw(self, key: str, raw_json: str, *, revision: int = 1) -> None:
        """Test helper: plant a raw JSON payload directly (for corrupt/invalid start-up tests)."""
        with self._lock:
            cur = self._current_unlocked(key)
            rev = max(revision, cur)
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "INSERT OR REPLACE INTO platform_settings (key, revision, data) "
                    "VALUES (?, ?, ?)",
                    (key, rev, raw_json),
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO platform_setting_revisions (key, revision) "
                    "VALUES (?, ?)",
                    (key, rev),
                )
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def _current_unlocked(self, key: str) -> int:
        row = self._db.execute(
            "SELECT revision FROM platform_setting_revisions WHERE key = ?",
            (key,),
        ).fetchone()
        if row is not None:
            return int(row[0])
        fallback = self._db.execute(
            "SELECT revision FROM platform_settings WHERE key = ?",
            (key,),
        ).fetchone()
        return int(fallback[0]) if fallback is not None else 0

    def get(self, key: str) -> StoredSetting | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM platform_settings WHERE key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        return _parse_stored(key, str(row[0]))

    def has_key(self, key: str) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM platform_settings WHERE key = ?",
                (key,),
            ).fetchone()
        return row is not None

    def list_all(self) -> tuple[StoredSetting, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT key, data FROM platform_settings ORDER BY key ASC"
            ).fetchall()
        return tuple(_parse_stored(str(k), str(raw)) for k, raw in rows)

    def current_revision(self, key: str) -> int:
        with self._lock:
            return self._current_unlocked(key)

    def put(
        self,
        *,
        key: str,
        value: JsonData,
        expected_revision: int | None,
        change_id: SettingChangeId,
        updated_at: datetime,
        updated_by: str,
        idempotency_key: str | None = None,
        payload_hash: str | None = None,
    ) -> tuple[StoredSetting, bool]:
        fingerprint = payload_hash if payload_hash is not None else canonical_json(value)
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                if idempotency_key is not None:
                    idem = self._db.execute(
                        "SELECT fingerprint, data FROM platform_setting_idempotency "
                        "WHERE actor = ? AND key = ? AND idempotency_key = ?",
                        (updated_by, key, idempotency_key),
                    ).fetchone()
                    if idem is not None:
                        saved_fp, saved_raw = str(idem[0]), str(idem[1])
                        if saved_fp != fingerprint:
                            raise _idempotency_conflict(key)
                        record = _parse_stored(key, saved_raw)
                        self._db.execute("COMMIT")
                        return record, True

                current = self._current_unlocked(key)
                if expected_revision is not None and expected_revision != current:
                    raise _revision_conflict(key, expected_revision, current)

                next_rev = current + 1
                record = StoredSetting(
                    key=key,
                    value=value,
                    revision=next_rev,
                    change_id=change_id,
                    updated_at=updated_at,
                    updated_by=updated_by,
                )
                serialized = record.to_json()
                self._db.execute(
                    "INSERT OR REPLACE INTO platform_settings (key, revision, data) "
                    "VALUES (?, ?, ?)",
                    (key, next_rev, serialized),
                )
                self._db.execute(
                    "INSERT OR REPLACE INTO platform_setting_revisions (key, revision) "
                    "VALUES (?, ?)",
                    (key, next_rev),
                )
                if idempotency_key is not None:
                    self._db.execute(
                        "INSERT INTO platform_setting_idempotency "
                        "(actor, key, idempotency_key, fingerprint, data) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (updated_by, key, idempotency_key, fingerprint, serialized),
                    )
                self._db.execute("COMMIT")
                return record, False
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def unset(
        self,
        key: str,
        *,
        expected_revision: int | None = None,
    ) -> tuple[bool, int]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                current = self._current_unlocked(key)
                if expected_revision is not None and expected_revision != current:
                    raise _revision_conflict(key, expected_revision, current)
                cur = self._db.execute(
                    "DELETE FROM platform_settings WHERE key = ?",
                    (key,),
                )
                existed = cur.rowcount > 0
                if existed:
                    next_rev = current + 1
                    self._db.execute(
                        "INSERT OR REPLACE INTO platform_setting_revisions (key, revision) "
                        "VALUES (?, ?)",
                        (key, next_rev),
                    )
                    self._db.execute("COMMIT")
                    return True, next_rev
                self._db.execute("COMMIT")
                return False, current
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def close(self) -> None:
        with self._lock:
            self._db.close()
