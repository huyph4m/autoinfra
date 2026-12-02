"""Recovery of artifacts the evidence store refused during a run (T35; plan §8, invariant 5).

When the artifact store fails mid-run the controller keeps the refused bytes in the exported
package and lists their names in the manifest (``refused_by_store``). Once the store is
healthy again, :func:`recover_refused_artifacts` re-ingests exactly those artifacts from the
*verified* package into the store.

Recovery restores **storage**, never **validity**: it does not touch the package, its digest,
the run record, the scorecard or the qualification. The run stays ``INVALID``. It fails
closed: a package that does not verify, a refused entry whose bytes do not hash to the
manifest, a store that already holds different bytes under the same name for the run, a
package for another tenant, or one with no reservation to bind to, all raise before anything
is written (or, for a store that fails part-way, stop at that point). Every attempt, success or
refusal, is audited.
"""

from __future__ import annotations

from pathlib import Path

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainModel,
    DomainValidationError,
    IdFactory,
    NotFoundError,
)
from cyberrange.evidence.artifacts import NewArtifact, RetentionClass
from cyberrange.evidence.errors import EvidenceIntegrityError, PackageVerificationError
from cyberrange.evidence.package import (
    ARTIFACT_DIR,
    PACKAGE_JSON,
    EvidencePackage,
    verify_package_dir,
)
from cyberrange.evidence.store import ArtifactStore

RECOVER_ACTION = "evidence.package.recover"


class RecoveryResult(DomainModel):
    """What one recovery pass did."""

    package_id: str
    run_id: str
    recovered: tuple[str, ...] = ()
    """Names re-ingested by this pass."""
    already_present: tuple[str, ...] = ()
    """Refused names the store already held with identical bytes (a repeat is a no-op)."""
    artifact_ids: tuple[str, ...] = ()
    """Store IDs of every refused artifact now held, recovered or already present."""


