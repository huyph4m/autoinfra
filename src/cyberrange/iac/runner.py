"""The IaC runner: realises a node from its approved, digest-pinned definition.

:class:`IacRunner` is the engine-neutral core. For one apply or destroy of one node of one
instance it

1. checks the idempotency record (a repeated key returns the existing operation, invariant 4);
2. for a destroy with no recorded state, reports a no-op and touches nothing;
3. **verifies the definition before any side effect** (invariant 11): it must resolve to
   ``approved`` (a destroy also accepts ``deprecated``, so a retired version never strands an
   instance), the package files must hash to the recorded digest, the approver must differ from
   the author and the plan's engine and entry point must be the definition's own. Anything else
   is refused with a stable code and nothing is created;
4. refuses an engine that is not configured (no fallback to another engine, invariant 2), and
   for a **live** engine requires an explicit :class:`~cyberrange.iac.engine.LiveGate` plus a
   connection that is of an allowed type and on the gate's list;
5. writes the files into a private working directory, **re-hashes them from disk immediately
   before the engine starts**, renders the inputs, restores the node's recorded state and runs
   plan then apply (or destroy from that state only);
6. stores the new state (secret material, per tenant/instance/node), the receipt and an audit
   event, redacts everything the engine prints, and removes the working directory in every
   case.

A time-out or cancellation of an apply is compensated: whatever the partial state says exists
is destroyed from that state, and the receipt says whether that worked. Every failure keeps
the partial state, so the receipt's ``existing`` list is the truth.

Credentials are resolved from the connection only for the engine that needs them and handed to
it as an environment; they never enter a receipt, a log line (redacted), an event or an error.
"""

from __future__ import annotations

import shutil
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Protocol

from cyberrange.adapters import ProbeTarget
from cyberrange.catalog import DefinitionStore, ScopedLookup
from cyberrange.catalog.errors import DefinitionIntegrityError
from cyberrange.catalog.package import DefinitionPackage
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    CyberRangeError,
    DefinitionResolutionStatus,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    NodeDefinitionPin,
    canonical_hash,
    hash_bytes,
)
from cyberrange.iac.engine import (
    CancelToken,
    ConnectionInfo,
    EngineJob,
    EngineOutcome,
    EngineResource,
    IacEngine,
    LiveGate,
    redact,
)
from cyberrange.iac.errors import (
    DefinitionRefusedError,
    EngineCancelled,
    EngineFailure,
    EngineTimeout,
    EngineUnavailableError,
    IacCapacityError,
    IacConnectionError,
    IacError,
)
from cyberrange.iac.model import (
    IacErrorInfo,
    IacOperation,
    IacReceipt,
    IacStatus,
    ResourceView,
    RunRequest,
    StateKey,
)
from cyberrange.iac.state import InMemoryStateStore, StateStore

COMPENSATION_TIMEOUT_SECONDS = 600
DEFAULT_MAX_CONCURRENT = 4


# ------------------------------------------------------------------ definition source


class VerifiedDefinition:
    """A definition whose status, files and approval were checked just now."""

    def __init__(self, package: DefinitionPackage, status: DefinitionResolutionStatus) -> None:
        self.package = package
        self.status = status


class PackageSource(Protocol):
    def load(
        self,
        pin: NodeDefinitionPin,
        *,
        tenant: str,
        identity: str | None,
        allow_deprecated: bool,
    ) -> VerifiedDefinition:
        """The verified package for ``pin`` or :class:`DefinitionRefusedError`."""
        ...


_REFUSAL_CODES = {
    DefinitionResolutionStatus.UNKNOWN: "definition_unknown",
    DefinitionResolutionStatus.UNAPPROVED: "definition_unapproved",
    DefinitionResolutionStatus.DEPRECATED: "definition_deprecated",
    DefinitionResolutionStatus.DIGEST_MISMATCH: "definition_digest_mismatch",
}


