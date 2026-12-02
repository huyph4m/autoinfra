"""Content-addressed, tenant-segregated artifact store (plan §9, §11 evidence and data).

Two backends behind one :class:`ArtifactStore` protocol:

* :class:`InMemoryArtifactStore` - for tests and the default in-memory wiring.
* :class:`FilesystemArtifactStore` - a directory backend; content under
  ``<root>/<tenant>/blobs/<hash>.bin``, metadata under ``<root>/<tenant>/meta/<id>.json``.

Guarantees shared by both:

* **Content addressing.** Content is keyed by its ``sha256`` hash; identical bytes are
  stored once. The hash recorded on write is recomputed on every read, so a byte changed on
  disk is *detected* (:class:`EvidenceIntegrityError`), never trusted.
* **Tenant segregation.** Every read, list and dispose is scoped to one tenant; another
  tenant's artifact is simply not found (invariant 2, fail closed).
* **No overwrite, no delete.** ``put`` is idempotent on identical
  ``(reservation, name, content)`` and never replaces differing content. The only removal is
  policy-driven :meth:`ArtifactStore.dispose`, which refuses a retention hold and always
  leaves a :class:`Tombstone`.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    NullAuditSink,
    hash_bytes,
)
from cyberrange.evidence.artifacts import (
    ArtifactKind,
    NewArtifact,
    StoredArtifact,
    Tombstone,
)
from cyberrange.evidence.errors import (
    ArtifactDisposedError,
    ArtifactNotFoundError,
    EvidenceIntegrityError,
    EvidenceStoreUnavailableError,
    RetentionHoldError,
)

PROBE_TENANT = "_ping"
"""Reserved storage namespace for :meth:`ArtifactStore.ping`; never a valid tenant name."""


@runtime_checkable
class ArtifactStore(Protocol):
    """Where evidence artifacts live. Every operation is tenant-scoped."""

    def put(self, spec: NewArtifact, content: bytes) -> StoredArtifact:
        """Store ``content`` and return its metadata. Idempotent on identical content."""
        ...

    def get(self, tenant: str, artifact_id: str) -> StoredArtifact:
        """Metadata for one artifact, or :class:`ArtifactNotFoundError` (tenant-scoped)."""
        ...

    def read(self, tenant: str, artifact_id: str) -> bytes:
        """Content bytes, verified against the recorded hash on the way out."""
        ...

    def verify(self, tenant: str, artifact_id: str) -> None:
        """Raise :class:`EvidenceIntegrityError` if stored content no longer hashes true."""
        ...

    def list(
        self,
        tenant: str,
        *,
        reservation_id: str | None = None,
        correlation_id: str | None = None,
        run_id: str | None = None,
        kind: ArtifactKind | None = None,
        include_disposed: bool = False,
    ) -> tuple[StoredArtifact, ...]:
        """Matching artifacts for ``tenant``, ordered by id."""
        ...

    def dispose(self, tenant: str, artifact_id: str, *, reason: str, actor: str) -> Tombstone:
        """Policy-driven disposal; refuses a retention hold, always leaves a tombstone."""
        ...

    def tombstone(self, tenant: str, artifact_id: str) -> Tombstone | None:
        """The tombstone for a disposed artifact, if any."""
        ...

    def ping(self) -> None:
        """Prove the store can currently write *and* read back, or raise.

        Writes a throwaway probe object outside every tenant, reads it back, compares it and
        removes it. It never creates an artifact, never touches a package or run evidence, and
        emits no audit event. A store that accepts writes without keeping them (or that no
        longer reads them back) raises, so a run can notice before the next real write."""
        ...


def _audit(
    sink: AuditSink,
    *,
    clock: Clock,
    ids: IdFactory,
    action: str,
    artifact: StoredArtifact | Tombstone,
    tenant: str,
    correlation_id: str,
    outcome: AuditOutcome = AuditOutcome.SUCCESS,
) -> None:
    subject_id = artifact.id if isinstance(artifact, StoredArtifact) else artifact.artifact_id
    sink.emit(
        AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="evidence-store",
            action=action,
            subject_type="artifact",
            subject_id=subject_id,
            tenant=tenant,
            correlation_id=correlation_id,
            outcome=outcome,
            details={"content_hash": artifact.content_hash, "kind": artifact.kind.value},
        )
    )


class _BaseArtifactStore:
    """Shared, backend-independent policy (idempotency, verification, disposal rules)."""

    def __init__(self, *, clock: Clock, ids: IdFactory, audit: AuditSink | None = None) -> None:
        self._clock = clock
        self._ids = ids
        self._audit = audit if audit is not None else NullAuditSink()
        self._lock = threading.RLock()
        self._pings = 0

    # --- backend hooks ----------------------------------------------------

    def _load_meta(self, tenant: str, artifact_id: str) -> StoredArtifact | None:
        raise NotImplementedError

    def _save_meta(self, record: StoredArtifact) -> None:
        raise NotImplementedError

    def _all_meta(self, tenant: str) -> list[StoredArtifact]:
        raise NotImplementedError

    def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
        raise NotImplementedError

    def _read_blob(self, tenant: str, content_hash: str) -> bytes | None:
        raise NotImplementedError

    def _delete_blob(self, tenant: str, content_hash: str) -> None:
        raise NotImplementedError

    def _load_tombstone(self, tenant: str, artifact_id: str) -> Tombstone | None:
        raise NotImplementedError

    def _save_tombstone(self, record: Tombstone) -> None:
        raise NotImplementedError

    # --- public API -------------------------------------------------------

    def put(self, spec: NewArtifact, content: bytes) -> StoredArtifact:
        if not isinstance(spec, NewArtifact):
            raise DomainValidationError(
                "put expects a NewArtifact spec", code="invalid_artifact_spec"
            )
        content_hash = hash_bytes(content)
        with self._lock:
            for existing in self._all_meta(spec.tenant):
                if (
                    not existing.disposed
                    and existing.reservation_id == spec.reservation_id
                    and existing.name == spec.name
                    and existing.content_hash == content_hash
                ):
                    return existing  # idempotent: identical artifact already stored
            record = StoredArtifact.parse(
                {
                    "id": self._ids.new_id(IdPrefix.ARTIFACT),
                    "tenant": spec.tenant,
                    "reservation_id": spec.reservation_id,
                    "correlation_id": spec.correlation_id,
                    "run_id": spec.run_id,
                    "name": spec.name,
                    "kind": spec.kind,
                    "source": spec.source,
                    "content_hash": content_hash,
                    "size_bytes": len(content),
                    "retention_class": spec.retention_class,
                    "restricted": spec.restricted,
                    "retention_hold": spec.retention_hold,
                    "media_type": spec.media_type,
                    "locator": spec.locator,
                    "labels": dict(spec.labels),
                    "created_at": self._clock.now(),
                    "disposed": False,
                }
            )
            self._write_blob(spec.tenant, content_hash, content)
            self._save_meta(record)
        _audit(
            self._audit,
            clock=self._clock,
            ids=self._ids,
            action="evidence.artifact.store",
            artifact=record,
            tenant=record.tenant,
            correlation_id=record.correlation_id,
        )
        return record

    def get(self, tenant: str, artifact_id: str) -> StoredArtifact:
        with self._lock:
            record = self._load_meta(tenant, artifact_id)
        if record is None:
            raise ArtifactNotFoundError(artifact_id, tenant=tenant)
        return record

    def read(self, tenant: str, artifact_id: str) -> bytes:
        record = self.get(tenant, artifact_id)
        if record.disposed:
            raise ArtifactDisposedError(artifact_id, tenant=tenant)
        with self._lock:
            content = self._read_blob(tenant, record.content_hash)
        if content is None:
            raise EvidenceIntegrityError(artifact_id, tenant=tenant)
        if hash_bytes(content) != record.content_hash or len(content) != record.size_bytes:
            raise EvidenceIntegrityError(artifact_id, tenant=tenant)
        return content

    def verify(self, tenant: str, artifact_id: str) -> None:
        self.read(tenant, artifact_id)

    def list(
        self,
        tenant: str,
        *,
        reservation_id: str | None = None,
        correlation_id: str | None = None,
        run_id: str | None = None,
        kind: ArtifactKind | None = None,
        include_disposed: bool = False,
    ) -> tuple[StoredArtifact, ...]:
        with self._lock:
            records = self._all_meta(tenant)
        found = [
            r
            for r in records
            if (include_disposed or not r.disposed)
            and (reservation_id is None or r.reservation_id == reservation_id)
            and (correlation_id is None or r.correlation_id == correlation_id)
            and (run_id is None or r.run_id == run_id)
            and (kind is None or r.kind is kind)
        ]
        return tuple(sorted(found, key=lambda r: r.id))

    def dispose(self, tenant: str, artifact_id: str, *, reason: str, actor: str) -> Tombstone:
        with self._lock:
            record = self._load_meta(tenant, artifact_id)
            if record is None:
                raise ArtifactNotFoundError(artifact_id, tenant=tenant)
            if record.retention_hold:
                raise RetentionHoldError(artifact_id, tenant=tenant)
            if record.disposed:
                existing = self._load_tombstone(tenant, artifact_id)
                if existing is not None:
                    return existing  # idempotent re-dispose
            tombstone = Tombstone.parse(
                {
                    "artifact_id": record.id,
                    "tenant": record.tenant,
                    "name": record.name,
                    "kind": record.kind,
                    "content_hash": record.content_hash,
                    "size_bytes": record.size_bytes,
                    "reservation_id": record.reservation_id,
                    "retention_class": record.retention_class,
                    "disposed_at": self._clock.now(),
                    "disposed_by": actor,
                    "reason": reason,
                }
            )
            self._save_tombstone(tombstone)
            self._save_meta(record.evolve(disposed=True))
            # Only drop the blob when no other live artifact of this tenant references it.
            still_referenced = any(
                r.content_hash == record.content_hash and not r.disposed and r.id != record.id
                for r in self._all_meta(tenant)
            )
            if not still_referenced:
                self._delete_blob(tenant, record.content_hash)
        _audit(
            self._audit,
            clock=self._clock,
            ids=self._ids,
            action="evidence.artifact.dispose",
            artifact=tombstone,
            tenant=tombstone.tenant,
            correlation_id=record.correlation_id,
        )
        return tombstone

    def tombstone(self, tenant: str, artifact_id: str) -> Tombstone | None:
        with self._lock:
            return self._load_tombstone(tenant, artifact_id)

    def ping(self) -> None:
        """Write a probe blob under the reserved :data:`PROBE_TENANT`, read it back, remove it.

        The probe tenant is not a valid :class:`~cyberrange.domain.Name` (it starts with an
        underscore), so it can never collide with real evidence, and no metadata is written,
        so the probe is never an artifact. The payload is unique per ping (a counter), so a
        store that kept an earlier probe cannot pass a later one."""
        with self._lock:
            self._pings += 1
            payload = f"cyberrange-store-ping:{self._pings}".encode()
            probe_hash = hash_bytes(payload)
            self._write_blob(PROBE_TENANT, probe_hash, payload)
            try:
                back = self._read_blob(PROBE_TENANT, probe_hash)
            except BaseException as exc:
                try:
                    self._delete_blob(PROBE_TENANT, probe_hash)
                except Exception as cleanup:  # the read error is the one that propagates
                    exc.add_note(f"probe cleanup failed: {type(cleanup).__name__}")
                raise
            self._delete_blob(PROBE_TENANT, probe_hash)
        if back != payload:
            raise EvidenceStoreUnavailableError("the store did not read back a probe it wrote")


class InMemoryArtifactStore(_BaseArtifactStore):
    """Thread-safe in-memory artifact store."""

    def __init__(self, *, clock: Clock, ids: IdFactory, audit: AuditSink | None = None) -> None:
        super().__init__(clock=clock, ids=ids, audit=audit)
        # tenant -> id -> record ; tenant -> hash -> bytes ; tenant -> id -> tombstone
        self._meta: dict[str, dict[str, StoredArtifact]] = {}
        self._blobs: dict[str, dict[str, bytes]] = {}
        self._tombstones: dict[str, dict[str, Tombstone]] = {}

    def _load_meta(self, tenant: str, artifact_id: str) -> StoredArtifact | None:
        return self._meta.get(tenant, {}).get(artifact_id)

    def _save_meta(self, record: StoredArtifact) -> None:
        self._meta.setdefault(record.tenant, {})[record.id] = record

    def _all_meta(self, tenant: str) -> list[StoredArtifact]:
        return list(self._meta.get(tenant, {}).values())

    def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
        self._blobs.setdefault(tenant, {})[content_hash] = bytes(content)

    def _read_blob(self, tenant: str, content_hash: str) -> bytes | None:
        return self._blobs.get(tenant, {}).get(content_hash)

    def _delete_blob(self, tenant: str, content_hash: str) -> None:
        self._blobs.get(tenant, {}).pop(content_hash, None)

    def _load_tombstone(self, tenant: str, artifact_id: str) -> Tombstone | None:
        return self._tombstones.get(tenant, {}).get(artifact_id)

    def _save_tombstone(self, record: Tombstone) -> None:
        self._tombstones.setdefault(record.tenant, {})[record.artifact_id] = record


def _safe_tenant_dir(root: Path, tenant: str) -> Path:
    # tenant is a validated Name (no slashes or dots that could traverse), but be explicit.
    if "/" in tenant or "\\" in tenant or tenant in ("", ".", ".."):
        raise DomainValidationError("invalid tenant for storage path", code="invalid_tenant")
    return root / tenant


class FilesystemArtifactStore(_BaseArtifactStore):
    """Directory-backed artifact store. Metadata and content live in per-tenant subtrees."""

    def __init__(
        self,
        root: str | Path,
        *,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink | None = None,
    ) -> None:
        super().__init__(clock=clock, ids=ids, audit=audit)
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _meta_dir(self, tenant: str) -> Path:
        return _safe_tenant_dir(self._root, tenant) / "meta"

    def _blob_dir(self, tenant: str) -> Path:
        return _safe_tenant_dir(self._root, tenant) / "blobs"

    def _tombstone_dir(self, tenant: str) -> Path:
        return _safe_tenant_dir(self._root, tenant) / "tombstones"

    def _load_meta(self, tenant: str, artifact_id: str) -> StoredArtifact | None:
        path = self._meta_dir(tenant) / f"{artifact_id}.json"
        if not path.is_file():
            return None
        record = StoredArtifact.from_json(path.read_text("utf-8"))
        if record.tenant != tenant or record.id != artifact_id:
            raise EvidenceIntegrityError(artifact_id, tenant=tenant)
        return record

    def _save_meta(self, record: StoredArtifact) -> None:
        meta_dir = self._meta_dir(record.tenant)
        meta_dir.mkdir(parents=True, exist_ok=True)
        (meta_dir / f"{record.id}.json").write_text(record.to_json(), "utf-8")

    def _all_meta(self, tenant: str) -> list[StoredArtifact]:
        meta_dir = self._meta_dir(tenant)
        if not meta_dir.is_dir():
            return []
        out: list[StoredArtifact] = []
        for path in sorted(meta_dir.glob("*.json")):
            record = StoredArtifact.from_json(path.read_text("utf-8"))
            if record.tenant != tenant:
                raise EvidenceIntegrityError(record.id, tenant=tenant)
            out.append(record)
        return out

    def _blob_path(self, tenant: str, content_hash: str) -> Path:
        # "sha256:abcd..." -> "sha256_abcd....bin"; keeps the algorithm explicit on disk.
        return self._blob_dir(tenant) / f"{content_hash.replace(':', '_')}.bin"

    def _write_blob(self, tenant: str, content_hash: str, content: bytes) -> None:
        blob_dir = self._blob_dir(tenant)
        blob_dir.mkdir(parents=True, exist_ok=True)
        self._blob_path(tenant, content_hash).write_bytes(content)

    def _read_blob(self, tenant: str, content_hash: str) -> bytes | None:
        path = self._blob_path(tenant, content_hash)
        return path.read_bytes() if path.is_file() else None

    def _delete_blob(self, tenant: str, content_hash: str) -> None:
        path = self._blob_path(tenant, content_hash)
        if path.is_file():
            path.unlink()

    def _load_tombstone(self, tenant: str, artifact_id: str) -> Tombstone | None:
        path = self._tombstone_dir(tenant) / f"{artifact_id}.json"
        if not path.is_file():
            return None
        return Tombstone.from_json(path.read_text("utf-8"))

    def _save_tombstone(self, record: Tombstone) -> None:
        tombstone_dir = self._tombstone_dir(record.tenant)
        tombstone_dir.mkdir(parents=True, exist_ok=True)
        (tombstone_dir / f"{record.artifact_id}.json").write_text(
            json.dumps(record.to_data(), indent=2), "utf-8"
        )
