"""Versioned scorecard report history with reviewer-controlled release (plan §9).

A :class:`Scorecard` is computed facts; a :class:`ScorecardReport` is a *released* view of
one. Drafts accumulate as versions; only an explicit :meth:`ReportHistory.release` by a
reviewer makes a version ``released`` and supersedes the previously released one. Nothing is
released automatically, so an incomplete or contaminated scorecard is never published as a
result by default.
"""

from __future__ import annotations

import threading
from enum import StrEnum
from typing import Annotated

from pydantic import PositiveInt, StringConstraints

from cyberrange.domain import (
    Clock,
    ConflictError,
    ContentHash,
    DomainModel,
    IdFactory,
    IdPrefix,
    Name,
    NotFoundError,
    Text,
    UtcDatetime,
)
from cyberrange.evidence.scorecard import Scorecard

ReportId = Annotated[str, StringConstraints(pattern=r"^rpt_[A-Za-z0-9]{1,64}$")]


class ReportStatus(StrEnum):
    DRAFT = "draft"
    RELEASED = "released"
    SUPERSEDED = "superseded"


class ScorecardReport(DomainModel):
    """One version of a run's scorecard report."""

    id: ReportId
    run_id: Name
    version: PositiveInt
    status: ReportStatus
    scorecard_hash: ContentHash
    scorecard: Scorecard
    created_at: UtcDatetime
    reviewer: Name | None = None
    released_at: UtcDatetime | None = None
    notes: Text = ""
    supersedes: ReportId | None = None


class ReportHistory:
    """In-memory, append-only report versions per run; thread-safe.

    Versions never change once released: ``release`` writes a *new* released version rather
    than mutating a draft, and the previously released version is marked ``superseded``.
    """

    def __init__(self, *, clock: Clock, ids: IdFactory) -> None:
        self._clock = clock
        self._ids = ids
        self._by_run: dict[str, list[ScorecardReport]] = {}
        self._by_id: dict[str, ScorecardReport] = {}
        self._lock = threading.RLock()

    def add_draft(self, scorecard: Scorecard, *, notes: str = "") -> ScorecardReport:
        """Record a new draft version of ``scorecard`` for its run."""
        with self._lock:
            versions = self._by_run.setdefault(scorecard.run_id, [])
            report = ScorecardReport.parse(
                {
                    "id": self._ids.new_id(IdPrefix.REPORT),
                    "run_id": scorecard.run_id,
                    "version": len(versions) + 1,
                    "status": ReportStatus.DRAFT,
                    "scorecard_hash": scorecard.compute_hash(),
                    "scorecard": scorecard,
                    "created_at": self._clock.now(),
                    "notes": notes,
                }
            )
            versions.append(report)
            self._by_id[report.id] = report
            return report

    def release(self, report_id: str, *, reviewer: str) -> ScorecardReport:
        """Mark a draft version released by ``reviewer``; supersede the prior released one."""
        with self._lock:
            report = self._by_id.get(report_id)
            if report is None:
                raise NotFoundError(
                    "report not found", code="report_not_found", details={"report_id": report_id}
                )
            if report.status is not ReportStatus.DRAFT:
                raise ConflictError(
                    "only a draft report can be released; a released version is immutable",
                    code="report_not_draft",
                    details={"report_id": report_id, "status": report.status.value},
                )
            prior = self._latest_released(report.run_id)
            supersedes = prior.id if prior is not None else None
            released = report.evolve(
                status=ReportStatus.RELEASED,
                reviewer=reviewer,
                released_at=self._clock.now(),
                supersedes=supersedes,
            )
            self._replace(released)
            if prior is not None:
                self._replace(prior.evolve(status=ReportStatus.SUPERSEDED))
            return released

    def get(self, report_id: str) -> ScorecardReport:
        with self._lock:
            report = self._by_id.get(report_id)
        if report is None:
            raise NotFoundError(
                "report not found", code="report_not_found", details={"report_id": report_id}
            )
        return report

    def versions(self, run_id: str) -> tuple[ScorecardReport, ...]:
        with self._lock:
            return tuple(self._by_run.get(run_id, ()))

    def latest_released(self, run_id: str) -> ScorecardReport | None:
        with self._lock:
            return self._latest_released(run_id)

    def _latest_released(self, run_id: str) -> ScorecardReport | None:
        released = [r for r in self._by_run.get(run_id, ()) if r.status is ReportStatus.RELEASED]
        return released[-1] if released else None

    def _replace(self, report: ScorecardReport) -> None:
        versions = self._by_run[report.run_id]
        for index, existing in enumerate(versions):
            if existing.id == report.id:
                versions[index] = report
                break
        self._by_id[report.id] = report
