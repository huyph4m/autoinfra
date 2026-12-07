"""Knowledge center stores: a protocol with in-memory and sqlite implementations (tasks T55, T81).

Both enforce the same rules themselves, not only the service above them:

* ``publish`` adds a scenario entry with its first version (and script) atomically, and refuses
  an existing ID;
* ``create_draft`` adds a draft entry at version 0 atomically, and ``delete_draft`` removes a
  draft entry together with its assets and pending uploads in one transaction;
* ``update_entry`` is a compare-and-set on ``Entry.revision``; a version is only ever added
  together with the entry bump that points at it (``add_version``), and versions and script
  versions are append-only with consecutive numbers (a stale writer gets a conflict);
* identity (ID, kind, tenant, creation time) never changes;
* ``migrate`` upgrades pre-T81 records (entries and versions written before ``kind`` existed)
  to ``kind="scenario"`` with all data intact;
* assets and uploads are tenant-attributed so usage can be summed per tenant.

Every sqlite load re-validates the record and cross-checks the indexed columns.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import (
    DEFAULT_MAX_DOCUMENT_BYTES,
    ConflictError,
    DomainValidationError,
    InvariantViolationError,
    load_json,
)
from cyberrange.knowledge.errors import (
    AssetNotFoundError,
    EntryNotFoundError,
    EntryStateError,
    EntryVersionConflictError,
)
from cyberrange.knowledge.models import (
    Asset,
    Entry,
    EntryAudience,
    EntryStatus,
    EntryVersion,
    ScriptVersion,
    Upload,
)


@runtime_checkable
class KnowledgeStore(Protocol):
    def publish(self, entry: Entry, version: EntryVersion, script: ScriptVersion | None) -> None:
        """Add a new entry with version 1 (and optionally script 1) in one step."""
        ...

    def create_draft(self, entry: Entry) -> None:
        """Add a new draft entry (version 0) in one step."""
        ...

    def delete_draft(self, entry_id: str, *, expected_revision: int) -> tuple[Asset, ...]:
        """Remove a draft entry, its assets and its pending uploads; returns removed assets."""
        ...

    def migrate(self) -> int:
        """Upgrade pre-T81 entries without ``kind`` to ``kind="scenario"``; returns count."""
        ...

    def get_entry(self, entry_id: str) -> Entry:
        """The entry or ``EntryNotFoundError``."""
        ...

    def update_entry(self, entry: Entry, *, expected_revision: int) -> None:
        """Replace the stored entry if its ``revision`` is ``expected_revision``."""
        ...

    def add_version(self, entry: Entry, version: EntryVersion, *, expected_revision: int) -> None:
        """Append a version and replace the entry (which must point at it) in one step."""
        ...

    def entries_for(self, tenant: str) -> tuple[Entry, ...]:
        """The tenant's entries and every platform-audience entry, ordered by creation then ID.
        Visibility beyond that is the service's decision."""
        ...

    def version(self, entry_id: str, number: int) -> EntryVersion: ...

    def versions(self, entry_id: str) -> tuple[EntryVersion, ...]:
        """Every version, oldest first."""
        ...

    def add_script(self, script: ScriptVersion) -> None:
        """Append a script version; its number must be the next one (else a conflict)."""
        ...

    def scripts(self, entry_id: str) -> tuple[ScriptVersion, ...]:
        """Every script version, oldest first."""
        ...

    def add_asset(self, asset: Asset) -> None: ...

    def asset(self, entry_id: str, asset_id: str) -> Asset: ...

    def assets(self, entry_id: str) -> tuple[Asset, ...]:
        """The entry's assets, oldest first."""
        ...

    def delete_asset(self, asset_id: str) -> None: ...

    def tenant_bytes(self, tenant: str) -> int:
        """Bytes of the tenant's assets plus the declared size of its uploads in progress."""
        ...

    def digest_in_use(self, digest: str) -> bool: ...

    def add_upload(self, upload: Upload) -> None: ...

    def upload(self, upload_id: str) -> Upload: ...

    def uploads_for(self, tenant: str) -> tuple[Upload, ...]:
        """The tenant's uploads in progress, oldest first (by creation time, then ID)."""
        ...

    def update_upload(self, upload: Upload, *, expected_received: int) -> None: ...

    def delete_upload(self, upload_id: str) -> None: ...


def _entry_not_found() -> EntryNotFoundError:
    return EntryNotFoundError("library entry not found", details={})


