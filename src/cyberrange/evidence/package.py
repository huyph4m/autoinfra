"""Evidence package: builder, export to directory/zip, and verification (plan §9, §11).

An evidence package gathers everything that makes a run defensible - the run manifest, the
lifecycle-audit extract, traffic/endpoint ground truth, DUT/target evidence, and the
scorecard - as a set of named content blobs, plus a **package manifest** listing every
blob's ``sha256`` hash. The package **digest** is the canonical hash of that manifest, so it
transitively commits to every artifact.

Verification re-reads the exported package and recomputes every hash: a removed or altered
artifact fails against its manifest entry, and an altered manifest fails the digest check.
(As with the audit export, a wholesale re-forge of files + entries + digest together cannot
be witnessed from inside the package alone; consumers anchor the digest out of band.)

Invariant 5: a package is produced even when a run failed or was stopped - the scorecard is
optional and carries its own validity - so evidence is never erased and an incomplete chain
stays ``invalid`` / ``partial``, never a pass or a fail.
"""

from __future__ import annotations

import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, SerializerFunctionWrapHandler, model_serializer, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    AuditEvent,
    Clock,
    ContentHash,
    DomainModel,
    DomainValidationError,
    EvidenceValidity,
    IdFactory,
    IdPrefix,
    Name,
    ReservationId,
    RunManifest,
    UtcDatetime,
    canonical_hash,
    hash_bytes,
)
from cyberrange.evidence.artifacts import ArtifactKind, ArtifactName, PackageEntry
from cyberrange.evidence.errors import PackageVerificationError
from cyberrange.evidence.qualification import QualificationResult
from cyberrange.evidence.scorecard import Scorecard

PACKAGE_JSON = "package.json"
ARTIFACT_DIR = "artifacts"

RUN_MANIFEST_NAME = "run_manifest.json"
SCORECARD_NAME = "scorecard.json"
QUALIFICATION_NAME = "qualification.json"
AUDIT_NAME = "lifecycle_audit.jsonl"


