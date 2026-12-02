"""Explainable policy decisions.

Every evaluation returns a frozen :class:`PolicyDecision`: the effect, the human reasons,
the IDs of the rules that fired, the policy bundle version and hash, and the hash of the
evaluated input. Identical input against the same bundle gives an equal decision.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import ContentHash, DomainModel, PolicyDeniedError, PolicyRef, Role

RULE_ID_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$"
RuleId = Annotated[str, StringConstraints(pattern=RULE_ID_PATTERN, max_length=120)]
"""Dotted lowercase rule identifier, e.g. ``authz.trainee.range_connect``."""

Reason = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class Effect(StrEnum):
    """Outcome of an evaluation."""

    ALLOW = "allow"
    DENY = "deny"
    APPROVAL_REQUIRED = "approval_required"


class DecisionKind(StrEnum):
    """Which evaluator produced a decision."""

    AUTHORIZATION = "authorization"
    SAFETY = "safety"
    APPROVAL = "approval"
    EGRESS = "egress"
    QUOTA = "quota"


class PolicyDecision(DomainModel):
    """The result of one policy evaluation."""

    kind: DecisionKind
    effect: Effect
    subject: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    """What was evaluated: the action, safety class, request ID, destination, ..."""
    reasons: tuple[Reason, ...] = Field(min_length=1)
    rule_ids: tuple[RuleId, ...] = Field(min_length=1)
    policy: PolicyRef
    required_approver_roles: tuple[Role, ...] = ()
    """For ``approval_required``: the roles whose approvals are still missing (each needs
    a distinct approver)."""
    input_hash: ContentHash

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.effect is Effect.APPROVAL_REQUIRED and not self.required_approver_roles:
            raise PydanticCustomError(
                "approver_roles_required", "an approval_required decision must name approvers"
            )
        if self.effect is not Effect.APPROVAL_REQUIRED and self.required_approver_roles:
            raise PydanticCustomError(
                "unexpected_approver_roles", "only approval_required decisions name approvers"
            )
        return self

    @property
    def allowed(self) -> bool:
        return self.effect is Effect.ALLOW

    @property
    def denied(self) -> bool:
        return self.effect is Effect.DENY

    @property
    def needs_approval(self) -> bool:
        return self.effect is Effect.APPROVAL_REQUIRED

    def enforce(self) -> Self:
        """Return ``self`` if allowed; otherwise raise :class:`PolicyDeniedError`.

        A denial raises with code ``policy_denied``; a missing approval with code
        ``approval_required``. Details carry the reasons, rule IDs and policy version.
        """
        if self.allowed:
            return self
        code = "approval_required" if self.needs_approval else "policy_denied"
        raise PolicyDeniedError(
            f"{self.kind.value} {self.effect.value} for {self.subject}: {self.reasons[0]}",
            code=code,
            details={
                "kind": self.kind.value,
                "subject": self.subject,
                "effect": self.effect.value,
                "reasons": list(self.reasons),
                "rule_ids": list(self.rule_ids),
                "required_approver_roles": [r.value for r in self.required_approver_roles],
                "policy_version": self.policy.version,
                "policy_hash": self.policy.content_hash,
            },
        )


def _dedupe(values: list[str]) -> tuple[str, ...]:
    """Keep first occurrences, in order (evaluation order is deterministic)."""
    return tuple(dict.fromkeys(values))


def make_decision(
    *,
    kind: DecisionKind,
    effect: Effect,
    subject: str,
    reasons: list[str],
    rule_ids: list[str],
    policy: PolicyRef,
    input_hash: str,
    required_approver_roles: tuple[Role, ...] = (),
) -> PolicyDecision:
    """Build a decision, de-duplicating reasons and rule IDs while keeping their order."""
    return PolicyDecision(
        kind=kind,
        effect=effect,
        subject=subject[:200],
        reasons=_dedupe(reasons),
        rule_ids=_dedupe(rule_ids),
        policy=policy,
        required_approver_roles=tuple(sorted(set(required_approver_roles))),
        input_hash=input_hash,
    )
