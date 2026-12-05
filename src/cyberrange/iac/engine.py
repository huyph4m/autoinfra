"""The :class:`IacEngine` protocol and the data an engine run takes and returns.

An engine realises one node from its digest-pinned definition files: ``plan`` says what
would change, ``apply`` makes it so, ``destroy`` removes what the node's own state records
and nothing else. Engines never see the platform: they get a private working directory with
the definition's files, the rendered inputs, the node's recorded state and - for live
engines only - a per-run environment holding the connection's credential.

Failures are :class:`~cyberrange.iac.errors.EngineFailure` (or its time-out and cancel
subclasses) carrying the ``partial`` outcome, i.e. the state that exists after the failure,
so the runner can keep it and report truthfully.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.iac.model import IacOperation, StateKey


class CancelToken:
    """Cooperative cancellation: ``cancel()`` asks a running engine to stop."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()


@dataclass(frozen=True)
class EngineResource:
    """One resource an engine reports as existing. ``attributes`` stay inside the state
    (they may be sensitive); receipts show ``id``, ``kind`` and ``name`` only."""

    id: str
    kind: str
    name: str
    attributes: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class EngineOutcome:
    """What exists for the node after a run. ``state is None`` means nothing is left."""

    state: bytes | None = field(repr=False)
    resources: tuple[EngineResource, ...] = ()
    outputs: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PlannedChange:
    action: str
    """``create``, ``update``, ``delete`` or ``keep``."""
    kind: str
    name: str
    attributes: Mapping[str, Any] = field(default_factory=dict)
    """Non-secret facts the engine's plan states about the object (``vlan``, ``plane``,
    ``uplink``, ``destination``...), for the plan-time checks of a provider adapter. Engines
    list only a short allow-list of scalar attributes here, never state or credentials."""


@dataclass(frozen=True)
class ConnectionInfo:
    """The non-secret facts of the connection a live run uses."""

    connection_id: str
    connection_type: str
    endpoint: str | None
    settings: Mapping[str, str | int | bool]
    tls_verify: bool


@dataclass(frozen=True)
class EngineJob:
    """One engine run. ``environment`` is secret material: it is excluded from ``repr`` and
    never logged, and only a live engine passes it to its worker process."""

    operation: IacOperation
    key: StateKey
    idempotency_key: str
    engine: str
    workdir: Path
    entry_point: str
    variables: Mapping[str, Any]
    expected_outputs: tuple[str, ...]
    state: bytes | None = field(repr=False)
    timeout_seconds: float
    on_line: Callable[[str], None]
    cancel: CancelToken
    environment: Mapping[str, str] = field(default_factory=dict, repr=False)
    connection: ConnectionInfo | None = None
    secrets: tuple[str, ...] = field(default=(), repr=False)
    """Values to redact from anything the engine prints."""


@runtime_checkable
class IacEngine(Protocol):
    name: str
    live: bool
    """True for engines that run a real binary against real infrastructure."""
    connection_types: frozenset[str]
    """The connection types the engine may be given (anything else is refused)."""

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]: ...

    def apply(self, job: EngineJob) -> EngineOutcome: ...

    def destroy(self, job: EngineJob) -> EngineOutcome: ...

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        """The resources a recorded state says exist (without attributes)."""
        ...

    def environment_for(self, connection: ConnectionInfo, credential: str | None) -> dict[str, str]:
        """The environment variables the worker process needs to reach the connection
        (the credential goes only here, or in a file the engine writes into its workdir)."""
        ...


@dataclass(frozen=True)
class LiveGate:
    """The owner's explicit allowance for live runs: the connection IDs a live engine may
    use. Without a gate no live engine is ever started; a connection not listed is refused."""

    allowed_connections: frozenset[str]


REDACTED = "[redacted]"


def redact(line: str, secrets: tuple[str, ...]) -> str:
    """``line`` with every secret value replaced. Longest values first, so a secret that
    contains another is replaced whole."""
    out = line
    for value in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(value, REDACTED)
    return out
