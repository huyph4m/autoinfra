"""Topology revision record and its YAML form for Git review (plan §4.1, §10.1 step 3).

A :class:`TopologyRevision` is a frozen record. While it is a ``draft`` the store may
replace it; once ``approved`` (or ``rejected``) no store will modify or delete it.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import PositiveInt, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    ContentHash,
    DomainModel,
    DomainValidationError,
    Name,
    RevisionId,
    RevisionRef,
    Text,
    Topology,
    TopologyId,
    UtcDatetime,
    dump_yaml,
    load_yaml,
)
from cyberrange.topology.diagnostics import ValidationReport

REVISION_DOCUMENT_KIND = "topology_revision"
REVISION_FORMAT_VERSION = 1


class RevisionStatus(StrEnum):
    DRAFT = "draft"
    """Submitted, still replaceable, not usable for provisioning."""
    APPROVED = "approved"
    """Frozen: numbered, hashed, immutable."""
    REJECTED = "rejected"
    """Reviewed and refused; kept as a record, immutable."""


class TopologyRevision(DomainModel):
    """One revision of a logical topology (``topology_id`` is the lineage)."""

    id: RevisionId
    topology_id: TopologyId
    tenant: Name
    status: RevisionStatus = RevisionStatus.DRAFT
    number: PositiveInt | None = None
    """Assigned at approval; increases by one per approved revision of the topology."""
    content_hash: ContentHash
    """``topology.compute_hash()`` (canvas layout excluded); verified on every load."""
    topology: Topology
    parent_revision_id: RevisionId | None = None
    submitted_by: Name
    submitted_at: UtcDatetime
    updated_at: UtcDatetime
    comment: Text = ""
    decided_by: Name | None = None
    decided_at: UtcDatetime | None = None
    decision_comment: Text = ""
    validation: ValidationReport | None = None
    """The validation report the approval decision was based on."""

    @model_validator(mode="after")
    def _consistent(self) -> TopologyRevision:
        if self.content_hash != self.topology.compute_hash():
            raise PydanticCustomError(
                "content_hash_mismatch", "content_hash does not match the topology content"
            )
        if self.tenant != self.topology.tenant:
            raise PydanticCustomError(
                "tenant_mismatch", "revision tenant differs from the topology tenant"
            )
        decided = self.decided_by is not None and self.decided_at is not None
        if self.status is RevisionStatus.DRAFT:
            if self.number is not None or self.decided_by is not None or self.decided_at:
                raise PydanticCustomError(
                    "draft_has_decision", "a draft revision has no number and no decision"
                )
        elif not decided:
            raise PydanticCustomError(
                "decision_incomplete", "a decided revision records who decided and when"
            )
        if self.status is RevisionStatus.APPROVED:
            if self.number is None:
                raise PydanticCustomError(
                    "approved_without_number", "an approved revision has a revision number"
                )
            report = self.validation
            if report is None or report.has_errors or report.topology_hash != self.content_hash:
                raise PydanticCustomError(
                    "approved_without_clean_validation",
                    "an approved revision carries an error-free validation report for "
                    "exactly its content",
                )
        elif self.number is not None:
            raise PydanticCustomError(
                "unapproved_with_number", "only approved revisions are numbered"
            )
        return self

    @property
    def is_approved(self) -> bool:
        return self.status is RevisionStatus.APPROVED

    @property
    def is_draft(self) -> bool:
        return self.status is RevisionStatus.DRAFT

    def ref(self) -> RevisionRef:
        """The pinned reference a run manifest records. Only approved revisions have one."""
        if self.number is None:
            raise DomainValidationError(
                f"revision {self.id} is {self.status.value}, not approved",
                code="revision_not_approved",
                details={"revision_id": self.id, "status": self.status.value},
            )
        return RevisionRef(id=self.id, number=self.number, content_hash=self.content_hash)


def revision_to_data(revision: TopologyRevision) -> dict[str, Any]:
    """The reviewable document: revision metadata, then the compact topology."""
    meta = revision.to_data()
    meta.pop("topology")
    meta = {key: value for key, value in meta.items() if value not in (None, "")}
    return {
        "kind": REVISION_DOCUMENT_KIND,
        "format_version": REVISION_FORMAT_VERSION,
        "revision": meta,
        "topology": revision.topology.to_data(exclude_defaults=True),
    }


def revision_to_yaml(revision: TopologyRevision) -> str:
    """Deterministic YAML for Git review. Round-trips through :func:`revision_from_yaml`."""
    return dump_yaml(revision_to_data(revision))


class _RevisionDocument(DomainModel):
    kind: Literal["topology_revision"]
    format_version: Literal[1]
    revision: dict[str, Any]
    topology: dict[str, Any]


def revision_from_data(data: Any) -> TopologyRevision:
    """Parse a revision document; the content hash is re-verified (tampering fails)."""
    document = _RevisionDocument.parse(data)
    if "topology" in document.revision:
        raise DomainValidationError(
            "revision metadata must not embed a topology", code="invalid_revision_document"
        )
    return TopologyRevision.parse({**document.revision, "topology": document.topology})


def revision_from_yaml(text: str) -> TopologyRevision:
    return revision_from_data(load_yaml(text))


def is_revision_document(data: Any) -> bool:
    return isinstance(data, dict) and data.get("kind") == REVISION_DOCUMENT_KIND
