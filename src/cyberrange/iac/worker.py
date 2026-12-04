"""The isolated worker process of the live engines (decision D7, safety invariants 12 and 13).

A live engine never runs inside the platform process. :func:`run_worker` starts the pinned
binary as a separate process and gives it only what it needs:

* its **own session and process group** (``start_new_session``), so a time-out or cancel kills
  the binary and everything it spawned;
* a **scrubbed environment**: nothing is inherited from the platform (no platform tokens, no
  proxy settings, no ``PYTHON*``), only ``PATH``, ``HOME`` and ``TMPDIR`` inside the working
  directory, the engine's fixed variables and the per-run connection variables (where the
  credential lives);
* no stdin, no shell (``argv`` is a list of fixed strings and paths inside the working directory
  - never a credential, never user text), the working directory as ``cwd``;
* output read line by line, **redacted** (every secret value replaced) and size-bounded before
  it reaches anyone.

What this does **not** do: it does not sandbox the file system or the network. Confine the worker
host as described in ``docs/runbooks/iac.md`` (network egress allow-list to the connection and the
provider mirror, unprivileged user, read-only binaries).
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from cyberrange.iac.engine import CancelToken, redact

MAX_LINE_BYTES = 4096
MAX_STREAM_BYTES = 4 * 1024 * 1024
MAX_CAPTURE_BYTES = 2 * 1024 * 1024
_POLL_SECONDS = 0.05
_KILL_GRACE_SECONDS = 3.0


@dataclass
class WorkerResult:
    returncode: int | None
    timed_out: bool = False
    cancelled: bool = False
    output: str = field(default="", repr=False)
    """Captured stdout when ``capture`` was requested (never streamed or logged)."""


def worker_environment(workdir: Path, path: str, extra: Mapping[str, str]) -> dict[str, str]:
    """The complete environment of a worker: nothing is inherited."""
    env = {
        "PATH": path,
        "HOME": str(workdir / "home"),
        "TMPDIR": str(workdir / "tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "NO_COLOR": "1",
        "CHECKPOINT_DISABLE": "1",
    }
    env.update(extra)
    return env


def _kill_group(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def run_worker(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_seconds: float,
    cancel: CancelToken,
    on_line: Callable[[str], None],
    secrets: tuple[str, ...] = (),
    capture: bool = False,
) -> WorkerResult:
    """Run ``argv`` in an isolated process and wait for it (or the deadline, or a cancel)."""
    for part in (cwd / "home", cwd / "tmp"):
        part.mkdir(mode=0o700, parents=True, exist_ok=True)
    proc = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if not capture else subprocess.PIPE,
        start_new_session=True,
        close_fds=True,
        shell=False,
    )
    captured: list[bytes] = []

    def pump() -> None:
        assert proc.stdout is not None
        total = 0
        for raw in iter(proc.stdout.readline, b""):
            if capture:
                if sum(len(c) for c in captured) < MAX_CAPTURE_BYTES:
                    captured.append(raw)
                continue
            total += len(raw)
            if total > MAX_STREAM_BYTES:
                continue  # keep draining so the process never blocks on a full pipe
            text = raw[:MAX_LINE_BYTES].decode("utf-8", errors="replace").rstrip("\r\n")
            on_line(redact(text, secrets))

    def drain_stderr() -> None:
        if proc.stderr is None:
            return
        for raw in iter(proc.stderr.readline, b""):
            text = raw[:MAX_LINE_BYTES].decode("utf-8", errors="replace").rstrip("\r\n")
            on_line(redact(text, secrets))

    threads = [threading.Thread(target=pump, name="iac-worker-out", daemon=True)]
    if capture:
        threads.append(threading.Thread(target=drain_stderr, name="iac-worker-err", daemon=True))
    for thread in threads:
        thread.start()

    result = WorkerResult(returncode=None)
    elapsed = 0.0
    try:
        while True:
            try:
                result.returncode = proc.wait(timeout=_POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                elapsed += _POLL_SECONDS
            if cancel.cancelled:
                result.cancelled = True
            elif elapsed >= timeout_seconds:
                result.timed_out = True
            else:
                continue
            _kill_group(proc.pid, signal.SIGTERM)
            grace = 0.0
            while grace < _KILL_GRACE_SECONDS:
                try:
                    result.returncode = proc.wait(timeout=_POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    grace += _POLL_SECONDS
            else:
                _kill_group(proc.pid, signal.SIGKILL)
                result.returncode = proc.wait()
            break
    finally:
        _kill_group(proc.pid, signal.SIGKILL)  # anything the binary left behind
        for thread in threads:
            thread.join(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()
    if capture:
        result.output = b"".join(captured).decode("utf-8", errors="replace")
    return result