class StorePackageSource:
    """:class:`PackageSource` over a T43 :class:`~cyberrange.catalog.DefinitionStore`.

    Every call re-reads the files through the store (which re-hashes each blob), recomputes
    the package digest and compares it with the recorded one."""

    def __init__(self, store: DefinitionStore) -> None:
        self._store = store

    def load(
        self,
        pin: NodeDefinitionPin,
        *,
        tenant: str,
        identity: str | None,
        allow_deprecated: bool = False,
    ) -> VerifiedDefinition:
        resolution = ScopedLookup(self._store, tenant, identity).resolve(pin)
        status = resolution.status
        usable = status is DefinitionResolutionStatus.APPROVED or (
            allow_deprecated and status is DefinitionResolutionStatus.DEPRECATED
        )
        if not usable:
            raise DefinitionRefusedError(
                "the pinned definition may not run",
                code=_REFUSAL_CODES[status],
                details={"definition": pin.id, "version": pin.version, "status": status.value},
            )
        records = [
            r
            for r in self._store.list()
            if r.definition_id == pin.id
            and r.version == pin.version
            and r.manifest.digest == pin.digest
            and r.visible_to(tenant, identity)
        ]
        if not records:
            raise DefinitionRefusedError(
                "the pinned definition may not run",
                code="definition_unknown",
                details={"definition": pin.id, "version": pin.version},
            )
        record = sorted(records, key=lambda r: r.tenant is None)[0]
        if record.approved_by is None or record.approved_by in {record.author, record.submitted_by}:
            raise DefinitionRefusedError(
                "the definition was not approved by an identity other than its author",
                code="definition_approval_invalid",
                details={"definition": pin.id, "version": pin.version},
            )
        try:
            files = self._store.read_files(record.id)
        except DefinitionIntegrityError as exc:
            raise DefinitionRefusedError(
                "a stored file of the definition no longer matches its digest",
                code="definition_files_changed",
                details={"definition": pin.id, "version": pin.version},
            ) from exc
        package = DefinitionPackage(manifest=record.manifest, files=files)
        if package.digest != record.package_digest or record.manifest.digest != pin.digest:
            raise DefinitionRefusedError(
                "the definition's files do not match its recorded digest",
                code="definition_files_changed",
                details={"definition": pin.id, "version": pin.version},
            )
        return VerifiedDefinition(package, status)


# ------------------------------------------------------------------------- log sink


class LogSink(Protocol):
    def write(self, key: StateKey, operation_id: str, line: str) -> None: ...


class InMemoryLogSink:
    """The step log, already redacted when it gets here."""

    def __init__(self) -> None:
        self._lines: list[tuple[StateKey, str, str]] = []
        self._lock = threading.Lock()

    def write(self, key: StateKey, operation_id: str, line: str) -> None:
        with self._lock:
            self._lines.append((key, operation_id, line))

    def lines(self, key: StateKey | None = None) -> tuple[str, ...]:
        with self._lock:
            return tuple(line for k, _op, line in self._lines if key is None or k == key)


# ------------------------------------------------------------------------- the runner

_MAX_LINE = 2000
_MAX_LINES = 5000


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


def _views(resources: Iterable[EngineResource]) -> tuple[ResourceView, ...]:
    return tuple(
        ResourceView(id=r.id, kind=r.kind, name=r.name)
        for r in sorted(resources, key=lambda r: (r.id, r.name))
    )