class PackageManifest(DomainModel):
    """The listing of every artifact in a package, by content hash."""

    schema_version: Literal[1] = 1
    package_id: str
    run_id: Name
    tenant: Name
    correlation_id: Name
    reservation_id: ReservationId | None = None
    created_at: UtcDatetime
    overall_validity: EvidenceValidity | None = None
    entries: tuple[PackageEntry, ...] = Field(min_length=1)
    refused_by_store: tuple[ArtifactName, ...] = ()
    """Names of entries the artifact store refused while the run was live (T35). Their bytes
    are in the package but not in the store; recovery re-ingests exactly these. Empty for a
    package whose every artifact was stored, and for every package written before T35."""

    @model_serializer(mode="wrap")
    def _omit_empty_refusals(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Serialise without ``refused_by_store`` while it is empty.

        That is exactly the shape of every package exported before T35 (see
        :func:`manifest_digest` for the matching digest rule)."""
        data: dict[str, Any] = handler(self)
        if not data.get("refused_by_store"):
            data.pop("refused_by_store", None)
        return data

    @model_validator(mode="after")
    def _unique_sorted(self) -> PackageManifest:
        names = [e.name for e in self.entries]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_entry", "artifact names must be unique")
        if names != sorted(names):
            raise PydanticCustomError("unsorted_entries", "entries must be sorted by name")
        refused = list(self.refused_by_store)
        if refused != sorted(set(refused)):
            raise PydanticCustomError(
                "unsorted_refused", "refused entries must be unique and sorted by name"
            )
        if not set(refused) <= set(names):
            raise PydanticCustomError(
                "unknown_refused", "a refused entry must be an entry of the package"
            )
        return self

    def entry(self, name: str) -> PackageEntry | None:
        for item in self.entries:
            if item.name == name:
                return item
        return None


def manifest_digest(manifest: PackageManifest) -> str:
    """The canonical hash that commits to a package manifest.

    ``refused_by_store`` joined the manifest after packages were already being exported. While
    it is empty it is left out of the hashed form, which is exactly the form every earlier
    package was hashed in, so older packages keep verifying (the serialised JSON drops it
    too). Once it lists a refusal it is part of the digest, so the marking cannot be added or
    removed without breaking verification."""
    if manifest.refused_by_store:
        return canonical_hash(manifest)
    return canonical_hash(manifest, exclude=("refused_by_store",))


class EvidencePackage(DomainModel):
    """A package manifest plus the digest that commits to it."""

    manifest: PackageManifest
    digest: ContentHash

    @model_validator(mode="after")
    def _digest_matches(self) -> EvidencePackage:
        if self.digest != manifest_digest(self.manifest):
            raise PydanticCustomError(
                "package_digest_mismatch", "digest does not match the package manifest"
            )
        return self

    @property
    def package_id(self) -> str:
        return self.manifest.package_id

    @property
    def run_id(self) -> str:
        return self.manifest.run_id

    @property
    def tenant(self) -> str:
        return self.manifest.tenant

    def entry(self, name: str) -> PackageEntry | None:
        return self.manifest.entry(name)


class PackageVerification(DomainModel):
    """The result of verifying an exported package."""

    ok: bool
    package_id: str
    problems: tuple[str, ...] = ()

    def raise_for_status(self) -> PackageVerification:
        if not self.ok:
            raise PackageVerificationError(self.problems)
        return self


class EvidencePackageBuilder:
    """Accumulate artifacts, then build and export an :class:`EvidencePackage`.

    The run manifest is mandatory (every package has one, §9). The scorecard, qualification
    and audit extract are optional so a failed or stopped run still produces a package.
    """

    def __init__(
        self,
        *,
        run_id: str,
        tenant: str,
        correlation_id: str,
        reservation_id: str | None = None,
        clock: Clock,
        ids: IdFactory,
    ) -> None:
        self._run_id = run_id
        self._tenant = tenant
        self._correlation_id = correlation_id
        self._reservation_id = reservation_id
        self._clock = clock
        self._ids = ids
        self._entries: dict[str, PackageEntry] = {}
        self._contents: dict[str, bytes] = {}
        self._run_manifest: RunManifest | None = None
        self._scorecard: Scorecard | None = None
        self._qualification: QualificationResult | None = None
        self._overall_validity: EvidenceValidity | None = None
        self._refused: set[str] = set()

    def mark_refused(self, name: str) -> None:
        """Record that the artifact store refused ``name``; the manifest will say so."""
        if name not in self._entries:
            raise DomainValidationError(
                "cannot mark an unknown artifact as refused",
                code="unknown_artifact",
                details={"name": name},
            )
        self._refused.add(name)

    def add_artifact(
        self,
        name: str,
        kind: ArtifactKind,
        content: bytes,
        *,
        source: str | None = None,
        restricted: bool = False,
    ) -> PackageEntry:
        """Register one content blob under a unique ``name``."""
        name = _validate_name(name)
        if name in self._entries:
            raise DomainValidationError(
                "artifact name already in package",
                code="duplicate_artifact",
                details={"name": name},
            )
        entry = PackageEntry(
            name=name,
            kind=kind,
            content_hash=hash_bytes(content),
            size_bytes=len(content),
            restricted=restricted,
            source=source,
        )
        self._entries[name] = entry
        self._contents[name] = bytes(content)
        return entry

    def add_run_manifest(self, manifest: RunManifest) -> PackageEntry:
        if not isinstance(manifest, RunManifest):
            raise DomainValidationError("expected a RunManifest", code="invalid_run_manifest")
        self._run_manifest = manifest
        # Full JSON (approvals and signature included), not the canonical content hash form.
        return self.add_artifact(
            RUN_MANIFEST_NAME, ArtifactKind.RUN_MANIFEST, manifest.to_json().encode("utf-8")
        )

    def add_scorecard(self, scorecard: Scorecard) -> PackageEntry:
        if not isinstance(scorecard, Scorecard):
            raise DomainValidationError("expected a Scorecard", code="invalid_scorecard")
        self._scorecard = scorecard
        self._overall_validity = scorecard.overall_validity
        return self.add_artifact(
            SCORECARD_NAME, ArtifactKind.SCORECARD, scorecard.to_json().encode("utf-8")
        )

    def add_qualification(self, qualification: QualificationResult) -> PackageEntry:
        self._qualification = qualification
        if self._overall_validity is None:
            self._overall_validity = qualification.run_validity
        return self.add_artifact(
            QUALIFICATION_NAME, ArtifactKind.OTHER, qualification.to_json().encode("utf-8")
        )

    def add_audit_extract(
        self,
        *,
        events: tuple[AuditEvent, ...] | None = None,
        raw: bytes | None = None,
    ) -> PackageEntry:
        """Add the lifecycle-audit extract, either as domain events or a raw JSONL export."""
        if (events is None) == (raw is None):
            raise DomainValidationError(
                "supply exactly one of events or raw", code="invalid_audit_extract"
            )
        if raw is not None:
            payload = bytes(raw)
        else:
            payload = ("\n".join(e.model_dump_json() for e in events or ()) + "\n").encode("utf-8")
        return self.add_artifact(AUDIT_NAME, ArtifactKind.LIFECYCLE_AUDIT, payload)

    @property
    def contents(self) -> dict[str, bytes]:
        """A copy of the name -> bytes map (the package's blobs)."""
        return dict(self._contents)

    def build(self) -> EvidencePackage:
        if self._run_manifest is None:
            raise DomainValidationError(
                "an evidence package needs a run manifest", code="missing_run_manifest"
            )
        entries = tuple(sorted(self._entries.values(), key=lambda e: e.name))
        manifest = PackageManifest(
            package_id=self._ids.new_id(IdPrefix.EVIDENCE_PACKAGE),
            run_id=self._run_id,
            tenant=self._tenant,
            correlation_id=self._correlation_id,
            reservation_id=self._reservation_id,
            created_at=self._clock.now(),
            overall_validity=self._overall_validity,
            entries=entries,
            refused_by_store=tuple(sorted(self._refused)),
        )
        return EvidencePackage(manifest=manifest, digest=manifest_digest(manifest))

    # --- export -----------------------------------------------------------

    def export_dir(self, dest: str | Path) -> EvidencePackage:
        """Write the package to ``dest`` (created if absent) and return it."""
        package = self.build()
        root = Path(dest)
        (root / ARTIFACT_DIR).mkdir(parents=True, exist_ok=True)
        (root / PACKAGE_JSON).write_text(package.to_json(), "utf-8")
        for name, content in self._contents.items():
            (root / ARTIFACT_DIR / name).write_bytes(content)
        return package

    def export_zip(self, dest: str | Path) -> EvidencePackage:
        """Write the package as a zip archive at ``dest`` and return it."""
        package = self.build()
        root = Path(dest)
        root.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(root, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(PACKAGE_JSON, package.to_json())
            for name in sorted(self._contents):
                archive.writestr(f"{ARTIFACT_DIR}/{name}", self._contents[name])
        return package


def _validate_name(name: str) -> str:
    try:
        return PackageEntry(
            name=name,
            kind=ArtifactKind.OTHER,
            content_hash="sha256:" + "0" * 64,
            size_bytes=0,
        ).name
    except DomainValidationError as exc:
        raise DomainValidationError(
            "invalid artifact name", code="invalid_artifact_name", details={"name": name}
        ) from exc


def _verify_entries(
    package: EvidencePackage,
    read_content: Callable[[str], bytes | None],
    present_names: set[str],
) -> list[str]:
    problems: list[str] = []
    manifest = package.manifest
    if package.digest != manifest_digest(manifest):
        problems.append("manifest_digest_mismatch")
    expected = {e.name for e in manifest.entries}
    for extra in sorted(present_names - expected):
        problems.append(f"unexpected:{extra}")
    for entry in manifest.entries:
        content = read_content(entry.name)
        if content is None:
            problems.append(f"missing:{entry.name}")
            continue
        if not entry.matches(content):
            problems.append(f"altered:{entry.name}")
    return problems


def _load_package(text: str) -> EvidencePackage:
    try:
        return EvidencePackage.from_json(text)
    except DomainValidationError as exc:
        # A manifest edited without recomputing the digest fails the self-consistency check;
        # surface it as a verification problem rather than an exception.
        raise PackageVerificationError(("package_manifest_invalid",)) from exc


def verify_package_dir(path: str | Path) -> PackageVerification:
    """Verify a package exported to a directory."""
    root = Path(path)
    package_json = root / PACKAGE_JSON
    if not package_json.is_file():
        raise DomainValidationError(
            "package.json not found", code="package_not_found", details={"path": str(root)}
        )
    try:
        package = _load_package(package_json.read_text("utf-8"))
    except PackageVerificationError as exc:
        return PackageVerification(
            ok=False, package_id="unknown", problems=tuple(exc.details["problems"])
        )
    artifact_dir = root / ARTIFACT_DIR
    present = {p.name for p in artifact_dir.glob("*")} if artifact_dir.is_dir() else set()

    def read_content(name: str) -> bytes | None:
        candidate = artifact_dir / name
        return candidate.read_bytes() if candidate.is_file() else None

    problems = _verify_entries(package, read_content, present)
    return PackageVerification(
        ok=not problems, package_id=package.package_id, problems=tuple(problems)
    )


def verify_package_zip(path: str | Path) -> PackageVerification:
    """Verify a package exported as a zip archive.

    A truncated, corrupt or non-zip archive is reported as ``ok=False`` with the problem
    ``archive_unreadable`` (it never raises and is never reported ok). A path that is not a
    file, or an archive without ``package.json``, is still a ``package_not_found`` error.
    """
    archive_path = Path(path)
    if not archive_path.is_file():
        raise DomainValidationError(
            "package archive not found", code="package_not_found", details={"path": str(path)}
        )
    unreadable = PackageVerification(
        ok=False, package_id="unknown", problems=("archive_unreadable",)
    )
    try:
        with zipfile.ZipFile(archive_path, "r") as archive:
            names = set(archive.namelist())
            if PACKAGE_JSON not in names:
                raise DomainValidationError(
                    "package.json not found in archive", code="package_not_found"
                )
            try:
                package = _load_package(archive.read(PACKAGE_JSON).decode("utf-8"))
            except PackageVerificationError as exc:
                return PackageVerification(
                    ok=False, package_id="unknown", problems=tuple(exc.details["problems"])
                )
            except UnicodeDecodeError:
                return PackageVerification(
                    ok=False, package_id="unknown", problems=("package_manifest_invalid",)
                )
            prefix = f"{ARTIFACT_DIR}/"
            present = {n[len(prefix) :] for n in names if n.startswith(prefix) and n != prefix}

            def read_content(name: str) -> bytes | None:
                member = f"{ARTIFACT_DIR}/{name}"
                return archive.read(member) if member in names else None

            problems = _verify_entries(package, read_content, present)
    except (zipfile.BadZipFile, zlib.error, EOFError, OSError):
        return unreadable
    return PackageVerification(
        ok=not problems, package_id=package.package_id, problems=tuple(problems)
    )
