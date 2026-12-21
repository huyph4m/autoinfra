"""Mechanism 1 — Pre-Script In-OS Customization Executor.

Screens and executes a user-authored pre-script inside a newly created VM via a
:class:`~cyberrange.os_customization.transport.GuestTransport`, splits multi-section
scripts into observable stages, runs declarative post-script verification checks,
and produces a secret-free :class:`CustomizationExecutionReport`.
"""

from __future__ import annotations

from datetime import timedelta

from cyberrange.domain import Clock, IdFactory, IdPrefix
from cyberrange.os_customization.models import (
    CustomizationExecutionReport,
    FindingSeverity,
    GuestStepExecution,
    OsCustomizationMode,
    PreScriptSpec,
)
from cyberrange.os_customization.screening import redact_output, screen_pre_script
from cyberrange.os_customization.transport import (
    GuestExecutionContext,
    GuestTransport,
    GuestTransportError,
)


def _split_script_stages(script: str) -> list[tuple[str, str]]:
    """Split a pre-script into logical stages using ``# --- <title>`` or ``# Step:`` headers.

    If no explicit stage markers exist, runs the entire script as one atomic stage.
    """
    stages: list[tuple[str, list[str]]] = []
    current_title = "Execute custom OS pre-script"
    current_lines: list[str] = []
    for raw in script.splitlines():
        stripped = raw.strip()
        if stripped.startswith("# ---") or stripped.lower().startswith("# step:"):
            if any(ln.strip() and not ln.strip().startswith("#") for ln in current_lines):
                stages.append((current_title, current_lines))
                current_lines = []
            title = stripped.lstrip("#- ").removeprefix("step:").removeprefix("Step:").strip()
            current_title = title[:160] or "Pre-script stage"
            continue
        current_lines.append(raw)
    if current_lines:
        stages.append((current_title, current_lines))
    return [
        (title, "\n".join(lines).strip()) for title, lines in stages if "\n".join(lines).strip()
    ]


class PreScriptExecutor:
    """Executes Option 1 (Pre-Script) OS customization against a created VM."""

    def execute(
        self,
        spec: PreScriptSpec,
        ctx: GuestExecutionContext,
        transport: GuestTransport,
        *,
        clock: Clock,
        ids: IdFactory,
    ) -> CustomizationExecutionReport:
        started_at = clock.now()
        exec_id = ids.new_id(IdPrefix.RUN)

        # Defense-in-depth re-screening before touching the guest transport.
        validation = screen_pre_script(
            spec.script,
            os_family=spec.os_family,
            interpreter=spec.interpreter,
        )
        if not validation.ok:
            first_err = next(
                (f for f in validation.findings if f.severity is FindingSeverity.ERROR),
                None,
            )
            finished_at = clock.now()
            return CustomizationExecutionReport(
                execution_id=exec_id,
                reservation_id=ctx.reservation_id,
                instance_id=ctx.instance_id,
                tenant=ctx.tenant,
                node_id=ctx.node_id,
                definition_id=ctx.definition_id,
                definition_version=ctx.definition_version,
                definition_digest=ctx.definition_digest,
                mode=OsCustomizationMode.PRE_SCRIPT,
                os_family=spec.os_family,
                transport=transport.name,
                status="failed",
                started_at=started_at,
                finished_at=finished_at,
                duration_ms=0,
                interpreter=spec.interpreter,
                steps=(
                    GuestStepExecution(
                        step_id="screen_pre_script",
                        title="Safety screen pre-script",
                        phase="screen",
                        status="failed",
                        exit_code=1,
                        stderr=(
                            first_err.message
                            if first_err
                            else "pre-script rejected by safety screen"
                        ),
                        verified=False,
                    ),
                ),
                summary="Pre-script refused by safety screen prior to guest execution.",
                error_code=first_err.code if first_err else "script_rejected",
                error_message=first_err.message if first_err else "pre-script rejected",
            )

        step_records: list[GuestStepExecution] = []
        total_ms = 0
        error_code: str | None = None
        error_message: str | None = None

        stages = _split_script_stages(spec.script)
        for idx, (stage_title, stage_body) in enumerate(stages, start=1):
            step_id = f"pre_script_{idx}"
            try:
                outcome = transport.execute_script(
                    ctx,
                    interpreter=spec.interpreter,
                    script=stage_body,
                    timeout_seconds=spec.timeout_seconds,
                    run_as=spec.run_as,
                    working_dir=spec.working_dir,
                )
            except GuestTransportError as exc:
                step_records.append(
                    GuestStepExecution(
                        step_id=step_id,
                        title=stage_title,
                        phase="apply",
                        status="failed",
                        exit_code=1,
                        stderr=redact_output(str(exc)),
                        verified=False,
                    )
                )
                error_code = exc.code
                error_message = str(exc)
                break

            total_ms += outcome.duration_ms
            succeeded = outcome.exit_code == 0
            step_records.append(
                GuestStepExecution(
                    step_id=step_id,
                    title=stage_title,
                    phase="apply",
                    status="succeeded" if succeeded else "failed",
                    exit_code=outcome.exit_code,
                    stdout=redact_output(outcome.stdout),
                    stderr=redact_output(outcome.stderr),
                    verified=succeeded,
                    duration_ms=outcome.duration_ms,
                    changes=outcome.changes,
                )
            )
            if not succeeded:
                error_code = "pre_script_nonzero_exit"
                error_message = f"stage {stage_title!r} exited with code {outcome.exit_code}"
                break

        # Run declarative verification checks if script stages succeeded.
        if error_code is None:
            for idx, check in enumerate(spec.verify_checks, start=1):
                ok, detail = transport.verify(ctx, check)
                total_ms += 10
                step_records.append(
                    GuestStepExecution(
                        step_id=f"verify_{idx}",
                        title=check.description or f"Verify {check.kind}: {check.target}",
                        phase="verify",
                        status="succeeded" if ok else "failed",
                        exit_code=0 if ok else 1,
                        stdout=redact_output(detail) if ok else "",
                        stderr="" if ok else redact_output(detail),
                        verified=ok,
                        duration_ms=10,
                    )
                )
                if not ok:
                    error_code = "pre_script_verify_failed"
                    error_message = detail
                    break

        finished_at = started_at + timedelta(milliseconds=total_ms)
        status = "succeeded" if error_code is None else "failed"
        summary = (
            f"Pre-script ({spec.interpreter.value} on {spec.os_family.value}) completed "
            f"{len(stages)} stage(s) and {len(spec.verify_checks)} verification check(s)."
            if status == "succeeded"
            else f"Pre-script customization failed: {error_message or error_code}."
        )
        return CustomizationExecutionReport(
            execution_id=exec_id,
            reservation_id=ctx.reservation_id,
            instance_id=ctx.instance_id,
            tenant=ctx.tenant,
            node_id=ctx.node_id,
            definition_id=ctx.definition_id,
            definition_version=ctx.definition_version,
            definition_digest=ctx.definition_digest,
            mode=OsCustomizationMode.PRE_SCRIPT,
            os_family=spec.os_family,
            transport=transport.name,
            status=status,
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=total_ms,
            interpreter=spec.interpreter,
            steps=tuple(step_records),
            summary=summary,
            error_code=error_code,
            error_message=error_message,
        )
