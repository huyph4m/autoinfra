"""Long-running operations as explicit job resources (task T16).

**Decision.** Provisioning, range reset, teardown and run start can take minutes (a run
sleeps through its phase durations on a real clock), so a request thread never waits for them.
The route authorises and validates synchronously, records a :class:`JobRecord`, hands the work
to a background executor and answers ``202 Accepted`` with the job resource and a ``Location``
header. The client polls ``GET /api/v1/jobs/{id}``: ``queued`` -> ``running`` ->
``succeeded`` (with ``result``) or ``failed`` (with a problem-shaped ``error``).

Properties:

* **Tenant scoped.** A job of another tenant is a 404, and reading one needs the policy action
  recorded on it (``range.view`` for range jobs, ``run.view`` for run jobs) against its
  reservation.
* **Idempotent.** A second request for the same operation on the same subject while one is
  queued or running returns that job; the domain services are re-entrant on top of that.
* **Honest on restart.** Jobs that were queued or running when the process died are marked
  ``failed`` with code ``interrupted`` at start-up (the work may have been partly done; the
  domain operations are idempotent, so the client simply asks again).
* **Stop is never queued.** Emergency stop and the other short operations run on the request
  thread, so a stop cannot wait behind a long job.

The ``inline`` executor (settings, tests only) runs the work on the calling thread.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import Executor, ThreadPoolExecutor
from typing import Any

from cyberrange.api.errors import problem, problem_body
from cyberrange.api.store import ApiStore, JobRecord, JobStatus
from cyberrange.domain import Clock, CyberRangeError, IdFactory, IdPrefix, Principal

LOG = logging.getLogger("cyberrange.api.jobs")

JobWork = Callable[[], dict[str, Any]]


class InlineExecutor(Executor):
    """Runs submitted work immediately on the calling thread (tests only)."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Any:  # type: ignore[override]
        from concurrent.futures import Future

        future: Future[Any] = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            future.set_exception(exc)
        return future


class JobRunner:
    """Creates job records and runs their work on an executor."""

    def __init__(self, *, store: ApiStore, clock: Clock, ids: IdFactory, executor: Executor):
        self._store = store
        self._clock = clock
        self._ids = ids
        self._executor = executor
        self._lock = threading.Lock()

    def submit(
        self,
        principal: Principal,
        *,
        kind: str,
        subject_type: str,
        subject_id: str,
        reservation_id: str | None,
        view_action: str,
        work: JobWork,
    ) -> JobRecord:
        """Queue ``work`` (or return the active job for the same ``kind`` and subject)."""
        with self._lock:
            active = self._store.find_active_job(principal.tenant, kind, subject_id)
            if active is not None:
                return active
            now = self._clock.now()
            job = JobRecord(
                id=self._ids.new_id(IdPrefix.OPERATION),
                tenant=principal.tenant,
                requested_by=principal.id,
                kind=kind,
                subject_type=subject_type,
                subject_id=subject_id,
                reservation_id=reservation_id,
                view_action=view_action,
                status=JobStatus.QUEUED,
                created_at=now,
                updated_at=now,
            )
            self._store.put_job(job)
        self._executor.submit(self._run, job.id, work)
        return self._store.get_job(job.id) or job

    def get(self, job_id: str) -> JobRecord | None:
        return self._store.get_job(job_id)

    def recover_interrupted(self) -> int:
        """Mark jobs left queued or running by a previous process as failed."""
        stale = self._store.active_jobs()
        for job in stale:
            self._finish(
                job,
                JobStatus.FAILED,
                error=problem(
                    409,
                    "interrupted",
                    "the process stopped while this operation was running; the operation is "
                    "idempotent, so request it again",
                ),
            )
        return len(stale)

    def shutdown(self) -> None:
        if isinstance(self._executor, ThreadPoolExecutor):
            self._executor.shutdown(wait=True, cancel_futures=True)

    # ------------------------------------------------------------------ internals

    def _finish(
        self,
        job: JobRecord,
        status: JobStatus,
        *,
        result: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        self._store.update_job(
            job.model_copy(
                update={
                    "status": status,
                    "updated_at": self._clock.now(),
                    "result": result,
                    "error": error,
                }
            )
        )

    def _run(self, job_id: str, work: JobWork) -> None:
        job = self._store.get_job(job_id)
        if job is None or job.status is not JobStatus.QUEUED:
            return
        running = job.model_copy(
            update={"status": JobStatus.RUNNING, "updated_at": self._clock.now()}
        )
        self._store.update_job(running)
        try:
            result = work()
        except CyberRangeError as exc:
            self._finish(running, JobStatus.FAILED, error=problem_body(exc)[1])
        except Exception:
            LOG.exception("job %s failed unexpectedly", job_id)
            self._finish(
                running,
                JobStatus.FAILED,
                error=problem(500, "internal_error", "the operation failed with an internal error"),
            )
        else:
            self._finish(running, JobStatus.SUCCEEDED, result=result)
