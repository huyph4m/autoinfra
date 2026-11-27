"""POC closeout checklist (plan §10.4 step 7, §7 retained evidence, §11 secure disposal).

The checklist has six steps; each is recorded with who did it, when, and the references it
covered (receipt IDs, secret references, licence names; never values):

* ``vendor_access_revoked`` - every vendor grant of the reservation is ended. No
  prerequisite: revocation is never blocked (invariant 7 and the emergency path).
* ``evidence_retained`` - every run the session let through is closed with a verified
  evidence package. Evidence is never erased by closeout (invariant 5); this step only
  confirms it is retained.
* ``dut_restored`` - the DUT(s) and the named targets are restored: a receipt for each, and
  for a DUT the restored policy hash equals the charter's baseline policy hash when the
  charter pins one. Needs vendor access revoked first.
* ``secrets_removed`` / ``licences_removed`` - every temporary secret reference and licence
  the charter agreed to remove is covered. Needs vendor access revoked first.
* ``range_released`` - the range is torn down and the reservation released (the T13
  teardown result). Needs every other step: nothing is released with an open item.

A step recorded twice returns the first record unchanged unless it was incomplete.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from typing import Any

from cyberrange.domain import (
    AuditOutcome,
    AuditSink,
    Clock,
    ContentHash,
    DomainModel,
    IdFactory,
    Name,
    Principal,
    RangeState,
    SecretRef,
)
from cyberrange.poc._audit import Auditor
from cyberrange.poc.charter import CharterService
from cyberrange.poc.errors import CloseoutIncompleteError
from cyberrange.poc.records import (
    K_CLOSEOUT,
    CloseoutEntry,
    CloseoutRecord,
    CloseoutStep,
    PocSession,
    VendorGrantStatus,
)
from cyberrange.poc.session import PocSessionService
from cyberrange.poc.store import PocStore
from cyberrange.poc.vendor import VendorAccessService
from cyberrange.runs import RunRecord
from cyberrange.workflow import TeardownResult

_NEEDS_REVOKED = (
    CloseoutStep.DUT_RESTORED,
    CloseoutStep.SECRETS_REMOVED,
    CloseoutStep.LICENCES_REMOVED,
)


class RestoreReceipt(DomainModel):
    """Proof that one node was restored: receipts, and for a DUT its restored policy hash."""

    node: Name
    receipt_ids: tuple[Name, ...]
    restored_policy_hash: ContentHash | None = None


class CloseoutService:
    """Records the closeout checklist of a POC reservation."""

    def __init__(
        self,
        *,
        store: PocStore,
        charters: CharterService,
        sessions: PocSessionService,
        vendor: VendorAccessService,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
    ) -> None:
        self._store = store
        self._charters = charters
        self._sessions = sessions
        self._vendor = vendor
        self._clock = clock
        self._audit = Auditor(audit, clock, ids)
        self._lock = threading.RLock()

    def get(self, reservation_id: str, *, tenant: str) -> CloseoutRecord:
        """The closeout record (started on first use)."""
        session = self._sessions.get(reservation_id, tenant=tenant)
        return self._record(session)

    def _record(self, session: PocSession) -> CloseoutRecord:
        record = self._store.fetch(K_CLOSEOUT, session.reservation_id, CloseoutRecord)
        if record is None:
            record = CloseoutRecord(
                reservation_id=session.reservation_id,
                charter_id=session.charter_id,
                tenant=session.tenant,
                correlation_id=session.correlation_id,
                started_at=self._clock.now(),
            )
            self._store.insert(K_CLOSEOUT, session.reservation_id, record)
        return record

    def _add(
        self,
        session: PocSession,
        actor: Principal,
        step: CloseoutStep,
        *,
        detail: str,
        refs: Sequence[str] = (),
    ) -> CloseoutRecord:
        record = self._record(session)
        if record.entry(step) is not None:
            return record
        now = self._clock.now()
        entry = CloseoutEntry(
            step=step, done_by=actor.id, done_at=now, detail=detail, refs=tuple(sorted(refs))
        )
        updated = record.evolve(entries=(*record.entries, entry))
        if updated.complete:
            updated = updated.evolve(completed_at=now)
        self._store.replace(K_CLOSEOUT, session.reservation_id, updated)
        self._audit.emit(
            actor=actor.id,
            action=f"poc.closeout.{step.value}",
            subject_type="poc_session",
            subject_id=session.reservation_id,
            tenant=session.tenant,
            correlation_id=session.correlation_id,
            details={
                "detail": detail[:200],
                "refs": list(entry.refs),
                "complete": updated.complete,
            },
        )
        return updated

    def _refuse(
        self,
        session: PocSession,
        actor: Principal,
        step: CloseoutStep,
        code: str,
        message: str,
        **details: Any,
    ) -> CloseoutIncompleteError:
        self._audit.emit(
            actor=actor.id,
            action=f"poc.closeout.{step.value}",
            subject_type="poc_session",
            subject_id=session.reservation_id,
            tenant=session.tenant,
            correlation_id=session.correlation_id,
            outcome=AuditOutcome.DENIED,
            details={"reason_code": code, **{k: str(v) for k, v in details.items()}},
        )
        return CloseoutIncompleteError(message, code=code, details=details)

    def _require_revoked(self, session: PocSession, actor: Principal, step: CloseoutStep) -> None:
        record = self._record(session)
        if record.entry(CloseoutStep.VENDOR_ACCESS_REVOKED) is None:
            raise self._refuse(
                session,
                actor,
                step,
                "vendor_access_not_revoked",
                "vendor access must be revoked before this step",
            )
        live = [
            g.id
            for g in self._vendor.grants_for(session.reservation_id, tenant=session.tenant)
            if g.status in (VendorGrantStatus.REQUESTED, VendorGrantStatus.ACTIVE)
        ]
        if live:
            raise self._refuse(
                session,
                actor,
                step,
                "vendor_access_not_revoked",
                "a vendor grant is live again",
                grants=",".join(live),
            )

    # -- steps ---------------------------------------------------------------------

    def revoke_vendor_access(
        self, reservation_id: str, *, actor: Principal, reason: str = "closeout"
    ) -> CloseoutRecord:
        """Revoke every vendor grant of the reservation and record it."""
        with self._lock:
            session = self._sessions.get(reservation_id, tenant=actor.tenant)
            revoked = self._vendor.revoke_all(reservation_id, actor=actor, reason=reason)
            remaining = [
                g.id
                for g in self._vendor.grants_for(reservation_id, tenant=actor.tenant)
                if g.status in (VendorGrantStatus.REQUESTED, VendorGrantStatus.ACTIVE)
            ]
            if remaining:  # pragma: no cover - revoke_all ends every live grant
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.VENDOR_ACCESS_REVOKED,
                    "vendor_access_not_revoked",
                    "a vendor grant is still live",
                )
            total = len(self._vendor.grants_for(reservation_id, tenant=actor.tenant))
            return self._add(
                session,
                actor,
                CloseoutStep.VENDOR_ACCESS_REVOKED,
                detail=f"{total} vendor grant(s) ended, {len(revoked)} revoked now",
                refs=[g.id for g in self._vendor.grants_for(reservation_id, tenant=actor.tenant)],
            )

    def record_evidence_retained(
        self, reservation_id: str, runs: Sequence[RunRecord], *, actor: Principal
    ) -> CloseoutRecord:
        """Confirm every run of the session is closed with a verified evidence package."""
        with self._lock:
            session = self._sessions.get(reservation_id, tenant=actor.tenant)
            by_id = {r.id: r for r in runs}
            problems = []
            for entry in session.runs:
                run = by_id.get(entry.run_id)
                if run is None:
                    problems.append(f"{entry.run_id} (not supplied)")
                elif (
                    not run.is_closed
                    or run.result is None
                    or not run.result.package_verified
                    or run.result.package_dir is None
                ):
                    problems.append(f"{entry.run_id} (no verified evidence package)")
            if problems:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.EVIDENCE_RETAINED,
                    "evidence_not_retained",
                    "evidence is not retained for: " + ", ".join(problems),
                    runs=",".join(problems),
                )
            return self._add(
                session,
                actor,
                CloseoutStep.EVIDENCE_RETAINED,
                detail=f"{len(session.runs)} run(s) with verified evidence packages",
                refs=[r.run_id for r in session.runs],
            )

    def record_restore(
        self, reservation_id: str, restores: Sequence[RestoreReceipt], *, actor: Principal
    ) -> CloseoutRecord:
        """Record the DUT and target restore. Every charter DUT and target needs a receipt;
        a DUT's restored policy hash must equal the charter's baseline hash when it pins one."""
        with self._lock:
            session = self._sessions.get(reservation_id, tenant=actor.tenant)
            self._require_revoked(session, actor, CloseoutStep.DUT_RESTORED)
            charter = self._charters.approved_charter_for_reservation(reservation_id).charter
            duts = set(charter.scope.dut_nodes)
            needed = duts | set(charter.scope.target_nodes)
            by_node = {r.node: r for r in restores}
            problems = []
            for node in sorted(needed):
                item = by_node.get(node)
                if item is None or not item.receipt_ids:
                    problems.append(f"{node} (no restore receipt)")
                elif (
                    node in duts
                    and charter.product.policy_hash is not None
                    and item.restored_policy_hash != charter.product.policy_hash
                ):
                    problems.append(f"{node} (restored policy differs from the baseline)")
            if problems:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.DUT_RESTORED,
                    "dut_not_restored",
                    "restore is not proven for: " + ", ".join(problems),
                    nodes=",".join(problems),
                )
            return self._add(
                session,
                actor,
                CloseoutStep.DUT_RESTORED,
                detail=f"{len(needed)} node(s) restored",
                refs=[rid for r in restores for rid in r.receipt_ids],
            )

    def record_secret_removal(
        self, reservation_id: str, removed: Sequence[SecretRef], *, actor: Principal
    ) -> CloseoutRecord:
        """Record removal of temporary secrets; every reference the charter agreed to remove
        must be covered."""
        with self._lock:
            session = self._sessions.get(reservation_id, tenant=actor.tenant)
            self._require_revoked(session, actor, CloseoutStep.SECRETS_REMOVED)
            charter = self._charters.approved_charter_for_reservation(reservation_id).charter
            agreed = {r.ref for r in charter.data_handling.temporary_secret_refs}
            done = {r.ref for r in removed}
            missing = sorted(agreed - done)
            if missing:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.SECRETS_REMOVED,
                    "secrets_not_removed",
                    "temporary secrets not removed: " + ", ".join(missing),
                    refs=",".join(missing),
                )
            return self._add(
                session,
                actor,
                CloseoutStep.SECRETS_REMOVED,
                detail=f"{len(done)} temporary secret reference(s) removed",
                refs=sorted(done),
            )

    def record_licence_removal(
        self, reservation_id: str, removed: Sequence[str], *, actor: Principal
    ) -> CloseoutRecord:
        """Record removal of temporary licences; every licence the charter agreed to remove
        must be covered."""
        with self._lock:
            session = self._sessions.get(reservation_id, tenant=actor.tenant)
            self._require_revoked(session, actor, CloseoutStep.LICENCES_REMOVED)
            charter = self._charters.approved_charter_for_reservation(reservation_id).charter
            missing = sorted(set(charter.data_handling.temporary_licences) - set(removed))
            if missing:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.LICENCES_REMOVED,
                    "licences_not_removed",
                    "temporary licences not removed: " + ", ".join(missing),
                    licences=",".join(missing),
                )
            return self._add(
                session,
                actor,
                CloseoutStep.LICENCES_REMOVED,
                detail=f"{len(set(removed))} temporary licence(s) removed",
                refs=sorted(set(removed)),
            )

    def record_release(
        self, reservation_id: str, teardown: TeardownResult, *, actor: Principal
    ) -> CloseoutRecord:
        """Record that the range was torn down and the reservation released. Refused while
        any other step is open, or if the teardown did not archive the range and release
        the reservation."""
        with self._lock:
            session = self._sessions.get(reservation_id, tenant=actor.tenant)
            record = self._record(session)
            open_steps = [
                s.value
                for s in CloseoutStep
                if s is not CloseoutStep.RANGE_RELEASED and record.entry(s) is None
            ]
            if open_steps:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.RANGE_RELEASED,
                    "closeout_steps_open",
                    "the range cannot be released with open closeout steps: "
                    + ", ".join(open_steps),
                    open_items=",".join(open_steps),
                )
            if session.range_id is None or teardown.range.id != session.range_id:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.RANGE_RELEASED,
                    "teardown_not_this_session",
                    "the teardown is not of this session's range",
                    range_id=teardown.range.id,
                )
            if getattr(teardown.range, "reservation_id", reservation_id) != reservation_id:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.RANGE_RELEASED,
                    "teardown_not_this_session",
                    "the teardown is of another reservation",
                )
            self._require_revoked(session, actor, CloseoutStep.RANGE_RELEASED)
            if not teardown.reservation_released or teardown.state is not RangeState.ARCHIVED:
                raise self._refuse(
                    session,
                    actor,
                    CloseoutStep.RANGE_RELEASED,
                    "range_not_released",
                    "the teardown did not archive the range and release the reservation",
                )
            return self._add(
                session,
                actor,
                CloseoutStep.RANGE_RELEASED,
                detail="range archived and reservation released",
                refs=[teardown.range.id],
            )


__all__ = ["K_CLOSEOUT", "CloseoutService", "RestoreReceipt"]
