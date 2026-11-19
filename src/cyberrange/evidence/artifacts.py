"""Evidence artifact models (plan §9 evidence package, §11 evidence and data).

A :class:`StoredArtifact` is *metadata only* - a reference and a ``sha256`` content hash,
never the bytes. The content lives in an :mod:`cyberrange.evidence.store` backend, keyed by
its hash (content addressing) and segregated by tenant. Disposal never erases silently: it
leaves a :class:`Tombstone` (plan §11 "secure disposal", "chain of custody").
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, Field, NonNegativeInt, StringConstraints

from cyberrange.domain import (
    ContentHash,
    CorrelationId,
    DomainModel,
    FrozenMap,
    JsonData,
    Name,
    ReservationId,
    RunId,
    UtcDatetime,
    check_no_secrets,
    is_content_hash,
    looks_like_secret_value,
)

ARTIFACT_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,126}$"
ArtifactName = Annotated[str, StringConstraints(pattern=ARTIFACT_NAME_PATTERN)]
"""A safe, slash-free file name for an artifact (so an export path cannot escape)."""

Labels = Annotated[FrozenMap[str, JsonData], AfterValidator(check_no_secrets)]
"""Free-form, immutable labels, screened for secrets and command keys."""


def _screened_locator(value: str) -> str:
    if looks_like_secret_value(value):
        raise ValueError("locator looks like it carries a credential")
    return value


Locator = Annotated[
    str, StringConstraints(min_length=1, max_length=500), AfterValidator(_screened_locator)
]
"""An opaque pointer to where native evidence came from; credential-looking text is rejected."""


class ArtifactKind(StrEnum):
    """What an evidence artifact is, mapped to the plan §9 evidence-package rows."""

    RUN_MANIFEST = "run_manifest"
    LIFECYCLE_AUDIT = "lifecycle_audit"
    GROUND_TRUTH = "ground_truth"
    """Generator counters, stream/profile references, execution outcomes, endpoint actions."""
    DUT_EVIDENCE = "dut_evidence"
    """Alerts, policy decisions, session records, native product events."""
    TARGET_EVIDENCE = "target_evidence"
    """Target health, application/transaction outcomes, performance metrics."""
    CAPTURE = "capture"
    """Packet or flow capture (reference/hash only; payloads are redacted/restricted)."""
    TELEMETRY = "telemetry"
    """Collector/sensor telemetry export."""
    SCORECARD = "scorecard"
    REPORT = "report"
    OTHER = "other"


class RetentionClass(StrEnum):
    """Tenant-scoped retention classification (plan §11 "retention classification")."""

    TRANSIENT = "transient"
    STANDARD = "standard"
    EXTENDED = "extended"
    PERMANENT = "permanent"


class NewArtifact(DomainModel):
    """What a caller supplies to store one artifact; the store computes hash, size, id, time.

    ``retention_hold`` is an explicit legal/evidence hold: while it is set, the artifact can
    never be disposed. ``restricted`` marks content that must be redacted or access-limited
    (e.g. a capture that may contain sensitive payloads).
    """

    tenant: Name
    reservation_id: ReservationId
    correlation_id: CorrelationId
    name: ArtifactName
    kind: ArtifactKind
    run_id: RunId | None = None
    source: Name | None = None
    """Logical producer of the artifact (adapter / node / collector name)."""
    retention_class: RetentionClass = RetentionClass.STANDARD
    restricted: bool = False
    retention_hold: bool = False
    media_type: Annotated[str, StringConstraints(max_length=100)] | None = None
    locator: Locator | None = None
    labels: Labels = Field(default_factory=dict)


class StoredArtifact(DomainModel):
    """Frozen metadata for one stored artifact (no content).

    The content hash is authoritative: the store recomputes it on every read, so a byte
    changed on disk is detected rather than trusted.
    """

    id: Annotated[str, StringConstraints(pattern=r"^art_[A-Za-z0-9]{1,64}$")]
    tenant: Name
    reservation_id: ReservationId
    correlation_id: CorrelationId
    run_id: RunId | None = None
    name: ArtifactName
    kind: ArtifactKind
    source: Name | None = None
    content_hash: ContentHash
    size_bytes: NonNegativeInt
    retention_class: RetentionClass
    restricted: bool
    retention_hold: bool
    media_type: Annotated[str, StringConstraints(max_length=100)] | None = None
    locator: Locator | None = None
    labels: Labels = Field(default_factory=dict)
    created_at: UtcDatetime
    disposed: bool = False

    def manifest_entry(self) -> PackageEntry:
        """The package-manifest row for this artifact (name, kind, hash, size)."""
        return PackageEntry(
            name=self.name,
            kind=self.kind,
            content_hash=self.content_hash,
            size_bytes=self.size_bytes,
            restricted=self.restricted,
            source=self.source,
        )


class Tombstone(DomainModel):
    """The record left behind when an artifact's content is disposed (never a silent gap)."""

    artifact_id: Annotated[str, StringConstraints(pattern=r"^art_[A-Za-z0-9]{1,64}$")]
    tenant: Name
    name: ArtifactName
    kind: ArtifactKind
    content_hash: ContentHash
    size_bytes: NonNegativeInt
    reservation_id: ReservationId
    retention_class: RetentionClass
    disposed_at: UtcDatetime
    disposed_by: Name
    reason: Annotated[str, StringConstraints(min_length=1, max_length=4000)]


class PackageEntry(DomainModel):
    """One row of an evidence-package manifest: the content hash of one member artifact."""

    name: ArtifactName
    kind: ArtifactKind
    content_hash: ContentHash
    size_bytes: NonNegativeInt
    restricted: bool = False
    source: Name | None = None

    def matches(self, content: bytes) -> bool:
        """True if ``content`` hashes to this entry's recorded hash and length."""
        from cyberrange.domain import hash_bytes

        return len(content) == self.size_bytes and hash_bytes(content) == self.content_hash


def is_artifact_content_hash(value: str) -> bool:
    """Convenience re-export guard used by stores and the package builder."""
    return is_content_hash(value)
