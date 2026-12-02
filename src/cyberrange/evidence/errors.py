"""Evidence-service errors (plan §9, §11 evidence and data).

All subclass the domain error hierarchy so they carry a stable machine-readable ``code``
and serialise through :meth:`CyberRangeError.to_dict`. No value that could carry content
or a credential is ever echoed into an error message.
"""

from __future__ import annotations

from cyberrange.domain import (
    ConflictError,
    InvariantViolationError,
    NotFoundError,
)


class ArtifactNotFoundError(NotFoundError):
    """No artifact with that id is visible to the requesting tenant."""

    def __init__(self, artifact_id: str, *, tenant: str) -> None:
        super().__init__(
            "artifact not found",
            code="artifact_not_found",
            details={"artifact_id": artifact_id, "tenant": tenant},
        )


class ArtifactDisposedError(NotFoundError):
    """The artifact exists only as a tombstone; its content was disposed."""

    def __init__(self, artifact_id: str, *, tenant: str) -> None:
        super().__init__(
            "artifact content has been disposed",
            code="artifact_disposed",
            details={"artifact_id": artifact_id, "tenant": tenant},
        )


class EvidenceIntegrityError(InvariantViolationError):
    """Stored content does not match its recorded hash: corruption or tampering."""

    def __init__(self, artifact_id: str, *, tenant: str) -> None:
        super().__init__(
            "stored evidence does not match its recorded content hash",
            code="evidence_integrity",
            details={"artifact_id": artifact_id, "tenant": tenant},
        )


class RetentionHoldError(ConflictError):
    """Disposal was refused because the artifact is under a retention hold."""

    def __init__(self, artifact_id: str, *, tenant: str) -> None:
        super().__init__(
            "artifact is under a retention hold and cannot be disposed",
            code="retention_hold",
            details={"artifact_id": artifact_id, "tenant": tenant},
        )


class EvidenceStoreUnavailableError(InvariantViolationError):
    """The store failed its write-and-read-back probe: it cannot be trusted with evidence."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            "evidence store failed its write probe",
            code="evidence_store_unavailable",
            details={"reason": reason},
        )


class PackageVerificationError(InvariantViolationError):
    """An exported evidence package failed verification."""

    def __init__(self, problems: tuple[str, ...]) -> None:
        super().__init__(
            "evidence package failed verification",
            code="package_verification_failed",
            details={"problems": list(problems)},
        )
