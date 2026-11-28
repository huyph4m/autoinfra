"""Versioned report history with reviewer-controlled release."""

from __future__ import annotations

import pytest

from cyberrange.domain import ConflictError, FixedClock, NotFoundError, SequentialIdFactory
from cyberrange.evidence import (
    ReportHistory,
    ReportStatus,
    build_scorecard,
    qualify,
)

from .conftest import two_phases


def _scorecard(run_id: str = "run_000001") -> object:
    qualification = qualify(phases=two_phases(), required=(), observed=(), max_drift_seconds=1.0)
    return build_scorecard(
        run_id=run_id,
        correlation_id="cor_000001",
        tenant="tenant-a",
        qualification=qualification,
        phases=two_phases(),
        clock=FixedClock(),
        ids=SequentialIdFactory(),
    )


def _history() -> ReportHistory:
    return ReportHistory(clock=FixedClock(), ids=SequentialIdFactory())


def test_draft_is_not_released_until_a_reviewer_releases_it() -> None:
    history = _history()
    draft = history.add_draft(_scorecard(), notes="first cut")
    assert draft.status is ReportStatus.DRAFT
    assert draft.version == 1
    assert history.latest_released("run_000001") is None

    released = history.release(draft.id, reviewer="eva")
    assert released.status is ReportStatus.RELEASED
    assert released.reviewer == "eva"
    assert released.released_at is not None
    assert history.latest_released("run_000001").id == released.id


def test_releasing_a_new_version_supersedes_the_prior_release() -> None:
    history = _history()
    v1 = history.release(history.add_draft(_scorecard()).id, reviewer="eva")
    v2_draft = history.add_draft(_scorecard())
    assert v2_draft.version == 2
    v2 = history.release(v2_draft.id, reviewer="eva")
    assert v2.supersedes == v1.id
    assert history.get(v1.id).status is ReportStatus.SUPERSEDED
    assert history.latest_released("run_000001").id == v2.id


def test_scorecard_hash_is_bound_to_the_report() -> None:
    history = _history()
    scorecard = _scorecard()
    report = history.add_draft(scorecard)
    assert report.scorecard_hash == scorecard.compute_hash()


def test_release_of_unknown_report_is_rejected() -> None:
    history = _history()
    with pytest.raises(NotFoundError) as excinfo:
        history.release("rpt_deadbeef", reviewer="eva")
    assert excinfo.value.code == "report_not_found"


def test_versions_are_scoped_per_run() -> None:
    history = _history()
    history.add_draft(_scorecard("run_000001"))
    history.add_draft(_scorecard("run_000002"))
    assert len(history.versions("run_000001")) == 1
    assert len(history.versions("run_000002")) == 1


def test_re_releasing_a_released_report_is_refused_and_changes_nothing() -> None:
    history = _history()
    released = history.release(history.add_draft(_scorecard()).id, reviewer="eva")
    with pytest.raises(ConflictError) as excinfo:
        history.release(released.id, reviewer="mallory")
    assert excinfo.value.code == "report_not_draft"
    assert history.get(released.id) == released
    assert history.latest_released("run_000001").id == released.id


def test_a_superseded_report_cannot_be_released_again() -> None:
    history = _history()
    v1 = history.release(history.add_draft(_scorecard()).id, reviewer="eva")
    v2 = history.release(history.add_draft(_scorecard()).id, reviewer="eva")
    with pytest.raises(ConflictError):
        history.release(v1.id, reviewer="eva")
    assert history.latest_released("run_000001").id == v2.id
