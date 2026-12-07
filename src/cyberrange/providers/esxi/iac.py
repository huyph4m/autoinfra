"""The IaC runner as the vCenter adapters' realiser (task T57; decision D7(c)).

On a vCenter site the machines and port groups of definition-backed nodes are created and
destroyed by an IaC engine, not cloned by the adapter. :class:`IacRealiser` is the one place
the ESXi adapters reach the runner: it finds a node's definition binding in the stored plan,
runs the apply or destroy under the call's idempotency key against the call's ``vcenter``
connection, and maps refusals and failures to adapter errors. It never returns engine state;
the runner keeps that (invariant 12).

:class:`PlanBindings` is the binding source: the plan the range was provisioned from (the
workflow store holds it durably), so a node is realised exactly as its plan step says and a
node the plan does not bind to a definition is not realised by the engine at all.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from cyberrange.adapters import (
    AdapterFailedError,
    AdapterRejectedError,
    AdapterTimeoutError,
    Call,
    ConnectionRef,
    ErrorCode,
    ProbeTarget,
)
from cyberrange.domain import IdempotencyConflictError

if TYPE_CHECKING:
    from cyberrange.compiler import DefinitionBinding, ExecutionPlan
    from cyberrange.iac import IacReceipt, ResourceView
    from cyberrange.iac.runner import IacRunner

TargetResolver = Callable[[ConnectionRef, str, bool], ProbeTarget]
"""``(reference, tenant, new_launch) -> ProbeTarget``, e.g. ``ConnectionService.target_for``."""

CONNECTION_TYPE = "vcenter"


class PlanBindings:
    """Bindings from the stored plan of a reservation (``plan_of(reservation) -> plan``).

    Provisioning steps carry the full binding (parameters and context); teardown steps a
    removal binding (same pin and engine, no parameters). ``binding_for`` prefers the
    provisioning step, whose context is the one the engine ran with."""

    def __init__(self, plan_of: Callable[[str], ExecutionPlan | None]) -> None:
        self._plan_of = plan_of

    def _bindings(self, reservation_id: str) -> dict[str, DefinitionBinding]:
        plan = self._plan_of(reservation_id)
        if plan is None:
            return {}
        found: dict[str, DefinitionBinding] = {}
        for step in (*plan.teardown.steps, *plan.steps):  # provisioning last: it wins
            if step.realisation is not None:
                found[step.realisation.node] = step.realisation
        return found

    def binding_for(self, reservation_id: str, node: str) -> DefinitionBinding | None:
        return self._bindings(reservation_id).get(node)

    def nodes(self, reservation_id: str) -> tuple[str, ...]:
        return tuple(sorted(self._bindings(reservation_id)))


class IacRealiser:
    def __init__(
        self,
        *,
        runner: IacRunner,
        bindings: Any,
        targets: TargetResolver | None = None,
        default_connection: ConnectionRef | None = None,
    ) -> None:
        self.runner = runner
        self.bindings = bindings
        self._targets = targets
        self._default = default_connection
        """The site's own vCenter connection, used when a call's context carries none (the
        workflow does not put connection references in contexts today). Owner configuration."""

    # -- reads -----------------------------------------------------------------------

    def binding_for(self, call: Call, node: str) -> DefinitionBinding | None:
        found: DefinitionBinding | None = self.bindings.binding_for(call.reservation_id, node)
        return found

    def recorded(self, call: Call, node: str) -> tuple[ResourceView, ...]:
        """What the node's recorded engine state says exists (identifiers only)."""
        from cyberrange.iac import StateKey

        return self.runner.recorded(StateKey(call.context.tenant, call.reservation_id, node))

    def receipts(self, call: Call, node: str) -> tuple[IacReceipt, ...]:
        from cyberrange.iac import StateKey

        return self.runner.states.receipts(StateKey(call.context.tenant, call.reservation_id, node))

    def has_state(self, call: Call, node: str) -> bool:
        from cyberrange.iac import StateKey

        key = StateKey(call.context.tenant, call.reservation_id, node)
        return self.runner.states.get(key) is not None

    # -- runs ------------------------------------------------------------------------

    def _target(self, call: Call, *, new_launch: bool) -> ProbeTarget | None:
        ref = call.context.connections.get(CONNECTION_TYPE) or self._default
        if ref is None or self._targets is None:
            return None
        return self._targets(ref, call.context.tenant, new_launch)

    def _request(self, call: Call, binding: DefinitionBinding, key: str) -> Any:
        from cyberrange.iac import RunRequest

        data: dict[str, Any] = {
            "tenant": call.context.tenant,
            "instance": call.reservation_id,
            "actor": call.context.actor,
            "correlation_id": call.context.correlation_id,
            "idempotency_key": key,
            "binding": binding,
            "request_hash": call.request.payload_hash(),
        }
        if call.request.timeout_seconds is not None:
            data["timeout_seconds"] = call.request.timeout_seconds
        return RunRequest.parse(data)

    def run(
        self, call: Call, binding: DefinitionBinding, *, apply: bool, key: str | None = None
    ) -> IacReceipt:
        from cyberrange.iac import (
            DefinitionRefusedError,
            EngineUnavailableError,
            IacCapacityError,
            IacConnectionError,
        )

        try:
            request = self._request(call, binding, key or call.key)
            target = self._target(call, new_launch=apply)
            return (
                self.runner.apply(request, connection=target)
                if apply
                else self.runner.destroy(request, connection=target)
            )
        except IdempotencyConflictError as exc:
            raise AdapterRejectedError(
                "idempotency key reused with a different request",
                code=ErrorCode.IDEMPOTENCY_CONFLICT,
            ) from exc
        except IacCapacityError as exc:
            raise AdapterFailedError(exc.message, code="iac_capacity", retryable=True) from exc
        except (DefinitionRefusedError, EngineUnavailableError, IacConnectionError) as exc:
            raise AdapterRejectedError(exc.message, code=exc.code, details=exc.details) from exc

    @staticmethod
    def raise_for(receipt: IacReceipt) -> None:
        from cyberrange.iac import IacStatus

        error = receipt.error
        if error is None:
            return
        if receipt.status is IacStatus.TIMED_OUT:
            raise AdapterTimeoutError(
                "the IaC run exceeded its time-out"
                + (" and was compensated" if receipt.compensation == "destroyed" else ""),
                operator_action="retry with the same idempotency key, or clean up",
            )
        raise AdapterFailedError(
            error.message,
            code=error.code,
            retryable=error.retryable,
            operator_action="retry with the same idempotency key, or clean up",
        )