class IacRunner:
    def __init__(
        self,
        *,
        source: PackageSource,
        engines: Mapping[str, IacEngine],
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        states: StateStore | None = None,
        logs: LogSink | None = None,
        live_gate: LiveGate | None = None,
        workdir_root: str | Path | None = None,
        max_concurrent: int = DEFAULT_MAX_CONCURRENT,
    ) -> None:
        if max_concurrent < 1:
            raise IacError("max_concurrent must be at least 1", code="invalid_configuration")
        self._source = source
        self._engines = dict(engines)
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self.states: StateStore = states if states is not None else InMemoryStateStore()
        self.logs: LogSink = logs if logs is not None else InMemoryLogSink()
        self._gate = live_gate
        self._root = Path(workdir_root) if workdir_root is not None else None
        self._slots = threading.BoundedSemaphore(max_concurrent)
        self._locks: dict[StateKey, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    # -- public ----------------------------------------------------------------------

    def apply(
        self,
        request: RunRequest,
        *,
        connection: ProbeTarget | None = None,
        cancel: CancelToken | None = None,
    ) -> IacReceipt:
        return self._run(IacOperation.APPLY, request, connection, cancel or CancelToken())

    def destroy(
        self,
        request: RunRequest,
        *,
        connection: ProbeTarget | None = None,
        cancel: CancelToken | None = None,
    ) -> IacReceipt:
        return self._run(IacOperation.DESTROY, request, connection, cancel or CancelToken())

    def recorded(self, key: StateKey) -> tuple[ResourceView, ...]:
        """What the recorded state of a node says exists (identifiers only, never state)."""
        state = self.states.get(key)
        if state is None:
            return ()
        return _views(self._inspect(key, state))

    # -- internals -------------------------------------------------------------------

    def _lock_for(self, key: StateKey) -> threading.RLock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.RLock())

    def _inspect(self, key: StateKey, state: bytes) -> tuple[EngineResource, ...]:
        for engine in self._engines.values():
            try:
                return engine.inspect(state)
            except IacError:
                continue
        raise IacError("the recorded state is not readable by any engine", code="state_invalid")

    def _refuse(self, request: RunRequest, op: IacOperation, exc: CyberRangeError) -> None:
        self._emit(request, op, "-", AuditOutcome.DENIED, exc.code, ())

    def _run(
        self,
        op: IacOperation,
        request: RunRequest,
        connection: ProbeTarget | None,
        cancel: CancelToken,
    ) -> IacReceipt:
        key = request.key
        binding = request.binding
        request_hash = request.request_hash or canonical_hash(
            {"operation": op.value, "binding": binding.compute_hash()}
        )
        with self._lock_for(key):
            prior = self.states.get_receipt(key, request.idempotency_key)
            if prior is not None:
                if prior.request_hash != request_hash or prior.operation is not op:
                    raise IdempotencyConflictError(
                        "the idempotency key was used for a different request",
                        details={"receipt_id": prior.id},
                    )
                if prior.ok:
                    return prior  # the existing operation; nothing runs again
            started = self._clock.now()
            op_id = self._ids.new_id(IdPrefix.OPERATION)
            state = self.states.get(key)
            if op is IacOperation.DESTROY and state is None:
                receipt = self._receipt(
                    op_id,
                    op,
                    IacStatus.NOOP,
                    request,
                    request_hash,
                    started,
                    compensation="none",
                )
                self.states.put_receipt(receipt)
                self._emit(request, op, op_id, AuditOutcome.SUCCESS, "no_recorded_state", ())
                return receipt
            try:
                verified = self._source.load(
                    binding.definition,
                    tenant=request.tenant,
                    identity=request.identity or request.actor,
                    allow_deprecated=op is IacOperation.DESTROY,
                )
                manifest = verified.package.manifest
                if (
                    manifest.engine.name != binding.engine
                    or manifest.engine.entry_point != binding.entry_point
                ):
                    raise DefinitionRefusedError(
                        "the plan's engine or entry point is not the definition's own",
                        code="definition_binding_mismatch",
                        details={"definition": binding.definition.id},
                    )
                engine = self._engine(binding.engine)
                info, credential = self._connection(engine, connection)
            except CyberRangeError as exc:
                self._refuse(request, op, exc)
                raise
            if not self._slots.acquire(blocking=False):
                raise IacCapacityError(
                    "the runner is at its concurrency limit; retry later", details={"retry": True}
                )
            try:
                return self._execute(
                    op,
                    op_id,
                    request,
                    request_hash,
                    started,
                    verified.package,
                    engine,
                    info,
                    credential,
                    state,
                    cancel,
                )
            finally:
                self._slots.release()

    def _engine(self, name: str) -> IacEngine:
        engine = self._engines.get(name)
        if engine is None:
            raise EngineUnavailableError(
                "no engine of that name is configured",
                details={"engine": name, "configured": sorted(self._engines)},
            )
        if engine.live and self._gate is None:
            raise EngineUnavailableError(
                "a live engine is registered but live runs are not enabled",
                code="live_engine_disabled",
                details={"engine": name},
            )
        return engine

    def _connection(
        self, engine: IacEngine, target: ProbeTarget | None
    ) -> tuple[ConnectionInfo | None, str | None]:
        if target is None:
            if engine.live:
                raise IacConnectionError(
                    "a live engine needs a configured connection", code="connection_required"
                )
            return None, None
        if target.connection_type not in engine.connection_types:
            raise IacConnectionError(
                "the connection type is not one this engine accepts",
                code="connection_type_not_allowed",
                details={"connection_type": target.connection_type},
            )
        if engine.live:
            assert self._gate is not None
            if target.ref.connection_id not in self._gate.allowed_connections:
                raise IacConnectionError(
                    "the connection is not enabled for live runs",
                    code="connection_not_enabled",
                    details={"connection_id": target.ref.connection_id},
                )
        credential: str | None = None
        if target.credential is not None:
            try:
                credential = target.credential()
            except CyberRangeError as exc:
                raise IacConnectionError(
                    "the connection's credential could not be resolved",
                    code="credential_unresolved",
                ) from exc
        info = ConnectionInfo(
            connection_id=target.ref.connection_id,
            connection_type=target.connection_type,
            endpoint=target.endpoint,
            settings=dict(target.settings),
            tls_verify=target.tls_verify,
        )
        return info, credential

    # -- execution -------------------------------------------------------------------

    def _workdir(self, op_id: str) -> Path:
        root = self._root
        if root is None:
            import tempfile

            root = Path(tempfile.gettempdir()) / "cyberrange-iac"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = root / op_id
        path.mkdir(mode=0o700)
        return path

    @staticmethod
    def _materialise(workdir: Path, package: DefinitionPackage) -> dict[str, str]:
        expected: dict[str, str] = {}
        for rel, data in package.iac_files().items():
            target = (workdir / rel).resolve()
            if workdir.resolve() not in target.parents:
                raise DefinitionRefusedError(
                    "a definition file would leave the working directory",
                    code="definition_files_changed",
                )
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(0o600)
            expected[rel] = hash_bytes(data)
        return expected

    @staticmethod
    def _reverify(workdir: Path, expected: Mapping[str, str]) -> None:
        """Re-hash every file from disk right before the engine starts."""
        for rel, digest in expected.items():
            path = workdir / rel
            try:
                actual = hash_bytes(path.read_bytes())
            except OSError as exc:
                raise DefinitionRefusedError(
                    "a definition file changed before the run",
                    code="definition_files_changed",
                ) from exc
            if actual != digest:
                raise DefinitionRefusedError(
                    "a definition file changed before the run", code="definition_files_changed"
                )

    def _execute(
        self,
        op: IacOperation,
        op_id: str,
        request: RunRequest,
        request_hash: str,
        started: Any,
        package: DefinitionPackage,
        engine: IacEngine,
        info: ConnectionInfo | None,
        credential: str | None,
        state: bytes | None,
        cancel: CancelToken,
    ) -> IacReceipt:
        key = request.key
        binding = request.binding
        secrets = (credential,) if credential else ()
        counter = [0]

        def on_line(line: str) -> None:
            if counter[0] >= _MAX_LINES:
                return
            counter[0] += 1
            self.logs.write(key, op_id, redact(line.rstrip("\r\n")[:_MAX_LINE], secrets))

        workdir = self._workdir(op_id)
        try:
            try:
                expected = self._materialise(workdir, package)
                self._reverify(workdir, expected)
            except DefinitionRefusedError as exc:
                self._refuse(request, op, exc)
                raise
            environment = engine.environment_for(info, credential) if info is not None else {}
            job = EngineJob(
                operation=op,
                key=key,
                idempotency_key=request.idempotency_key,
                engine=binding.engine,
                workdir=workdir,
                entry_point=binding.entry_point,
                variables={
                    "parameters": _plain(binding.parameters),
                    "context": _plain(binding.context),
                },
                expected_outputs=tuple(binding.expected_outputs),
                state=state,
                timeout_seconds=float(request.timeout_seconds),
                on_line=on_line,
                cancel=cancel,
                environment=environment,
                connection=info,
                secrets=secrets,
            )
            receipt = self._drive(
                op, op_id, request, request_hash, started, engine, job, counter, workdir
            )
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        self.states.put_receipt(receipt)
        self._emit(
            request,
            op,
            op_id,
            AuditOutcome.SUCCESS if receipt.ok else AuditOutcome.FAILURE,
            receipt.error.code if receipt.error else "ok",
            receipt.existing,
        )
        return receipt

    def _save(self, key: StateKey, outcome: EngineOutcome) -> None:
        if outcome.state is None:
            self.states.delete(key)
        else:
            self.states.put(key, outcome.state)

    def _drive(
        self,
        op: IacOperation,
        op_id: str,
        request: RunRequest,
        request_hash: str,
        started: Any,
        engine: IacEngine,
        job: EngineJob,
        counter: list[int],
        workdir: Path,
    ) -> IacReceipt:
        key = request.key
        before = self.recorded(key) if job.state is not None else ()

        def make(status: IacStatus, **fields: Any) -> IacReceipt:
            return self._receipt(
                op_id, op, status, request, request_hash, started, log_lines=counter[0], **fields
            )

        def failure(exc: CyberRangeError, retryable: bool) -> IacErrorInfo:
            message = redact(exc.message, job.secrets)[:500]
            return IacErrorInfo(code=exc.code, message=message, retryable=retryable)

        try:
            if op is IacOperation.APPLY:
                changes = engine.plan(job)
                job.on_line(f"plan: {len(changes)} change(s)")
                outcome = engine.apply(job)
            else:
                outcome = engine.destroy(job)
        except (EngineTimeout, EngineCancelled) as exc:
            timed_out = isinstance(exc, EngineTimeout)
            status = IacStatus.TIMED_OUT if timed_out else IacStatus.FAILED
            if exc.partial is not None:
                self._save(key, exc.partial)
            current = exc.partial
            existing = _views(current.resources) if current is not None else before
            compensation = "none"
            if op is IacOperation.APPLY and current is not None and current.state is not None:
                compensation, existing = self._compensate(
                    request, engine, job, current, workdir, counter
                )
            return make(
                status,
                existing=existing,
                error=failure(exc, True),
                compensation=compensation,
            )
        except EngineFailure as exc:
            if exc.partial is not None:
                self._save(key, exc.partial)
                existing = _views(exc.partial.resources)
            else:
                existing = before
            return make(IacStatus.FAILED, existing=existing, error=failure(exc, exc.retryable))
        except CyberRangeError as exc:
            return make(IacStatus.FAILED, existing=before, error=failure(exc, False))
        except Exception as exc:  # an engine bug still yields a structured receipt
            error = IacErrorInfo(
                code="engine_internal_error",
                message=f"the engine raised {type(exc).__name__}",
                retryable=False,
            )
            return make(IacStatus.FAILED, existing=before, error=error)

        self._save(key, outcome)
        if op is IacOperation.DESTROY:
            return make(IacStatus.SUCCEEDED, removed=before, existing=())
        missing = sorted(set(job.expected_outputs) - set(outcome.outputs))
        if missing:
            return make(
                IacStatus.FAILED,
                existing=_views(outcome.resources),
                error=IacErrorInfo(
                    code="declared_output_missing",
                    message="the engine did not produce every declared output: "
                    + ", ".join(missing),
                    retryable=False,
                ),
            )
        return make(
            IacStatus.SUCCEEDED,
            existing=_views(outcome.resources),
            outputs={n: outcome.outputs[n] for n in sorted(job.expected_outputs)},
        )

    def _compensate(
        self,
        request: RunRequest,
        engine: IacEngine,
        job: EngineJob,
        partial: EngineOutcome,
        workdir: Path,
        counter: list[int],
    ) -> tuple[str, tuple[ResourceView, ...]]:
        """Destroy what the partial state says exists, from that state only."""
        key = request.key
        job.on_line("compensating: destroying what the interrupted run created")
        undo = EngineJob(
            operation=IacOperation.DESTROY,
            key=key,
            idempotency_key=request.idempotency_key,
            engine=job.engine,
            workdir=workdir,
            entry_point=job.entry_point,
            variables=job.variables,
            expected_outputs=(),
            state=partial.state,
            timeout_seconds=float(min(job.timeout_seconds, COMPENSATION_TIMEOUT_SECONDS)),
            on_line=job.on_line,
            cancel=CancelToken(),
            environment=job.environment,
            connection=job.connection,
            secrets=job.secrets,
        )
        try:
            self._reverify_present(workdir)
            result = engine.destroy(undo)
        except EngineFailure as exc:
            if exc.partial is not None:
                self._save(key, exc.partial)
                return "failed", _views(exc.partial.resources)
            return "failed", _views(partial.resources)
        except Exception:
            return "failed", _views(partial.resources)
        self._save(key, result)
        return "destroyed", ()

    @staticmethod
    def _reverify_present(workdir: Path) -> None:
        if not workdir.is_dir():
            raise IacError("the working directory is gone", code="workdir_missing")

    # -- records ---------------------------------------------------------------------

    def _receipt(
        self,
        op_id: str,
        op: IacOperation,
        status: IacStatus,
        request: RunRequest,
        request_hash: str,
        started: Any,
        *,
        existing: tuple[ResourceView, ...] = (),
        removed: tuple[ResourceView, ...] = (),
        outputs: Mapping[str, Any] | None = None,
        error: IacErrorInfo | None = None,
        compensation: str = "none",
        log_lines: int = 0,
    ) -> IacReceipt:
        return IacReceipt(
            id=op_id,
            operation=op,
            status=status,
            tenant=request.tenant,
            instance=request.instance,
            node=request.binding.node,
            idempotency_key=request.idempotency_key,
            request_hash=request_hash,
            definition=request.binding.definition,
            engine=request.binding.engine,
            existing=existing,
            removed=removed,
            outputs=dict(outputs or {}),
            error=error,
            compensation=compensation,
            log_lines=log_lines,
            started_at=started,
            finished_at=self._clock.now(),
        )

    def _emit(
        self,
        request: RunRequest,
        op: IacOperation,
        subject: str,
        outcome: AuditOutcome,
        code: str,
        existing: tuple[ResourceView, ...],
    ) -> None:
        binding = request.binding
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=request.actor,
                action=f"iac.{op.value}",
                subject_type="iac_operation",
                subject_id=subject,
                tenant=request.tenant,
                correlation_id=request.correlation_id,
                outcome=outcome,
                details={
                    "instance": request.instance,
                    "node": binding.node,
                    "engine": binding.engine,
                    "definition": binding.definition.id,
                    "definition_version": binding.definition.version,
                    "definition_digest": binding.definition.digest,
                    "idempotency_key": request.idempotency_key,
                    "result": code,
                    "resources": len(existing),
                },
            )
        )


__all__ = [
    "COMPENSATION_TIMEOUT_SECONDS",
    "IacRunner",
    "InMemoryLogSink",
    "LogSink",
    "PackageSource",
    "StorePackageSource",
    "VerifiedDefinition",
]
