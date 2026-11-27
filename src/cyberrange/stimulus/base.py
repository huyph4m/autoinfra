"""The shared traffic/attack adapter logic (plan §5, §9, §10.3).

:class:`StimulusAdapter` implements the ``stimulus.*`` contract on top of the mock
provider's inventory (the simulated backend) and a per-tool :class:`StimulusDriver`. All
four tool adapters -- TRex, Ostinato, Atomic Red Team, Caldera -- derive from it; they
differ only in their driver, manifest and approved content. The adapter owns one resource
kind, ``engine``: one row per attached engine, carrying the bound profile, budgets, run
state, retained ground truth and any stop receipt as attributes. The engine's state is
*derived* from those attributes (``attached`` -> ``configured`` -> ``running`` / ``paused``
-> ``stopped``), so re-binding a profile or replaying a start is idempotent.

Safety is centralised here and runs before anything starts:

* budgets (rate / duration / volume) and target ownership / egress / OS prerequisites are
  enforced at ``profile.configure`` and re-checked at ``run.start`` (plan §5.2, §10.3);
* a running stimulus stops itself when its duration budget is reached (settled on the next
  mutating call), keeping its results (plan §9);
* ``lifecycle.stop`` is the emergency stop: it halts every running stimulus of the
  reservation and returns a stop receipt while retaining the results so far (plan §9
  generator-violation behaviour, invariant 5).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from cyberrange.adapters.backend import SimulatedBackend
from cyberrange.adapters.contract import Call, TrafficAttackAdapter
from cyberrange.adapters.errors import AdapterRejectedError, ErrorCode
from cyberrange.adapters.manifest import CapabilityManifest, InputKind
from cyberrange.adapters.mock.base import MockAdapter
from cyberrange.adapters.model import ArtifactRef, ProviderResource, WorkloadContext
from cyberrange.domain import (
    AuditSink,
    Clock,
    DomainValidationError,
    IdFactory,
    ensure_utc,
    utc_iso,
)
from cyberrange.stimulus.driver import ResolvedConfig, StimulusDriver
from cyberrange.stimulus.records import GroundTruthRecord, StopReason, StopReceipt
from cyberrange.stimulus.safety import (
    ENGINE_BUSY,
    ENGINE_NOT_CONFIGURED,
    ENGINE_NOT_RUNNING,
    INVALID_CONFIG,
    enforce_duration,
    enforce_implied_volume,
    enforce_rate,
    enforce_volume,
    resolve_targets,
    string_list,
)
from cyberrange.stimulus.streams import parse_streams

ENGINE_KIND = "engine"
ATTACHED, CONFIGURED, RUNNING, PAUSED, STOPPED = (
    "attached",
    "configured",
    "running",
    "paused",
    "stopped",
)


def engine_status(attributes: Any) -> str:
    """Derive an engine's state from its stored attributes (never ambiguous)."""
    run = attributes.get("run_state")
    if run is not None:
        return str(run.get("status", STOPPED))
    if attributes.get("config") is not None:
        return CONFIGURED
    return ATTACHED