def recover_refused_artifacts(
    package_dir: str | Path,
    *,
    store: ArtifactStore,
    audit: AuditSink,
    clock: Clock,
    ids: IdFactory,
    tenant: str,
    run_id: str,
    correlation_id: str,
    expected_package_id: str,
    expected_digest: str,
    actor: str,
) -> RecoveryResult:
    """Re-ingest the refused artifacts of the verified package at ``package_dir``.

    ``tenant``, ``run_id`` and ``correlation_id`` are the run's own (from its record): a
    package that is not that run's, or is another tenant's, is "not found". ``expected_package_id``
    and ``expected_digest`` are what the run recorded when it exported the package: a package
    that is merely self-consistent (for example forged and re-hashed) is refused with
    ``recovery_package_mismatch`` before anything is read or written. Idempotent:
    running it again after a full recovery changes nothing."""
    root = Path(package_dir)
    verification = verify_package_dir(root)  # package_not_found is raised, not swallowed
    package: EvidencePackage | None = None
    if verification.ok:
        package = EvidencePackage.from_json((root / PACKAGE_JSON).read_text("utf-8"))
    if package is None:
        _emit_unverified(audit, clock, ids, actor, tenant, run_id, correlation_id)
        raise PackageVerificationError(verification.problems)
    if (
        package.tenant != tenant
        or package.run_id != run_id
        or package.manifest.correlation_id != correlation_id
    ):
        _emit_unverified(audit, clock, ids, actor, tenant, run_id, correlation_id, "wrong_package")
        raise NotFoundError("evidence package not found", code="package_not_found")

    if package.package_id != expected_package_id or package.digest != expected_digest:
        _emit(audit, clock, ids, actor, package, tenant, AuditOutcome.FAILURE, "package_mismatch")
        raise ConflictError(
            "the package is not the one the run recorded",
            code="recovery_package_mismatch",
            details={"run_id": run_id},
        )

    manifest = package.manifest
    if manifest.reservation_id is None:
        _emit(audit, clock, ids, actor, package, tenant, AuditOutcome.FAILURE, "unbound")
        raise DomainValidationError(
            "the package names no reservation to bind recovered artifacts to",
            code="recovery_unbound",
        )

    # Read and re-check every refused entry, and look for conflicts, before writing anything.
    held = {a.name: a for a in store.list(tenant, run_id=manifest.run_id)}
    plan: list[tuple[str, bytes]] = []
    already: list[str] = []
    ids_held: list[str] = []
    for name in manifest.refused_by_store:
        entry = manifest.entry(name)
        assert entry is not None  # guaranteed by the manifest validator
        content = (root / ARTIFACT_DIR / name).read_bytes()
        if not entry.matches(content):
            _emit(audit, clock, ids, actor, package, tenant, AuditOutcome.FAILURE, "hash_mismatch")
            raise PackageVerificationError((f"altered:{name}",))
        existing = held.get(name)
        if existing is None:
            plan.append((name, content))
        elif existing.content_hash == entry.content_hash:
            already.append(name)
            ids_held.append(existing.id)
        else:
            _emit(audit, clock, ids, actor, package, tenant, AuditOutcome.FAILURE, "conflict")
            raise ConflictError(
                "the store already holds different content under this name for the run",
                code="recovery_conflict",
                details={"name": name, "run_id": manifest.run_id},
            )

    recovered: list[str] = []
    try:
        for name, content in plan:
            entry = manifest.entry(name)
            assert entry is not None
            stored = store.put(
                NewArtifact(
                    tenant=tenant,
                    reservation_id=manifest.reservation_id,
                    correlation_id=manifest.correlation_id,
                    run_id=manifest.run_id,
                    name=name,
                    kind=entry.kind,
                    source=entry.source,
                    # Refusals only happen to runs that end INVALID: keep the same hold the
                    # controller gives an exceptional run's evidence.
                    retention_class=RetentionClass.EXTENDED,
                    retention_hold=True,
                    restricted=entry.restricted,
                    media_type="application/json",
                ),
                content,
            )
            if stored.content_hash != entry.content_hash or stored.size_bytes != entry.size_bytes:
                raise EvidenceIntegrityError(stored.id, tenant=tenant)
            store.verify(tenant, stored.id)
            recovered.append(name)
            ids_held.append(stored.id)
    except Exception:
        _emit(
            audit,
            clock,
            ids,
            actor,
            package,
            tenant,
            AuditOutcome.FAILURE,
            "store_failed",
            recovered=recovered,
        )
        raise
    _emit(
        audit,
        clock,
        ids,
        actor,
        package,
        tenant,
        AuditOutcome.SUCCESS,
        "recovered",
        recovered=recovered,
        already_present=already,
    )
    return RecoveryResult(
        package_id=package.package_id,
        run_id=manifest.run_id,
        recovered=tuple(recovered),
        already_present=tuple(already),
        artifact_ids=tuple(sorted(ids_held)),
    )


def _emit(
    audit: AuditSink,
    clock: Clock,
    ids: IdFactory,
    actor: str,
    package: EvidencePackage,
    tenant: str,
    outcome: AuditOutcome,
    result: str,
    *,
    recovered: list[str] | None = None,
    already_present: list[str] | None = None,
) -> None:
    audit.emit(
        AuditEvent.new(
            clock=clock,
            ids=ids,
            actor=actor,
            action=RECOVER_ACTION,
            subject_type="run",
            subject_id=package.run_id,
            tenant=tenant,
            correlation_id=package.manifest.correlation_id,
            outcome=outcome,
            details={
                "result": result,
                "package_id": package.package_id,
                "package_digest": package.digest,
                "refused": list(package.manifest.refused_by_store),
                "recovered": list(recovered or ()),
                "already_present": list(already_present or ()),
            },
        )
    )


def _emit_unverified(
    audit: AuditSink,
    clock: Clock,
    ids: IdFactory,
    actor: str,
    tenant: str,
    run_id: str,
    correlation_id: str,
    result: str = "package_unverified",
) -> None:
    # The package could not be trusted, so nothing in it is used: only the run's own IDs.
    audit.emit(
        AuditEvent.new(
            clock=clock,
            ids=ids,
            actor=actor,
            action=RECOVER_ACTION,
            subject_type="run",
            subject_id=run_id,
            tenant=tenant,
            correlation_id=correlation_id,
            outcome=AuditOutcome.FAILURE,
            details={"result": result},
        )
    )