def _asset_not_found() -> AssetNotFoundError:
    return AssetNotFoundError("asset not found", details={})


def _entry_conflict(stored: Entry) -> EntryVersionConflictError:
    return EntryVersionConflictError(
        f"entry {stored.id} changed: its current revision is {stored.revision}",
        details={"entry_id": stored.id, "current_revision": stored.revision},
    )


_IDENTITY = ("id", "kind", "tenant", "created_at")


def _check_entry_update(stored: Entry, new: Entry, expected: int) -> None:
    if stored.revision != expected:
        raise _entry_conflict(stored)
    for name in _IDENTITY:
        if getattr(stored, name) != getattr(new, name):
            raise ConflictError(
                f"entry {stored.id}: {name} cannot change",
                code="entry_identity_changed",
                details={"entry_id": stored.id, "field": name},
            )
    if new.revision != expected + 1:
        raise InvariantViolationError(
            "an entry update must bump its revision by one", code="entry_revision_skipped"
        )


def _check_draft(entry: Entry) -> None:
    if entry.status is not EntryStatus.DRAFT or entry.current_version != 0 or entry.draft is None:
        raise InvariantViolationError(
            "a draft entry must start at version 0 in draft status",
            code="draft_state_invalid",
        )


def _check_delete_draft(stored: Entry, expected: int, version_count: int) -> None:
    if stored.revision != expected:
        raise _entry_conflict(stored)
    if stored.status is not EntryStatus.DRAFT or version_count > 0:
        raise EntryStateError(
            "only a draft entry can be deleted",
            code="entry_not_draft",
            details={"status": stored.status.value},
        )


def _check_version(entry: Entry, version: EntryVersion, existing: int) -> None:
    if version.entry_id != entry.id or version.number != existing + 1:
        raise EntryVersionConflictError(
            "versions are consecutive",
            details={"entry_id": entry.id, "current_version": existing},
        )
    if version.kind != entry.kind:
        raise InvariantViolationError(
            "version kind must match the entry kind", code="entry_kind_mismatch"
        )
    if entry.current_version != version.number:
        raise InvariantViolationError(
            "the entry must point at the version it adds", code="entry_version_mismatch"
        )


def _check_script(script: ScriptVersion, existing: int) -> None:
    if script.number != existing + 1:
        raise EntryVersionConflictError(
            "the script was changed meanwhile",
            details={"entry_id": script.entry_id, "current_script_version": existing},
        )


