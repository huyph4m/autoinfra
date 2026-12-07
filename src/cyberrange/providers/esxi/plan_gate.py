"""Plan-time network verification as an engine decorator (task T57).

Kept apart from :mod:`cyberrange.providers.esxi.verify` because it imports the IaC package,
which itself reaches back into this package (credential names); nothing in the adapters'
import path needs it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from cyberrange.adapters import ProviderResource
from cyberrange.iac.engine import EngineJob, EngineOutcome, PlannedChange
from cyberrange.iac.errors import EngineFailure
from cyberrange.providers.esxi.verify import NetworkPolicy, verify_plan


class VerificationFailedError(EngineFailure):
    """The engine's plan broke a network rule; nothing was applied."""

    default_code = "network_verification_failed"


class PlanVerifiedEngine:
    """An :class:`~cyberrange.iac.engine.IacEngine` that checks the inner engine's plan
    against the network rules between ``plan`` and ``apply``. The runner always plans before
    it applies, so a plan that fails verification ends the run with a structured failure
    before the first resource exists; the engine also verifies at ``apply`` if called alone."""

    def __init__(
        self,
        inner: Any,
        *,
        policy: NetworkPolicy,
        inventory: Callable[[], Sequence[ProviderResource]],
    ) -> None:
        self._inner = inner
        self._policy = policy
        self._inventory = inventory
        self.name = inner.name
        self.live = inner.live
        self.connection_types = inner.connection_types

    def __getattr__(self, attribute: str) -> Any:  # fault injection etc. of the inner engine
        return getattr(self._inner, attribute)

    def inspect(self, state: bytes) -> Any:
        return self._inner.inspect(state)

    def environment_for(self, connection: Any, credential: str | None) -> dict[str, str]:
        return self._inner.environment_for(connection, credential)

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]:
        changes = self._inner.plan(job)
        self._check(job, changes)
        return changes

    def apply(self, job: EngineJob) -> EngineOutcome:
        self._check(job, self._inner.plan(job))
        return self._inner.apply(job)  # type: ignore[no-any-return]

    def destroy(self, job: EngineJob) -> EngineOutcome:
        return self._inner.destroy(job)  # type: ignore[no-any-return]

    def _check(self, job: EngineJob, changes: Sequence[PlannedChange]) -> None:
        segment = job.variables.get("context", {}).get("segment", {})
        plane = segment.get("plane") if isinstance(segment, Mapping) else None
        vlan = segment.get("vlan") if isinstance(segment, Mapping) else None
        findings = verify_plan(
            reservation=job.key.instance,
            node=job.key.node,
            changes=changes,
            inventory=self._inventory(),
            policy=replace(self._policy, tenant=job.key.tenant),
            expected_plane=plane if isinstance(plane, str) else None,
            expected_vlan=vlan if isinstance(vlan, int) and not isinstance(vlan, bool) else None,
        )
        if findings:
            raise VerificationFailedError(
                "the engine's plan breaks a network rule; nothing was applied: "
                + ", ".join(sorted({f.code for f in findings})),
                details={"findings": [f.to_detail() for f in findings][:20]},
                retryable=False,
            )
