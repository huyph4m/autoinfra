"""Evidence store, qualification, scorecard and package (task T07; plan §9, §6.1, §7, §11).

Public surface (import from ``cyberrange.evidence``):

* Artifacts and store - :class:`ArtifactStore` (protocol), :class:`InMemoryArtifactStore`,
  :class:`FilesystemArtifactStore`; :class:`NewArtifact`, :class:`StoredArtifact`,
  :class:`Tombstone`, :class:`ArtifactKind`, :class:`RetentionClass`.
* Qualification - :func:`qualify` with :class:`RequiredSource`, :class:`ObservedSource`,
  :class:`ClockDriftSample`, :class:`PhaseExecution`, :class:`PhaseQualification`,
  :class:`QualificationResult`.
* Scorecard - :func:`build_scorecard` with :class:`GroundTruthRecord`,
  :class:`DutObservation`, :class:`DutDecision`, :class:`SinkCounters`,
  :class:`TargetHealthSample`, and the measure models; :class:`Scorecard`.
* Report history - :class:`ReportHistory`, :class:`ScorecardReport`, :class:`ReportStatus`.
* Package - :class:`EvidencePackageBuilder`, :class:`EvidencePackage`,
  :class:`PackageManifest`, :class:`PackageEntry`, :func:`verify_package_dir`,
  :func:`verify_package_zip`, :class:`PackageVerification`.
* Recovery - :func:`recover_refused_artifacts`, :class:`RecoveryResult` (T35).
* Errors - :class:`ArtifactNotFoundError`, :class:`ArtifactDisposedError`,
  :class:`EvidenceIntegrityError`, :class:`RetentionHoldError`,
  :class:`PackageVerificationError`.
"""

from cyberrange.evidence.artifacts import (
    ArtifactKind,
    ArtifactName,
    NewArtifact,
    PackageEntry,
    RetentionClass,
    StoredArtifact,
    Tombstone,
)
from cyberrange.evidence.errors import (
    ArtifactDisposedError,
    ArtifactNotFoundError,
    EvidenceIntegrityError,
    EvidenceStoreUnavailableError,
    PackageVerificationError,
    RetentionHoldError,
)
from cyberrange.evidence.package import (
    EvidencePackage,
    EvidencePackageBuilder,
    PackageManifest,
    PackageVerification,
    verify_package_dir,
    verify_package_zip,
)
from cyberrange.evidence.qualification import (
    ClockDriftSample,
    ObservedSource,
    PhaseExecution,
    PhaseQualification,
    QualificationResult,
    RequiredSource,
    qualify,
)
from cyberrange.evidence.recovery import RecoveryResult, recover_refused_artifacts
from cyberrange.evidence.report import (
    ReportHistory,
    ReportStatus,
    ScorecardReport,
)
from cyberrange.evidence.scorecard import (
    AvailabilityMeasures,
    DetectionMeasures,
    DutDecision,
    DutObservation,
    ExpectedVsObservedRow,
    GroundTruthRecord,
    LatencyMeasures,
    PhaseScore,
    Scorecard,
    SinkCounters,
    TargetHealthSample,
    ThroughputMeasures,
    build_scorecard,
)
from cyberrange.evidence.store import (
    ArtifactStore,
    FilesystemArtifactStore,
    InMemoryArtifactStore,
)

__all__ = [
    "ArtifactDisposedError",
    "ArtifactKind",
    "ArtifactName",
    "ArtifactNotFoundError",
    "ArtifactStore",
    "AvailabilityMeasures",
    "ClockDriftSample",
    "DetectionMeasures",
    "DutDecision",
    "DutObservation",
    "EvidenceIntegrityError",
    "EvidencePackage",
    "EvidencePackageBuilder",
    "EvidenceStoreUnavailableError",
    "ExpectedVsObservedRow",
    "FilesystemArtifactStore",
    "GroundTruthRecord",
    "InMemoryArtifactStore",
    "LatencyMeasures",
    "NewArtifact",
    "ObservedSource",
    "PackageEntry",
    "PackageManifest",
    "PackageVerification",
    "PackageVerificationError",
    "PhaseExecution",
    "PhaseQualification",
    "PhaseScore",
    "QualificationResult",
    "RecoveryResult",
    "ReportHistory",
    "ReportStatus",
    "RequiredSource",
    "RetentionClass",
    "RetentionHoldError",
    "Scorecard",
    "ScorecardReport",
    "SinkCounters",
    "StoredArtifact",
    "TargetHealthSample",
    "ThroughputMeasures",
    "Tombstone",
    "build_scorecard",
    "qualify",
    "recover_refused_artifacts",
    "verify_package_dir",
    "verify_package_zip",
]
