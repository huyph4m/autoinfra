"""Topology revision service: submit, validate, approve, reject (plan §4.1, §10.1 steps 2-3).

``submit`` creates a draft; ``approve`` re-validates against the current catalog
approvals and, only if there is no error diagnostic, freezes the revision with its
content hash and the next revision number of its topology. Approved and rejected
revisions are immutable and can never be deleted. Every state change emits an audit
event.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    Topology,
    load_yaml,
)
from cyberrange.topology.approvals import ApprovalSource
from cyberrange.topology.budget import VALIDATION_BUDGET
from cyberrange.topology.definitions import DefinitionSource
from cyberrange.topology.diagnostics import ValidationReport
from cyberrange.topology.diff import TopologyDiff, diff_topologies
from cyberrange.topology.revisions import (
    RevisionStatus,
    TopologyRevision,
    is_revision_document,
    revision_from_data,
    revision_to_yaml,
)
from cyberrange.topology.store import RevisionStore
from cyberrange.topology.validation import check_min_prefixlen, validate_data, validate_topology

_SUBJECT = "topology_revision"


class RevisionService:
    """Lifecycle of topology revisions over a :class:`RevisionStore`."""

    def __init__(
        self,
        *,
        store: RevisionStore,
        approvals: ApprovalSource,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        min_prefixlen: Mapping[int, int] | None = None,
        definitions: DefinitionSource | None = None,
        validation_budget: int = VALIDATION_BUDGET,
    ) -> None:
        self._definitions = definitions
        self._budget = validation_budget
        self._min_prefixlen = check_min_prefixlen(min_prefixlen)
        self._store = store
        self._approvals = approvals
        self._clock = clock
        self._ids = ids
        self._audit = audit

    # ------------------------------------------------------------------ helpers

    def _emit(
        self,
        action: str,
        revision: TopologyRevision | None,
        *,
        actor: str,
        correlation_id: str,
        tenant: str | None,
        subject_id: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        info: dict[str, Any] = {}
        if revision is not None:
            info = {
                "topology_id": revision.topology_id,
                "status": revision.status.value,
                "content_hash": revision.content_hash,
            }
            if revision.number is not None:
                info["number"] = revision.number
        info.update(details or {})
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type=_SUBJECT,
                subject_id=subject_id,
                tenant=tenant,
                correlation_id=correlation_id,
                outcome=outcome,
                details=info,
            )
        )

    def _correlation(self, correlation_id: str | None) -> str:
        return correlation_id or self._ids.new_id(IdPrefix.CORRELATION)

    def validate(self, topology: Topology) -> ValidationReport:
        """Validate a topology against the current approvals (no side effects)."""
        return validate_topology(
            topology,
            self._approvals,
            min_prefixlen=self._min_prefixlen,
            definitions=self._definitions,
            validation_budget=self._budget,
        )

    def validate_data(self, data: Mapping[str, Any] | str) -> ValidationReport:
        """Validate an unparsed topology document with this service's approvals and
        definition lookup (schema and structural failures become diagnostics)."""
        return validate_data(
            data,
            self._approvals,
            min_prefixlen=self._min_prefixlen,
            definitions=self._definitions,
            validation_budget=self._budget,
        )

    # ------------------------------------------------------------------- submit

    def submit(
        self,
        topology: Topology,
        *,
        actor: str,
        topology_id: str | None = None,
        parent_revision_id: str | None = None,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> TopologyRevision:
        """Create a draft revision. Without ``topology_id`` a new topology lineage starts.

        A given ``topology_id`` must already have revisions of the same tenant; a
        ``parent_revision_id`` must be a revision of that lineage.
        """
        cid = self._correlation(correlation_id)
        try:
            topology_id = self._lineage(topology, topology_id, parent_revision_id)
        except (NotFoundError, ConflictError) as exc:
            self._emit(
                "topology.submit",
                None,
                actor=actor,
                correlation_id=cid,
                tenant=topology.tenant,
                subject_id=topology_id or parent_revision_id or "new",
                outcome=AuditOutcome.FAILURE,
                details={"reason": exc.code},
            )
            raise
        now = self._clock.now()
        revision = TopologyRevision(
            id=self._ids.new_id(IdPrefix.REVISION),
            topology_id=topology_id,
            tenant=topology.tenant,
            content_hash=topology.compute_hash(),
            topology=topology,
            parent_revision_id=parent_revision_id,
            submitted_by=actor,
            submitted_at=now,
            updated_at=now,
            comment=comment,
            validation=self.validate(topology),
        )
        self._store.add(revision)
        self._emit(
            "topology.submit",
            revision,
            actor=actor,
            correlation_id=cid,
            tenant=revision.tenant,
            subject_id=revision.id,
            details={"errors": len(revision.validation.errors) if revision.validation else 0},
        )
        return revision

    def _lineage(
        self, topology: Topology, topology_id: str | None, parent_revision_id: str | None
    ) -> str:
        if topology_id is None:
            if parent_revision_id is not None:
                topology_id = self._store.get(parent_revision_id).topology_id
            else:
                topology_id = self._ids.new_id(IdPrefix.TOPOLOGY)
        else:
            lineage = self._store.list(topology_id=topology_id)
            if not lineage:
                raise NotFoundError(
                    f"no topology {topology_id!r}",
                    code="topology_not_found",
                    details={"topology_id": topology_id},
                )
            if lineage[0].tenant != topology.tenant:
                raise ConflictError(
                    f"topology {topology_id} belongs to another tenant",
                    code="tenant_mismatch",
                    details={"topology_id": topology_id},
                )
        if parent_revision_id is not None:
            parent = self._store.get(parent_revision_id)
            if parent.tenant != topology.tenant:
                raise ConflictError(
                    f"revision {parent_revision_id} belongs to another tenant",
                    code="tenant_mismatch",
                    details={"parent_revision_id": parent.id},
                )
            if parent.topology_id != topology_id:
                raise ConflictError(
                    f"revision {parent_revision_id} is not part of topology {topology_id}",
                    code="parent_revision_mismatch",
                    details={"topology_id": topology_id, "parent_revision_id": parent.id},
                )
        return topology_id

    def update_draft(
        self,
        revision_id: str,
        topology: Topology,
        *,
        actor: str,
        correlation_id: str | None = None,
    ) -> TopologyRevision:
        """Replace the content of a draft. Approved/rejected revisions refuse."""
        cid = self._correlation(correlation_id)
        stored = self._store.get(revision_id)
        if not stored.is_draft:
            self._emit(
                "topology.update",
                stored,
                actor=actor,
                correlation_id=cid,
                tenant=stored.tenant,
                subject_id=stored.id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "revision_immutable"},
            )
            raise ConflictError(
                f"revision {stored.id} is {stored.status.value} and can never be modified",
                code="revision_immutable",
                details={"revision_id": stored.id, "status": stored.status.value},
            )
        if topology.tenant != stored.tenant:
            self._emit(
                "topology.update",
                stored,
                actor=actor,
                correlation_id=cid,
                tenant=stored.tenant,
                subject_id=stored.id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "tenant_mismatch"},
            )
            raise ConflictError(
                "a draft cannot move to another tenant",
                code="tenant_mismatch",
                details={"revision_id": stored.id},
            )
        revision = stored.evolve(
            topology=topology,
            content_hash=topology.compute_hash(),
            updated_at=self._clock.now(),
            validation=self.validate(topology),
        )
        self._store.update(revision)
        self._emit(
            "topology.update",
            revision,
            actor=actor,
            correlation_id=cid,
            tenant=revision.tenant,
            subject_id=revision.id,
        )
        return revision

    def delete_draft(
        self, revision_id: str, *, actor: str, correlation_id: str | None = None
    ) -> None:
        """Delete a draft. Approved/rejected revisions can never be deleted."""
        cid = self._correlation(correlation_id)
        stored = self._store.get(revision_id)
        try:
            self._store.delete(revision_id)
        except ConflictError:
            self._emit(
                "topology.delete",
                stored,
                actor=actor,
                correlation_id=cid,
                tenant=stored.tenant,
                subject_id=stored.id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "revision_immutable"},
            )
            raise
        self._emit(
            "topology.delete",
            stored,
            actor=actor,
            correlation_id=cid,
            tenant=stored.tenant,
            subject_id=stored.id,
        )

    # ----------------------------------------------------------------- decision

    def approve(
        self,
        revision_id: str,
        *,
        actor: str,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> TopologyRevision:
        """Freeze a draft with the next revision number, if it validates without errors.

        Validation runs again here (catalog approvals may have changed since submit).
        A report with any error raises ``DomainValidationError`` (``revision_has_errors``)
        carrying the diagnostics; the draft is left unchanged.
        """
        cid = self._correlation(correlation_id)
        stored = self._store.get(revision_id)
        if not stored.is_draft:
            self._emit(
                "topology.approve",
                stored,
                actor=actor,
                correlation_id=cid,
                tenant=stored.tenant,
                subject_id=stored.id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "revision_not_draft"},
            )
            raise ConflictError(
                f"revision {stored.id} is already {stored.status.value}",
                code="revision_not_draft",
                details={"revision_id": stored.id, "status": stored.status.value},
            )
        report = self.validate(stored.topology)
        if report.has_errors:
            self._store.update(stored.evolve(validation=report))
            self._emit(
                "topology.approve",
                stored,
                actor=actor,
                correlation_id=cid,
                tenant=stored.tenant,
                subject_id=stored.id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "revision_has_errors", "error_codes": list(report.codes)},
            )
            raise DomainValidationError(
                f"revision {stored.id} has {len(report.errors)} validation error(s) and "
                "cannot be approved",
                code="revision_has_errors",
                details={
                    "revision_id": stored.id,
                    "diagnostics": [d.to_data() for d in report.errors],
                },
            )
        now = self._clock.now()
        approved = stored.evolve(
            status=RevisionStatus.APPROVED,
            number=self._store.last_number(stored.topology_id) + 1,
            decided_by=actor,
            decided_at=now,
            decision_comment=comment,
            updated_at=now,
            validation=report,
        )
        self._store.update(approved)
        self._emit(
            "topology.approve",
            approved,
            actor=actor,
            correlation_id=cid,
            tenant=approved.tenant,
            subject_id=approved.id,
        )
        return approved

    def reject(
        self,
        revision_id: str,
        *,
        actor: str,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> TopologyRevision:
        """Record a reviewer's refusal. A rejected revision is immutable."""
        cid = self._correlation(correlation_id)
        stored = self._store.get(revision_id)
        if not stored.is_draft:
            self._emit(
                "topology.reject",
                stored,
                actor=actor,
                correlation_id=cid,
                tenant=stored.tenant,
                subject_id=stored.id,
                outcome=AuditOutcome.FAILURE,
                details={"reason": "revision_not_draft"},
            )
            raise ConflictError(
                f"revision {stored.id} is already {stored.status.value}",
                code="revision_not_draft",
                details={"revision_id": stored.id, "status": stored.status.value},
            )
        now = self._clock.now()
        rejected = stored.evolve(
            status=RevisionStatus.REJECTED,
            decided_by=actor,
            decided_at=now,
            decision_comment=comment,
            updated_at=now,
        )
        self._store.update(rejected)
        self._emit(
            "topology.reject",
            rejected,
            actor=actor,
            correlation_id=cid,
            tenant=rejected.tenant,
            subject_id=rejected.id,
        )
        return rejected

    # -------------------------------------------------------------------- reads

    def get(self, revision_id: str) -> TopologyRevision:
        return self._store.get(revision_id)

    def list(
        self,
        *,
        topology_id: str | None = None,
        tenant: str | None = None,
        status: RevisionStatus | None = None,
    ) -> tuple[TopologyRevision, ...]:
        return self._store.list(topology_id=topology_id, tenant=tenant, status=status)

    def latest_approved(self, topology_id: str) -> TopologyRevision:
        approved = self._store.list(topology_id=topology_id, status=RevisionStatus.APPROVED)
        if not approved:
            raise NotFoundError(
                f"topology {topology_id!r} has no approved revision",
                code="no_approved_revision",
                details={"topology_id": topology_id},
            )
        return max(approved, key=lambda r: r.number or 0)

    def diff(self, old_revision_id: str, new_revision_id: str) -> TopologyDiff:
        old = self._store.get(old_revision_id)
        new = self._store.get(new_revision_id)
        return diff_topologies(old.topology, new.topology)

    # ------------------------------------------------------------ import/export

    def export_yaml(self, revision_id: str) -> str:
        """The revision as deterministic YAML for Git review."""
        return revision_to_yaml(self._store.get(revision_id))

    def import_yaml(
        self,
        text: str,
        *,
        actor: str,
        topology_id: str | None = None,
        comment: str = "",
        correlation_id: str | None = None,
    ) -> TopologyRevision:
        """Submit the topology from a revision document or a bare topology as a new draft.

        A revision document's hash is verified (an edited file whose hash no longer
        matches is refused). Approval state is never imported: approval only happens
        through :meth:`approve`.
        """
        data = load_yaml(text)
        if is_revision_document(data):
            topology = revision_from_data(data).topology
        else:
            topology = Topology.parse(data)
        return self.submit(
            topology,
            actor=actor,
            topology_id=topology_id,
            comment=comment,
            correlation_id=correlation_id,
        )
