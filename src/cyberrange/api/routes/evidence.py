"""Evidence routes: package, scorecard, export (plan §9, §11; safety invariant 5).

Nothing here changes or erases evidence. Every read re-verifies the exported package against
its manifest: a package that fails verification is reported ``verified=false`` with validity
``invalid`` (never the recorded pass), the scorecard is refused (409
``evidence_integrity_failed``) and the export is withheld. Server paths never leave the API.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter
from fastapi.responses import Response

from cyberrange.api import lookups
from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, not_found
from cyberrange.domain import AuditOutcome, ConflictError, EvidenceValidity
from cyberrange.evidence import (
    EvidencePackage,
    PackageVerification,
    verify_package_dir,
)
from cyberrange.evidence.package import ARTIFACT_DIR, PACKAGE_JSON, SCORECARD_NAME
from cyberrange.policy import Action
from cyberrange.runs import RunRecord

router = APIRouter(tags=["evidence"])


def load_package(record: RunRecord) -> tuple[Path, EvidencePackage, PackageVerification]:
    result = record.result
    if result is None or result.package_dir is None:
        raise ConflictError(
            "the run has no evidence package yet",
            code="evidence_not_ready",
            details={"state": record.state.value},
        )
    root = Path(result.package_dir)
    try:
        verification = verify_package_dir(root)
        package = EvidencePackage.from_json((root / PACKAGE_JSON).read_text("utf-8"))
    except Exception as exc:  # unreadable or tampered: fail closed, never a pass
        raise ConflictError(
            "the evidence package cannot be read or verified",
            code="evidence_integrity_failed",
            details={"problems": ["package_unreadable"]},
        ) from exc
    return root, package, verification


def _authorize(g: Gate, run_id: str, action: Action) -> RunRecord:
    ctx = lookups.run(g, run_id)
    g.require(
        action,
        resource_type="evidence",
        resource_id=ctx.record.id,
        reservation=ctx.reservation.reservation,
    )
    return ctx.record


@router.get(
    "/runs/{run_id}/evidence",
    response_model=m.EvidenceView,
    summary="The run's evidence package manifest, re-verified against its content hashes",
)
def get_evidence(run_id: str, g: GateDep) -> m.EvidenceView:
    record = _authorize(g, run_id, Action.EVIDENCE_VIEW)
    _, package, verification = load_package(record)
    assert record.result is not None
    validity = record.result.validity if verification.ok else EvidenceValidity.INVALID
    return m.EvidenceView(
        run_id=record.id,
        validity=validity,
        end_condition=record.end_condition.value if record.end_condition else None,
        package_id=package.package_id,
        package_digest=package.digest,
        verified=verification.ok,
        problems=list(verification.problems),
        entries=[e.to_data() for e in package.manifest.entries],
    )


@router.get(
    "/runs/{run_id}/scorecard",
    response_model=m.ScorecardView,
    summary="The run's scorecard with its validity qualification",
)
def get_scorecard(run_id: str, g: GateDep) -> m.ScorecardView:
    record = _authorize(g, run_id, Action.EVIDENCE_VIEW)
    root, package, verification = load_package(record)
    if not verification.ok:
        raise ConflictError(
            "the evidence package failed verification; its scorecard is not served",
            code="evidence_integrity_failed",
            details={"problems": list(verification.problems)},
        )
    entry = package.entry(SCORECARD_NAME)
    if entry is None:
        raise not_found("scorecard", record.id)
    document: dict[str, Any] = json.loads((root / ARTIFACT_DIR / SCORECARD_NAME).read_bytes())
    assert record.result is not None
    return m.ScorecardView(run_id=record.id, validity=record.result.validity, scorecard=document)


@router.get(
    "/runs/{run_id}/evidence/export",
    response_class=Response,
    responses={200: {"content": {"application/zip": {}}, "description": "The package as a zip."}},
    summary="Download the verified evidence package as a zip (audited)",
)
def export_evidence(run_id: str, g: GateDep) -> Response:
    record = _authorize(g, run_id, Action.EVIDENCE_EXPORT)
    root, package, verification = load_package(record)
    if not verification.ok:
        raise ConflictError(
            "the evidence package failed verification; it is not exported",
            code="evidence_integrity_failed",
            details={"problems": list(verification.problems)},
        )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(root / PACKAGE_JSON, PACKAGE_JSON)
        for entry in package.manifest.entries:
            archive.write(root / ARTIFACT_DIR / entry.name, f"{ARTIFACT_DIR}/{entry.name}")
    g.event(
        "evidence.export",
        "run",
        record.id,
        AuditOutcome.SUCCESS,
        correlation_id=record.correlation_id,
        details={"package_digest": package.digest, "entries": len(package.manifest.entries)},
    )
    return Response(
        buffer.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="evidence-{record.id}.zip"',
            "X-Evidence-Digest": package.digest,
        },
    )