class StimulusAdapter(MockAdapter, TrafficAttackAdapter):
    """Traffic/attack adapter backed by the simulated provider and a tool driver."""

    KINDS = (ENGINE_KIND,)

    def __init__(
        self,
        *,
        provider: SimulatedBackend,
        driver: StimulusDriver,
        manifest: CapabilityManifest,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        receipts: Any = None,
    ) -> None:
        super().__init__(
            provider=provider,
            manifest=manifest,
            clock=clock,
            ids=ids,
            audit=audit,
            receipts=receipts,
        )
        self.driver = driver

    # -- inventory (this tool's engines only) ---------------------------------------

    def provider_inventory(self, reservation_id: str | None = None) -> tuple[ProviderResource, ...]:
        """Only the engines this tool drives.

        The four stimulus adapters share one :class:`MockProvider`, so the backend also
        holds the *other* tools' engines (kind ``engine`` too) and the range-owned target
        nodes. This adapter owns and acts on only its own engines, tagged with its driver
        name at attach: a safe stop, settle, cleanup or export must never apply this tool's
        driver to another tool's engine (fail closed, invariant 3)."""
        return tuple(
            engine
            for engine in self.mock.inventory(reservation_id, kinds=self.KINDS)
            if engine.attributes.get("tool") == self.driver.name
        )

    # -- engine resolution ----------------------------------------------------------

    def _engine(self, call: Call) -> ProviderResource:
        engine = self.resolve(call, (ENGINE_KIND,))
        self._require_own_tool(engine)
        return engine

    def _find_engine(self, call: Call) -> ProviderResource | None:
        engine = self.find(call, (ENGINE_KIND,))
        if engine is not None and engine.attributes.get("tool") != self.driver.name:
            return None
        return engine

    def _require_own_tool(self, engine: ProviderResource) -> None:
        """An engine of another stimulus tool is not this adapter's to act on."""
        if engine.attributes.get("tool") != self.driver.name:
            raise AdapterRejectedError(
                f"no {ENGINE_KIND} named {engine.name!r} driven by {self.driver.name} "
                "in this reservation",
                code=ErrorCode.RESOURCE_NOT_FOUND,
                details={"name": engine.name},
            )

    def _config(self, engine: ProviderResource) -> ResolvedConfig:
        stored = engine.attributes.get("config")
        if stored is None:
            raise AdapterRejectedError(
                "engine has no bound profile; configure it before starting",
                code=ENGINE_NOT_CONFIGURED,
                details={"engine": engine.name},
            )
        return ResolvedConfig.parse(stored)

    # -- attach / detach ------------------------------------------------------------

    def do_stimulus_engine_attach(self, call: Call) -> None:
        attrs: dict[str, Any] = {"tool": self.driver.name}
        for name in ("ports", "roles", "agents", "targets"):
            value = call.param(name, None)
            if value is not None:
                attrs[name] = string_list(value, name)
        for name in ("targets", "agents"):
            if name in attrs:
                resolve_targets(self.mock, call.reservation_id, attrs[name], call.context.tenant)
        self.create(call, kind=ENGINE_KIND, attributes=attrs)

    def do_stimulus_engine_detach(self, call: Call) -> None:
        engine = self._find_engine(call)
        if engine is None:
            call.outputs["already_absent"] = True
            return
        self.destroy(call, [engine])
        call.outputs["detached"] = engine.name

    # -- configure ------------------------------------------------------------------

    def do_stimulus_profile_configure(self, call: Call) -> None:
        self._settle(call)
        engine = self._engine(call)
        status = engine_status(engine.attributes)
        stored = engine.attributes.get("config")
        if engine.attributes.get("config_marker") == call.key and stored is not None:
            # Replay of the configure that bound this config (idempotency): re-affirm it
            # without re-binding, even while the run it started is in progress.
            call.outputs["profile_version"] = stored.get("profile_version")
            return
        if status in (RUNNING, PAUSED):
            # Re-binding mid-run would rewrite the evidence of the run in progress.
            raise AdapterRejectedError(
                "the engine is running; stop it before binding another profile",
                code=ENGINE_BUSY,
                details={"engine": engine.name, "status": status},
            )
        data: dict[str, Any] = {"profile": call.typed_param("profile", str)}
        for name in ("profile_version", "adversary_profile", "planner"):
            if call.param(name, None) is not None:
                data[name] = call.typed_param(name, str)
        data["mode"] = (
            call.typed_param("mode", str) if call.param("mode", None) is not None else None
        ) or self.driver.default_mode
        if call.param("seed", None) is not None:
            data["seed"] = call.typed_param("seed", int)
        for name in ("source_role", "destination_role"):
            if call.param(name, None) is not None:
                data[name] = call.typed_param(name, str)
        targets = call.param("targets", None)
        if targets is not None:
            data["targets"] = string_list(targets, "targets")
        elif "targets" in engine.attributes:
            data["targets"] = list(engine.attributes["targets"])
        if call.param("technique_ids", None) is not None:
            data["technique_ids"] = string_list(call.param("technique_ids"), "technique_ids")
        if call.param("streams", None) is not None:
            data["streams"] = parse_streams(call.param("streams"))
        if call.param("snapshot_receipt_id", None) is not None:
            data["snapshot_receipt_id"] = call.typed_param("snapshot_receipt_id", str)
        self._require_applicable(data)

        limits = self.manifest.policy.safety_limits
        data["duration_seconds"] = enforce_duration(
            call.param("duration_seconds", limits.max_duration_seconds),
            limits,
            self._accepted("duration"),
        )
        if call.param("rate_pps", None) is not None:
            data["rate_pps"] = enforce_rate(call.param("rate_pps"), limits, self._accepted("rate"))
        if call.param("volume_bytes", None) is not None:
            data["volume_bytes"] = enforce_volume(call.param("volume_bytes"), limits)

        try:
            config = ResolvedConfig.parse(data)
        except DomainValidationError as exc:
            raise AdapterRejectedError(
                "profile configuration has an invalid field",
                code=INVALID_CONFIG,
                details={"reason": exc.code},
            ) from exc
        self._require_declared(config)
        nodes = resolve_targets(self.mock, call.reservation_id, config.targets, call.context.tenant)
        self.driver.validate_config(config, nodes)
        enforce_implied_volume(
            self.driver.implied_volume_bytes(config), config.volume_bytes, limits
        )
        self.update(
            call,
            engine,
            attributes={"config": config.to_data(), "config_marker": call.key},
        )
        call.outputs["profile_version"] = config.profile_version

    def _require_applicable(self, data: dict[str, Any]) -> None:
        """Fields that this tool has no use for are rejected, never stored unvalidated."""
        kinds = set(self.driver.input_kinds)
        rules = {
            "streams": {InputKind.CRAFTED_STREAM},
            "technique_ids": {InputKind.ATTACK_TECHNIQUE},
            "snapshot_receipt_id": {InputKind.ATTACK_TECHNIQUE},
            "adversary_profile": {InputKind.ADVERSARY_PROFILE},
            "planner": {InputKind.ADVERSARY_PROFILE},
        }
        for name, needed in rules.items():
            if name in data and not (kinds & needed):
                raise AdapterRejectedError(
                    f"{name} does not apply to {self.driver.name}",
                    code=INVALID_CONFIG,
                    details={"parameter": name},
                )

    def _require_declared(self, config: ResolvedConfig) -> None:
        """``mode`` and the roles must be ones the sealed manifest declares (closed sets)."""
        manifest = self.manifest
        declared = {
            "mode": (config.mode, tuple(manifest.tool.modes)),
            "source_role": (
                config.source_role,
                tuple(str(r.value) for r in manifest.inputs.source_roles),
            ),
            "destination_role": (
                config.destination_role,
                tuple(str(r.value) for r in manifest.inputs.destination_roles),
            ),
        }
        for name, (value, allowed) in declared.items():
            if value is not None and value not in allowed:
                raise AdapterRejectedError(
                    f"{name} is not declared by this adapter's manifest",
                    code=INVALID_CONFIG,
                    details={"parameter": name, "allowed": sorted(allowed)},
                )

    def _accepted(self, which: str) -> tuple[int, int] | None:
        bounds = (
            self.manifest.inputs.rate_pps
            if which == "rate"
            else self.manifest.inputs.duration_seconds
        )
        return None if bounds is None else (bounds[0], bounds[1])

    # -- run control ----------------------------------------------------------------

    def do_stimulus_run_start(self, call: Call) -> None:
        self._settle(call)
        engine = self._engine(call)
        run = engine.attributes.get("run_state")
        if run is not None and run.get("start_marker") == call.key:
            # Replay or retry of this very start: re-affirm without re-timing it.
            self.update(call, engine, running=run.get("status") == RUNNING)
            return
        status = engine_status(engine.attributes)
        if status in (RUNNING, PAUSED):
            raise AdapterRejectedError(
                "a stimulus is already running on this engine",
                code=ENGINE_BUSY,
                details={"engine": engine.name, "status": status},
            )
        config = self._config(engine)
        resolve_targets(self.mock, call.reservation_id, config.targets, call.context.tenant)
        now = self.clock.now()
        deadline = now.timestamp() + config.duration_seconds
        self.update(
            call,
            engine,
            running=True,
            attributes={
                "run_state": {
                    "start_marker": call.key,
                    "started_at": utc_iso(now),
                    "deadline": deadline,
                    "planned_seconds": config.duration_seconds,
                    "status": RUNNING,
                },
                "stop": None,
                "ground_truth": None,
            },
        )
        call.outputs["run_state"] = "started"

    def do_stimulus_run_pause(self, call: Call) -> None:
        self._settle(call)
        engine = self._engine(call)
        if engine_status(engine.attributes) != RUNNING:
            call.outputs["already_paused"] = True
            return
        run = {**engine.attributes["run_state"], "status": PAUSED}
        self.update(call, engine, running=False, attributes={"run_state": run})

    def do_stimulus_run_resume(self, call: Call) -> None:
        self._settle(call)
        engine = self._engine(call)
        if engine_status(engine.attributes) != PAUSED:
            raise AdapterRejectedError(
                "engine is not paused",
                code=ENGINE_NOT_RUNNING,
                details={"engine": engine.name, "status": engine_status(engine.attributes)},
            )
        run = {**engine.attributes["run_state"], "status": RUNNING}
        self.update(call, engine, running=True, attributes={"run_state": run})

    def do_stimulus_run_stop(self, call: Call) -> None:
        self._settle(call)
        engine = self._engine(call)
        if engine_status(engine.attributes) not in (RUNNING, PAUSED):
            call.outputs["already_stopped"] = True
            if engine.attributes.get("stop") is not None:
                call.outputs["stop_receipt"] = engine.attributes["stop"]
            return
        receipt = self._stop_engine(call, engine, StopReason.OPERATOR_STOP)
        call.outputs["stop_receipt"] = receipt.to_summary()

    # -- results --------------------------------------------------------------------

    def do_stimulus_results_export(self, call: Call) -> None:
        self._settle(call)  # a run past its duration deadline is stopped before it is read
        engine = self._engine(call)
        record = self._current_ground_truth(engine)
        if record is None:
            call.outputs["results"] = "no_run"
            return
        call.outputs["ground_truth"] = record.to_data()
        call.outputs["profile_version"] = record.profile_version
        call.outputs["partial"] = record.partial
        call.artifacts.append(self._artifact(engine, record))

    def _artifact(self, engine: ProviderResource, record: GroundTruthRecord) -> ArtifactRef:
        return ArtifactRef(
            name=f"{engine.name}.ground-truth",
            kind="ground_truth",
            content_hash=record.digest(),
            size_bytes=record.size_bytes(),
            locator=f"stimulus://{self.site}/{engine.reservation_id}/{engine.name}/ground-truth",
            source=engine.name,
        )

    # -- emergency stop (lifecycle.stop) --------------------------------------------

    def do_lifecycle_stop(self, call: Call) -> None:
        """Emergency stop: halt every running stimulus of the reservation, retaining
        results (plan §9). Removes nothing."""
        self._settle(call)
        receipts: list[dict[str, Any]] = []
        for engine in self.provider_inventory(call.reservation_id):
            if engine_status(engine.attributes) in (RUNNING, PAUSED):
                fresh = self.mock.find(engine.id) or engine
                receipt = self._stop_engine(call, fresh, StopReason.EMERGENCY_STOP)
                receipts.append(receipt.to_summary())
        call.outputs["stopped"] = [r.id for r in call.affected]
        call.outputs["stop_receipts"] = receipts

    # -- internals ------------------------------------------------------------------

    def _settle(self, call: Call) -> None:
        """Stop any run of the reservation whose duration budget has been reached."""
        now_ts = self.clock.now().timestamp()
        for engine in self.provider_inventory(call.reservation_id):
            run = engine.attributes.get("run_state")
            if (
                engine_status(engine.attributes) == RUNNING
                and run is not None
                and now_ts >= float(run["deadline"])
            ):
                self._stop_engine(
                    call,
                    engine,
                    StopReason.DURATION_BUDGET_REACHED,
                    elapsed=int(run["planned_seconds"]),
                )

    def _elapsed(self, engine: ProviderResource, planned: int) -> int:
        run = engine.attributes.get("run_state") or {}
        started = run.get("started_at")
        if started is None:
            return 0
        delta = (self.clock.now() - ensure_utc(datetime.fromisoformat(started))).total_seconds()
        return max(0, min(int(delta), planned))

    def _stop_engine(
        self,
        call: Call,
        engine: ProviderResource,
        reason: StopReason,
        *,
        elapsed: int | None = None,
    ) -> StopReceipt:
        run = engine.attributes.get("run_state") or {}
        reservation_id = engine.reservation_id or call.reservation_id
        # Fail safe: the halt never depends on the stored configuration being usable. The
        # ground truth is derived on a best-effort basis; if it cannot be (a corrupt stored
        # config), the engine is still marked stopped and the receipt says nothing was kept.
        record: GroundTruthRecord | None = None
        planned = _int_or(run.get("planned_seconds"), 0)
        try:
            config = self._config(engine)
            planned = _int_or(run.get("planned_seconds"), config.duration_seconds)
            if elapsed is None:
                elapsed = self._elapsed(engine, planned)
            record = self.driver.plan(
                config,
                reservation_id,
                engine.name,
                elapsed_seconds=elapsed,
                planned_seconds=planned,
                stop_reason=reason,
            )
        except Exception:
            record = None
        if elapsed is None:
            elapsed = 0
        retained = record if record is not None else self._stored_ground_truth(engine)
        receipt = StopReceipt(
            engine=engine.name,
            reservation_id=reservation_id,
            reason=reason,
            stopped_at=utc_iso(self.clock.now()),
            results_retained=retained is not None,
            partial=True if record is None else record.partial,
            elapsed_seconds=elapsed,
            planned_seconds=planned,
            ground_truth_digest=None if retained is None else retained.digest(),
        )
        attributes: dict[str, Any] = {
            "run_state": {**run, "status": STOPPED},
            "stop": receipt.to_summary(),
        }
        if retained is not None:
            attributes["ground_truth"] = retained.to_data()
        self.update(call, engine, running=False, attributes=attributes)
        return receipt

    @staticmethod
    def _stored_ground_truth(engine: ProviderResource) -> GroundTruthRecord | None:
        stored = engine.attributes.get("ground_truth")
        if stored is None:
            return None
        try:
            return GroundTruthRecord.parse(stored)
        except DomainValidationError:
            return None

    def _current_ground_truth(self, engine: ProviderResource) -> GroundTruthRecord | None:
        status = engine_status(engine.attributes)
        if status in (ATTACHED, CONFIGURED):
            return None
        stored = engine.attributes.get("ground_truth")
        if stored is not None:
            return GroundTruthRecord.parse(stored)
        config = self._config(engine)
        run = engine.attributes.get("run_state") or {}
        planned = int(run.get("planned_seconds", config.duration_seconds))
        elapsed = self._elapsed(engine, planned)
        return self.driver.plan(
            config,
            engine.reservation_id,
            engine.name,
            elapsed_seconds=elapsed,
            planned_seconds=planned,
            stop_reason=StopReason.COMPLETED if elapsed >= planned else StopReason.OPERATOR_STOP,
        )

    def artifacts(self, context: WorkloadContext) -> tuple[ArtifactRef, ...]:
        out: list[ArtifactRef] = []
        for engine in self.provider_inventory(context.reservation_id):
            record = self._current_ground_truth(engine)
            if record is not None:
                out.append(self._artifact(engine, record))
        return tuple(out)


def _int_or(value: Any, default: int) -> int:
    return (
        value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default
    )