class InMemoryKnowledgeStore:
    """Thread-safe in-memory store."""

    def __init__(self) -> None:
        self._entries: dict[str, Entry] = {}
        self._versions: dict[str, list[EntryVersion]] = {}
        self._scripts: dict[str, list[ScriptVersion]] = {}
        self._assets: dict[str, Asset] = {}
        self._uploads: dict[str, Upload] = {}
        self._legacy_entries: list[Mapping[str, Any] | str] = []
        self._legacy_versions: list[Mapping[str, Any] | str] = []
        self._lock = threading.RLock()

    @classmethod
    def from_legacy(
        cls,
        *,
        entries: Iterable[Mapping[str, Any] | str] = (),
        versions: Iterable[Mapping[str, Any] | str] = (),
        scripts: Iterable[Mapping[str, Any] | str | ScriptVersion] = (),
        assets: Iterable[Mapping[str, Any] | str | Asset] = (),
    ) -> InMemoryKnowledgeStore:
        """Build an in-memory store from pre-T81 records (without ``kind``) and migrate them."""
        store = cls()
        with store._lock:
            store._legacy_entries.extend(entries)
            store._legacy_versions.extend(versions)
            store.migrate()
            for raw_script in scripts:
                s = (
                    raw_script
                    if isinstance(raw_script, ScriptVersion)
                    else ScriptVersion.from_json(raw_script)
                    if isinstance(raw_script, str)
                    else ScriptVersion.parse(dict(raw_script))
                )
                store._scripts.setdefault(s.entry_id, []).append(s)
            for raw_asset in assets:
                a = (
                    raw_asset
                    if isinstance(raw_asset, Asset)
                    else Asset.from_json(raw_asset)
                    if isinstance(raw_asset, str)
                    else Asset.parse(dict(raw_asset))
                )
                store._assets[a.id] = a
        return store

    def migrate(self) -> int:
        """Upgrade any pre-T81 entries and versions (without ``kind``) to ``kind="scenario"``."""
        with self._lock:
            migrated = 0
            while self._legacy_entries:
                raw = self._legacy_entries.pop(0)
                entry = Entry.from_json(raw) if isinstance(raw, str) else Entry.parse(dict(raw))
                self._entries[entry.id] = entry
                self._versions.setdefault(entry.id, [])
                self._scripts.setdefault(entry.id, [])
                migrated += 1
            while self._legacy_versions:
                raw_v = self._legacy_versions.pop(0)
                ver = (
                    EntryVersion.from_json(raw_v)
                    if isinstance(raw_v, str)
                    else EntryVersion.parse(dict(raw_v))
                )
                self._versions.setdefault(ver.entry_id, []).append(ver)
            for eid, items in self._versions.items():
                items.sort(key=lambda v: v.number)
                _ = eid
            for eid, stored in list(self._entries.items()):
                if not isinstance(stored, Entry):
                    parsed = (
                        Entry.from_json(stored)
                        if isinstance(stored, str)
                        else Entry.parse(dict(stored))
                    )
                    self._entries[eid] = parsed
                    migrated += 1
            for eid, vlist in list(self._versions.items()):
                new_list: list[EntryVersion] = []
                for item in vlist:
                    if isinstance(item, EntryVersion):
                        new_list.append(item)
                    else:
                        new_list.append(
                            EntryVersion.from_json(item)
                            if isinstance(item, str)
                            else EntryVersion.parse(dict(item))
                        )
                new_list.sort(key=lambda v: v.number)
                self._versions[eid] = new_list
            return migrated

    def publish(self, entry: Entry, version: EntryVersion, script: ScriptVersion | None) -> None:
        with self._lock:
            if entry.id in self._entries:
                raise ConflictError(
                    f"entry {entry.id} already exists",
                    code="entry_exists",
                    details={"entry_id": entry.id},
                )
            _check_version(entry, version, 0)
            if script is not None:
                _check_script(script, 0)
            self._entries[entry.id] = entry
            self._versions[entry.id] = [version]
            self._scripts[entry.id] = [script] if script is not None else []

    def create_draft(self, entry: Entry) -> None:
        with self._lock:
            if entry.id in self._entries:
                raise ConflictError(
                    f"entry {entry.id} already exists",
                    code="entry_exists",
                    details={"entry_id": entry.id},
                )
            _check_draft(entry)
            self._entries[entry.id] = entry
            self._versions[entry.id] = []
            self._scripts[entry.id] = []

    def delete_draft(self, entry_id: str, *, expected_revision: int) -> tuple[Asset, ...]:
        with self._lock:
            stored = self.get_entry(entry_id)
            _check_delete_draft(stored, expected_revision, len(self._versions.get(entry_id, ())))
            removed = tuple(
                sorted(
                    (a for a in self._assets.values() if a.entry_id == entry_id),
                    key=lambda a: (a.created_at, a.id),
                )
            )
            for asset in removed:
                self._assets.pop(asset.id, None)
            for uid in [u.id for u in self._uploads.values() if u.entry_id == entry_id]:
                self._uploads.pop(uid, None)
            self._scripts.pop(entry_id, None)
            self._versions.pop(entry_id, None)
            self._entries.pop(entry_id, None)
            return removed

    def get_entry(self, entry_id: str) -> Entry:
        with self._lock:
            try:
                return self._entries[entry_id]
            except KeyError:
                raise _entry_not_found() from None

    def update_entry(self, entry: Entry, *, expected_revision: int) -> None:
        with self._lock:
            _check_entry_update(self.get_entry(entry.id), entry, expected_revision)
            self._entries[entry.id] = entry

    def add_version(self, entry: Entry, version: EntryVersion, *, expected_revision: int) -> None:
        with self._lock:
            stored = self.get_entry(entry.id)
            _check_entry_update(stored, entry, expected_revision)
            _check_version(entry, version, len(self._versions[entry.id]))
            self._versions[entry.id].append(version)
            self._entries[entry.id] = entry

    def entries_for(self, tenant: str) -> tuple[Entry, ...]:
        with self._lock:
            found = [
                e
                for e in self._entries.values()
                if e.tenant == tenant or e.sharing.audience is EntryAudience.PLATFORM
            ]
        return tuple(sorted(found, key=lambda e: (e.created_at, e.id)))

    def version(self, entry_id: str, number: int) -> EntryVersion:
        with self._lock:
            for item in self._versions.get(entry_id, ()):
                if item.number == number:
                    return item
        raise _entry_not_found()

    def versions(self, entry_id: str) -> tuple[EntryVersion, ...]:
        with self._lock:
            return tuple(self._versions.get(entry_id, ()))

    def add_script(self, script: ScriptVersion) -> None:
        with self._lock:
            if script.entry_id not in self._entries:
                raise _entry_not_found()
            items = self._scripts[script.entry_id]
            _check_script(script, len(items))
            items.append(script)

    def scripts(self, entry_id: str) -> tuple[ScriptVersion, ...]:
        with self._lock:
            return tuple(self._scripts.get(entry_id, ()))

    def add_asset(self, asset: Asset) -> None:
        with self._lock:
            if asset.entry_id not in self._entries:
                raise _entry_not_found()
            if asset.id in self._assets:
                raise ConflictError(
                    "asset already exists", code="asset_exists", details={"asset_id": asset.id}
                )
            self._assets[asset.id] = asset

    def asset(self, entry_id: str, asset_id: str) -> Asset:
        with self._lock:
            found = self._assets.get(asset_id)
        if found is None or found.entry_id != entry_id:
            raise _asset_not_found()
        return found

    def assets(self, entry_id: str) -> tuple[Asset, ...]:
        with self._lock:
            found = [a for a in self._assets.values() if a.entry_id == entry_id]
        return tuple(sorted(found, key=lambda a: (a.created_at, a.id)))

    def delete_asset(self, asset_id: str) -> None:
        with self._lock:
            if self._assets.pop(asset_id, None) is None:
                raise _asset_not_found()

    def tenant_bytes(self, tenant: str) -> int:
        with self._lock:
            stored = sum(a.size for a in self._assets.values() if a.tenant == tenant)
            pending = sum(u.declared_size for u in self._uploads.values() if u.tenant == tenant)
        return stored + pending

    def digest_in_use(self, digest: str) -> bool:
        with self._lock:
            return any(a.digest == digest for a in self._assets.values())

    def add_upload(self, upload: Upload) -> None:
        with self._lock:
            if upload.id in self._uploads or upload.id in self._assets:
                raise ConflictError(
                    "upload already exists", code="upload_exists", details={"upload_id": upload.id}
                )
            self._uploads[upload.id] = upload

    def upload(self, upload_id: str) -> Upload:
        with self._lock:
            found = self._uploads.get(upload_id)
        if found is None:
            raise _asset_not_found()
        return found

    def uploads_for(self, tenant: str) -> tuple[Upload, ...]:
        with self._lock:
            found = [u for u in self._uploads.values() if u.tenant == tenant]
        return tuple(sorted(found, key=lambda u: (u.created_at, u.id)))

    def update_upload(self, upload: Upload, *, expected_received: int) -> None:
        with self._lock:
            stored = self.upload(upload.id)
            if stored.received != expected_received:
                raise EntryVersionConflictError(
                    "the upload is at a different offset",
                    code="upload_offset_conflict",
                    details={"received": stored.received},
                )
            self._uploads[upload.id] = upload

    def delete_upload(self, upload_id: str) -> None:
        with self._lock:
            if self._uploads.pop(upload_id, None) is None:
                raise _asset_not_found()


_BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS kc_entries (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'scenario',
    tenant TEXT NOT NULL,
    audience TEXT NOT NULL,
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS kc_entries_tenant ON kc_entries (tenant, created_at, id);
CREATE TABLE IF NOT EXISTS kc_versions (
    entry_id TEXT NOT NULL,
    number INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (entry_id, number)
);
CREATE TABLE IF NOT EXISTS kc_scripts (
    entry_id TEXT NOT NULL,
    number INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (entry_id, number)
);
CREATE TABLE IF NOT EXISTS kc_assets (
    id TEXT PRIMARY KEY,
    entry_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    digest TEXT NOT NULL,
    size INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    document TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS kc_assets_entry ON kc_assets (entry_id, created_at, id);
CREATE INDEX IF NOT EXISTS kc_assets_digest ON kc_assets (digest);
CREATE TABLE IF NOT EXISTS kc_uploads (
    id TEXT PRIMARY KEY,
    tenant TEXT NOT NULL,
    declared_size INTEGER NOT NULL,
    received INTEGER NOT NULL,
    document TEXT NOT NULL
);
"""


def _corrupt(kind: str, key: str, exc: Exception | None = None) -> InvariantViolationError:
    details: dict[str, Any] = {"record": kind, "key": key}
    if isinstance(exc, DomainValidationError):
        details["errors"] = exc.details.get("errors", [])
    return InvariantViolationError(
        f"stored {kind} {key} is corrupt or was tampered with",
        code="knowledge_record_corrupt",
        details=details,
    )


class SqliteKnowledgeStore:
    """Durable store on stdlib ``sqlite3``; safe to reopen and to share between threads."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.executescript(_BASE_SCHEMA)
            self.migrate()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ---------------------------------------------------------------- migration

    def migrate(self) -> int:
        """Upgrade pre-T81 ``kc_entries`` / ``kc_versions`` rows (without ``kind``) to
        ``kind="scenario"`` inside an atomic transaction."""
        with self._lock, self._tx():
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(kc_entries)").fetchall()}
            if "kind" not in cols:
                self._db.execute(
                    "ALTER TABLE kc_entries ADD COLUMN kind TEXT NOT NULL DEFAULT 'scenario'"
                )
            self._db.execute(
                "CREATE INDEX IF NOT EXISTS kc_entries_kind "
                "ON kc_entries (tenant, kind, created_at, id)"
            )
            migrated = 0
            rows = self._db.execute(
                "SELECT id, kind, tenant, audience, revision, document FROM kc_entries"
            ).fetchall()
            for entry_id, _row_kind, tenant, audience, revision, document in rows:
                try:
                    raw = load_json(document, max_bytes=DEFAULT_MAX_DOCUMENT_BYTES * 4)
                except DomainValidationError as exc:
                    raise _corrupt("entry", entry_id, exc) from exc
                if not isinstance(raw, Mapping):
                    raise _corrupt("entry", entry_id)
                if "kind" in raw:
                    continue
                sharing = raw.get("sharing")
                raw_audience = (
                    sharing.get("audience", "private") if isinstance(sharing, Mapping) else None
                )
                if (raw.get("id"), raw.get("tenant"), raw_audience, raw.get("revision", 1)) != (
                    entry_id,
                    tenant,
                    audience,
                    revision,
                ):
                    raise _corrupt("entry", entry_id)
                try:
                    entry = Entry.from_json(document)
                except DomainValidationError as exc:
                    raise _corrupt("entry", entry_id, exc) from exc
                self._db.execute(
                    "UPDATE kc_entries SET kind = ?, document = ? WHERE id = ?",
                    (entry.kind.value, entry.model_dump_json(), entry_id),
                )
                migrated += 1

            vrows = self._db.execute(
                "SELECT entry_id, number, document FROM kc_versions"
            ).fetchall()
            for entry_id, number, document in vrows:
                try:
                    raw_v = load_json(document, max_bytes=DEFAULT_MAX_DOCUMENT_BYTES * 4)
                except DomainValidationError as exc:
                    raise _corrupt("entry version", f"{entry_id}/{number}", exc) from exc
                if not isinstance(raw_v, Mapping):
                    raise _corrupt("entry version", f"{entry_id}/{number}")
                if "kind" in raw_v:
                    continue
                if (raw_v.get("entry_id"), raw_v.get("number")) != (entry_id, number):
                    raise _corrupt("entry version", f"{entry_id}/{number}")
                try:
                    version = EntryVersion.from_json(document)
                except DomainValidationError as exc:
                    raise _corrupt("entry version", f"{entry_id}/{number}", exc) from exc
                self._db.execute(
                    "UPDATE kc_versions SET document = ? WHERE entry_id = ? AND number = ?",
                    (version.model_dump_json(), entry_id, number),
                )
            return migrated

    # ------------------------------------------------------------------ helpers

    def _tx(self) -> _Tx:
        return _Tx(self._db)

    _ENTRY_COLUMNS = "id, kind, tenant, audience, revision, created_at, document"

    def _load_entry(self, row: tuple[Any, ...]) -> Entry:
        entry_id, kind, tenant, audience, revision, _created, document = row
        try:
            entry = Entry.from_json(document)
        except DomainValidationError as exc:
            raise _corrupt("entry", entry_id, exc) from exc
        if (
            entry.id,
            entry.kind.value,
            entry.tenant,
            entry.sharing.audience.value,
            entry.revision,
        ) != (entry_id, kind, tenant, audience, revision):
            raise _corrupt("entry", entry_id)
        return entry

    @staticmethod
    def _entry_row(entry: Entry) -> tuple[object, ...]:
        return (
            entry.kind.value,
            entry.tenant,
            entry.sharing.audience.value,
            entry.revision,
            entry.to_data()["created_at"],
            entry.model_dump_json(),
            entry.id,
        )

    def _load_version(self, row: tuple[Any, ...]) -> EntryVersion:
        entry_id, number, document = row
        try:
            version = EntryVersion.from_json(document)
        except DomainValidationError as exc:
            raise _corrupt("entry version", f"{entry_id}/{number}", exc) from exc
        if (version.entry_id, version.number) != (entry_id, number):
            raise _corrupt("entry version", f"{entry_id}/{number}")
        return version

    def _load_script(self, row: tuple[Any, ...]) -> ScriptVersion:
        entry_id, number, document = row
        try:
            script = ScriptVersion.from_json(document)
        except DomainValidationError as exc:
            raise _corrupt("script version", f"{entry_id}/{number}", exc) from exc
        if (script.entry_id, script.number) != (entry_id, number):
            raise _corrupt("script version", f"{entry_id}/{number}")
        return script

    def _load_asset(self, row: tuple[Any, ...]) -> Asset:
        asset_id, entry_id, tenant, digest, size, document = row
        try:
            asset = Asset.from_json(document)
        except DomainValidationError as exc:
            raise _corrupt("asset", asset_id, exc) from exc
        if (asset.id, asset.entry_id, asset.tenant, asset.digest, asset.size) != (
            asset_id,
            entry_id,
            tenant,
            digest,
            size,
        ):
            raise _corrupt("asset", asset_id)
        return asset

    def _load_upload(self, row: tuple[Any, ...]) -> Upload:
        upload_id, tenant, declared, received, document = row
        try:
            upload = Upload.from_json(document)
        except DomainValidationError as exc:
            raise _corrupt("upload", upload_id, exc) from exc
        if (upload.id, upload.tenant, upload.declared_size, upload.received) != (
            upload_id,
            tenant,
            declared,
            received,
        ):
            raise _corrupt("upload", upload_id)
        return upload

    def _entry_in(self, entry_id: str) -> Entry:
        row = self._db.execute(
            f"SELECT {self._ENTRY_COLUMNS} FROM kc_entries WHERE id = ?",
            (entry_id,),
        ).fetchone()
        if row is None:
            raise _entry_not_found()
        return self._load_entry(row)

    def _count(self, table: str, entry_id: str) -> int:
        row = self._db.execute(
            f"SELECT COUNT(*) FROM {table} WHERE entry_id = ?",
            (entry_id,),
        ).fetchone()
        return int(row[0])

    def _insert_version(self, version: EntryVersion) -> None:
        self._db.execute(
            "INSERT INTO kc_versions (entry_id, number, document) VALUES (?, ?, ?)",
            (version.entry_id, version.number, version.model_dump_json()),
        )

    def _insert_script(self, script: ScriptVersion) -> None:
        self._db.execute(
            "INSERT INTO kc_scripts (entry_id, number, document) VALUES (?, ?, ?)",
            (script.entry_id, script.number, script.model_dump_json()),
        )

    # ------------------------------------------------------------------ entries

    def publish(self, entry: Entry, version: EntryVersion, script: ScriptVersion | None) -> None:
        with self._lock, self._tx():
            if self._db.execute("SELECT 1 FROM kc_entries WHERE id = ?", (entry.id,)).fetchone():
                raise ConflictError(
                    f"entry {entry.id} already exists",
                    code="entry_exists",
                    details={"entry_id": entry.id},
                )
            _check_version(entry, version, 0)
            if script is not None:
                _check_script(script, 0)
            self._db.execute(
                "INSERT INTO kc_entries (kind, tenant, audience, revision, created_at, document, "
                "id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                self._entry_row(entry),
            )
            self._insert_version(version)
            if script is not None:
                self._insert_script(script)

    def create_draft(self, entry: Entry) -> None:
        with self._lock, self._tx():
            if self._db.execute("SELECT 1 FROM kc_entries WHERE id = ?", (entry.id,)).fetchone():
                raise ConflictError(
                    f"entry {entry.id} already exists",
                    code="entry_exists",
                    details={"entry_id": entry.id},
                )
            _check_draft(entry)
            self._db.execute(
                "INSERT INTO kc_entries (kind, tenant, audience, revision, created_at, document, "
                "id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                self._entry_row(entry),
            )

    def delete_draft(self, entry_id: str, *, expected_revision: int) -> tuple[Asset, ...]:
        with self._lock, self._tx():
            stored = self._entry_in(entry_id)
            _check_delete_draft(stored, expected_revision, self._count("kc_versions", entry_id))
            asset_rows = self._db.execute(
                f"SELECT {self._ASSET_COLUMNS} FROM kc_assets WHERE entry_id = ? "
                "ORDER BY created_at, id",
                (entry_id,),
            ).fetchall()
            removed = tuple(self._load_asset(r) for r in asset_rows)
            upload_rows = self._db.execute(
                "SELECT id, tenant, declared_size, received, document FROM kc_uploads "
                "WHERE tenant = ?",
                (stored.tenant,),
            ).fetchall()
            for row in upload_rows:
                up = self._load_upload(row)
                if up.entry_id == entry_id:
                    self._db.execute("DELETE FROM kc_uploads WHERE id = ?", (up.id,))
            self._db.execute("DELETE FROM kc_assets WHERE entry_id = ?", (entry_id,))
            self._db.execute("DELETE FROM kc_scripts WHERE entry_id = ?", (entry_id,))
            self._db.execute("DELETE FROM kc_versions WHERE entry_id = ?", (entry_id,))
            self._db.execute("DELETE FROM kc_entries WHERE id = ?", (entry_id,))
            return removed

    def get_entry(self, entry_id: str) -> Entry:
        with self._lock:
            return self._entry_in(entry_id)

    def _replace_entry(self, entry: Entry, expected: int) -> None:
        stored = self._entry_in(entry.id)
        _check_entry_update(stored, entry, expected)
        self._db.execute(
            "UPDATE kc_entries SET kind = ?, tenant = ?, audience = ?, revision = ?, "
            "created_at = ?, document = ? WHERE id = ?",
            self._entry_row(entry),
        )

    def update_entry(self, entry: Entry, *, expected_revision: int) -> None:
        with self._lock, self._tx():
            self._replace_entry(entry, expected_revision)

    def add_version(self, entry: Entry, version: EntryVersion, *, expected_revision: int) -> None:
        with self._lock, self._tx():
            self._replace_entry(entry, expected_revision)
            _check_version(entry, version, self._count("kc_versions", entry.id))
            self._insert_version(version)

    def entries_for(self, tenant: str) -> tuple[Entry, ...]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._ENTRY_COLUMNS} FROM kc_entries WHERE tenant = ? OR audience = ?",
                (tenant, EntryAudience.PLATFORM.value),
            ).fetchall()
            found = [self._load_entry(r) for r in rows]
        return tuple(sorted(found, key=lambda e: (e.created_at, e.id)))

    # ----------------------------------------------------------------- versions

    def version(self, entry_id: str, number: int) -> EntryVersion:
        with self._lock:
            row = self._db.execute(
                "SELECT entry_id, number, document FROM kc_versions "
                "WHERE entry_id = ? AND number = ?",
                (entry_id, number),
            ).fetchone()
        if row is None:
            raise _entry_not_found()
        return self._load_version(row)

    def versions(self, entry_id: str) -> tuple[EntryVersion, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT entry_id, number, document FROM kc_versions WHERE entry_id = ? "
                "ORDER BY number",
                (entry_id,),
            ).fetchall()
        return tuple(self._load_version(r) for r in rows)

    def add_script(self, script: ScriptVersion) -> None:
        with self._lock, self._tx():
            self._entry_in(script.entry_id)
            _check_script(script, self._count("kc_scripts", script.entry_id))
            self._insert_script(script)

    def scripts(self, entry_id: str) -> tuple[ScriptVersion, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT entry_id, number, document FROM kc_scripts WHERE entry_id = ? "
                "ORDER BY number",
                (entry_id,),
            ).fetchall()
        return tuple(self._load_script(r) for r in rows)

    # ------------------------------------------------------------------- assets

    def add_asset(self, asset: Asset) -> None:
        with self._lock, self._tx():
            self._entry_in(asset.entry_id)
            if self._db.execute("SELECT 1 FROM kc_assets WHERE id = ?", (asset.id,)).fetchone():
                raise ConflictError(
                    "asset already exists", code="asset_exists", details={"asset_id": asset.id}
                )
            self._db.execute(
                "INSERT INTO kc_assets (id, entry_id, tenant, digest, size, created_at, document) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    asset.id,
                    asset.entry_id,
                    asset.tenant,
                    asset.digest,
                    asset.size,
                    asset.to_data()["created_at"],
                    asset.model_dump_json(),
                ),
            )

    _ASSET_COLUMNS = "id, entry_id, tenant, digest, size, document"

    def asset(self, entry_id: str, asset_id: str) -> Asset:
        with self._lock:
            row = self._db.execute(
                f"SELECT {self._ASSET_COLUMNS} FROM kc_assets WHERE id = ? AND entry_id = ?",
                (asset_id, entry_id),
            ).fetchone()
        if row is None:
            raise _asset_not_found()
        return self._load_asset(row)

    def assets(self, entry_id: str) -> tuple[Asset, ...]:
        with self._lock:
            rows = self._db.execute(
                f"SELECT {self._ASSET_COLUMNS} FROM kc_assets WHERE entry_id = ? "
                "ORDER BY created_at, id",
                (entry_id,),
            ).fetchall()
        return tuple(self._load_asset(r) for r in rows)

    def delete_asset(self, asset_id: str) -> None:
        with self._lock, self._tx():
            cursor = self._db.execute("DELETE FROM kc_assets WHERE id = ?", (asset_id,))
            if cursor.rowcount == 0:
                raise _asset_not_found()

    def tenant_bytes(self, tenant: str) -> int:
        with self._lock:
            stored = self._db.execute(
                "SELECT COALESCE(SUM(size), 0) FROM kc_assets WHERE tenant = ?", (tenant,)
            ).fetchone()[0]
            pending = self._db.execute(
                "SELECT COALESCE(SUM(declared_size), 0) FROM kc_uploads WHERE tenant = ?",
                (tenant,),
            ).fetchone()[0]
        return int(stored) + int(pending)

    def digest_in_use(self, digest: str) -> bool:
        with self._lock:
            return (
                self._db.execute(
                    "SELECT 1 FROM kc_assets WHERE digest = ? LIMIT 1", (digest,)
                ).fetchone()
                is not None
            )

    # ------------------------------------------------------------------ uploads

    def add_upload(self, upload: Upload) -> None:
        with self._lock, self._tx():
            if self._db.execute(
                "SELECT 1 FROM kc_uploads WHERE id = ? UNION SELECT 1 FROM kc_assets WHERE id = ?",
                (upload.id, upload.id),
            ).fetchone():
                raise ConflictError(
                    "upload already exists", code="upload_exists", details={"upload_id": upload.id}
                )
            self._db.execute(
                "INSERT INTO kc_uploads (id, tenant, declared_size, received, document) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    upload.id,
                    upload.tenant,
                    upload.declared_size,
                    upload.received,
                    upload.model_dump_json(),
                ),
            )

    def upload(self, upload_id: str) -> Upload:
        with self._lock:
            row = self._db.execute(
                "SELECT id, tenant, declared_size, received, document FROM kc_uploads WHERE id = ?",
                (upload_id,),
            ).fetchone()
        if row is None:
            raise _asset_not_found()
        return self._load_upload(row)

    def uploads_for(self, tenant: str) -> tuple[Upload, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, tenant, declared_size, received, document FROM kc_uploads "
                "WHERE tenant = ?",
                (tenant,),
            ).fetchall()
        found = [self._load_upload(row) for row in rows]
        return tuple(sorted(found, key=lambda u: (u.created_at, u.id)))

    def update_upload(self, upload: Upload, *, expected_received: int) -> None:
        with self._lock, self._tx():
            stored = self.upload(upload.id)
            if stored.received != expected_received:
                raise EntryVersionConflictError(
                    "the upload is at a different offset",
                    code="upload_offset_conflict",
                    details={"received": stored.received},
                )
            self._db.execute(
                "UPDATE kc_uploads SET received = ?, document = ? WHERE id = ?",
                (upload.received, upload.model_dump_json(), upload.id),
            )

    def delete_upload(self, upload_id: str) -> None:
        with self._lock, self._tx():
            cursor = self._db.execute("DELETE FROM kc_uploads WHERE id = ?", (upload_id,))
            if cursor.rowcount == 0:
                raise _asset_not_found()


class _Tx:
    """``BEGIN IMMEDIATE`` ... ``COMMIT`` (``ROLLBACK`` on any exception)."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def __enter__(self) -> None:
        self._db.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._db.execute("ROLLBACK" if exc_type is not None else "COMMIT")
