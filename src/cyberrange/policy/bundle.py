"""Versioned policy bundles loaded from YAML (plan §11 change control).

A :class:`PolicyBundle` holds every rule the engine evaluates: authorization rules,
the per-safety-class approval and execution rules, approval lifetimes, egress limits and
quota limits. Its content hash (``compute_hash()``) and ``version`` are stamped on every
decision, so a decision always names the exact policy it came from.

Loading fails closed: unknown keys, unknown actions/roles/conditions, duplicate rule IDs,
a range-access rule without reservation membership and window, a non-approver role named
as approver, or a safety rule weaker than the plan §11 floor all reject the bundle. The
``prohibited`` class cannot be configured at all: it is always denied.
"""

from __future__ import annotations

import ipaddress
from enum import StrEnum
from importlib import resources
from typing import Annotated, Any, Literal, Self

from pydantic import Field, PositiveInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    FrozenMap,
    Name,
    PolicyRef,
    QuotaRequest,
    Role,
    SafetyClass,
    Text,
)
from cyberrange.policy.actions import (
    RANGE_ACCESS_ACTIONS,
    RULE_APPROVER_ROLES,
    SAFETY_APPROVER_ROLES,
    Action,
    Condition,
    RuleEffect,
)
from cyberrange.policy.catalog import actions_for, permission_for, unknown_permissions
from cyberrange.policy.decision import RuleId

BUNDLE_SCHEMA_VERSION = 1
DEFAULT_BUNDLE_RESOURCE = "default_bundle.yaml"

BundleVersion = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,99}$")]


def _sorted_unique(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


class AuthorizationRule(DomainModel):
    """Grants (or denies) ``actions`` to principals holding any of ``roles``.

    A rule matches only when every listed condition holds. Tenant isolation is always
    enforced before rules are consulted and cannot be relaxed by a rule.
    """

    id: RuleId
    description: Text = ""
    effect: RuleEffect = RuleEffect.ALLOW
    actions: tuple[Action, ...] = Field(min_length=1)
    roles: tuple[Role, ...] = Field(min_length=1)
    conditions: tuple[Condition, ...] = ()
    approver_roles: tuple[Role, ...] = ()
    """Required (and only allowed) for ``approval_required`` rules."""

    @model_validator(mode="before")
    @classmethod
    def _expand_permissions(cls, data: Any) -> Any:
        """A rule may name catalog ``permissions`` instead of (or beside) ``actions``; each
        expands to the action it governs. A permission the catalog lacks rejects the rule."""
        if not isinstance(data, dict) or "permissions" not in data:
            return data
        data = dict(data)
        named = data.pop("permissions")
        if not isinstance(named, (list, tuple)) or not all(isinstance(p, str) for p in named):
            raise PydanticCustomError(
                "invalid_permissions", "permissions must be a list of permission identifiers"
            )
        unknown = unknown_permissions(named)
        if unknown:
            raise PydanticCustomError(
                "unknown_permission",
                "rule {rule} names permissions the catalog lacks: {perms}",
                {"rule": str(data.get("id")), "perms": ", ".join(unknown)},
            )
        actions = [a for p in named for a in actions_for(p)]
        data["actions"] = [*(data.get("actions") or ()), *actions]
        return data

    @field_validator("actions", "roles", "conditions", "approver_roles")
    @classmethod
    def _normalise(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique(values)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        missing = unknown_permissions(permission_for(a) for a in self.actions)
        if missing:  # pragma: no cover - the catalog covers every action
            raise PydanticCustomError(
                "unknown_permission",
                "rule {rule} names permissions the catalog lacks: {perms}",
                {"rule": self.id, "perms": ", ".join(missing)},
            )
        if self.effect is RuleEffect.APPROVAL_REQUIRED:
            if not self.approver_roles:
                raise PydanticCustomError(
                    "approver_roles_required",
                    "rule {rule} requires approval but names no approver roles",
                    {"rule": self.id},
                )
            bad = sorted(r.value for r in self.approver_roles if r not in RULE_APPROVER_ROLES)
            if bad:
                raise PydanticCustomError(
                    "not_an_approver_role",
                    "rule {rule} names roles that can never approve: {roles}",
                    {"rule": self.id, "roles": ", ".join(bad)},
                )
        elif self.approver_roles:
            raise PydanticCustomError(
                "unexpected_approver_roles",
                "rule {rule} names approver roles but does not require approval",
                {"rule": self.id},
            )
        if self.effect is not RuleEffect.DENY:
            needed = {Condition.RESERVATION_MEMBER, Condition.WITHIN_WINDOW}
            for action in self.actions:
                if action in RANGE_ACCESS_ACTIONS and not needed <= set(self.conditions):
                    raise PydanticCustomError(
                        "range_access_requires_membership",
                        "rule {rule} grants {action} without reservation membership and "
                        "window; roles alone never grant access to a range",
                        {"rule": self.id, "action": action.value},
                    )
        return self


class SafetyRequirement(StrEnum):
    """Execution preconditions a safety class can demand (plan §11)."""

    ISOLATED_RANGE = "isolated_range"
    """The scenario runs in an isolated range (standard training)."""
    NORMAL_RATE_LIMITS = "normal_rate_limits"
    """A declared rate at or below the class's ``max_rate_pps`` (standard training)."""
    NAMED_TARGET = "named_target"
    """At least one named, range-owned target."""
    BOUNDED_DURATION = "bounded_duration"
    """A declared duration at or below the class's ``max_duration_seconds``."""
    POC_CHARTER = "poc_charter"
    """An approved POC charter, identified by its content hash."""
    ROUTE_MATRIX = "route_matrix"
    """An approved route matrix, identified by its content hash."""
    STOP_AUTHORITY = "stop_authority"
    """A named stop authority."""
    OPERATOR_VISIBILITY = "operator_visibility"
    """A named active operator watching the execution."""


SAFETY_FLOORS: dict[SafetyClass, tuple[frozenset[Role], frozenset[SafetyRequirement]]] = {
    SafetyClass.STANDARD_TRAINING: (
        frozenset({Role.TEMPLATE_OWNER}),
        frozenset({SafetyRequirement.ISOLATED_RANGE, SafetyRequirement.NORMAL_RATE_LIMITS}),
    ),
    SafetyClass.CONTROLLED_VALIDATION: (
        frozenset({Role.TEST_OWNER, Role.RANGE_OPERATOR}),
        frozenset({SafetyRequirement.NAMED_TARGET, SafetyRequirement.BOUNDED_DURATION}),
    ),
    SafetyClass.LIVE_FIRE_POC: (
        frozenset({Role.SECURITY_APPROVER, Role.NETWORK_APPROVER}),
        frozenset(
            {
                SafetyRequirement.POC_CHARTER,
                SafetyRequirement.ROUTE_MATRIX,
                SafetyRequirement.STOP_AUTHORITY,
                SafetyRequirement.OPERATOR_VISIBILITY,
            }
        ),
    ),
}
"""The plan §11 minimum per class: approver roles and execution requirements. A bundle may
add to these but never remove from them. (``range policy approval`` for controlled
validation is read as a range operator's sign-off; ``security/network approval`` for live
fire as both a security and a network approver.)"""


class SafetyClassRule(DomainModel):
    """Approval and execution rule for one (non-prohibited) safety class."""

    id: RuleId
    approver_roles: tuple[Role, ...] = Field(min_length=1)
    """Each role needs its own approval from a distinct approver."""
    requirements: tuple[SafetyRequirement, ...] = ()
    max_duration_seconds: PositiveInt | None = None
    max_rate_pps: PositiveInt | None = None

    @field_validator("approver_roles", "requirements")
    @classmethod
    def _normalise(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique(values)

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        bad = sorted(r.value for r in self.approver_roles if r not in SAFETY_APPROVER_ROLES)
        if bad:
            raise PydanticCustomError(
                "not_an_approver_role",
                "safety rule {rule} names roles that can never approve: {roles}",
                {"rule": self.id, "roles": ", ".join(bad)},
            )
        if (
            SafetyRequirement.BOUNDED_DURATION in self.requirements
            and self.max_duration_seconds is None
        ):
            raise PydanticCustomError(
                "duration_bound_missing",
                "safety rule {rule} requires a bounded duration but sets no maximum",
                {"rule": self.id},
            )
        if SafetyRequirement.NORMAL_RATE_LIMITS in self.requirements and self.max_rate_pps is None:
            raise PydanticCustomError(
                "rate_bound_missing",
                "safety rule {rule} requires normal rate limits but sets no maximum",
                {"rule": self.id},
            )
        return self


class SafetyPolicy(DomainModel):
    """Rules for the three executable classes. ``prohibited`` is not configurable."""

    standard_training: SafetyClassRule
    controlled_validation: SafetyClassRule
    live_fire_poc: SafetyClassRule

    @model_validator(mode="after")
    def _floors(self) -> Self:
        for safety_class, (roles, requirements) in SAFETY_FLOORS.items():
            rule = self.for_class(safety_class)
            missing_roles = sorted(r.value for r in roles - set(rule.approver_roles))
            missing_reqs = sorted(r.value for r in requirements - set(rule.requirements))
            if missing_roles or missing_reqs:
                raise PydanticCustomError(
                    "below_safety_floor",
                    "{cls} rule is weaker than plan §11: missing approvers [{roles}] "
                    "requirements [{reqs}]",
                    {
                        "cls": safety_class.value,
                        "roles": ", ".join(missing_roles),
                        "reqs": ", ".join(missing_reqs),
                    },
                )
        return self

    def for_class(self, safety_class: SafetyClass) -> SafetyClassRule:
        """The rule for an executable class; ``prohibited`` raises (it has none)."""
        if safety_class is SafetyClass.PROHIBITED:
            raise DomainValidationError(
                "the prohibited class has no approval rule; it is always denied",
                code="prohibited_safety_class",
            )
        rule: SafetyClassRule = getattr(self, safety_class.value)
        return rule


class ApprovalSettings(DomainModel):
    """Lifetimes for approval requests and the approvals given on them."""

    request_ttl_seconds: Annotated[int, Field(ge=60, le=30 * 86_400)] = 7 * 86_400
    approval_ttl_seconds: Annotated[int, Field(ge=60, le=30 * 86_400)] = 86_400


class EgressSettings(DomainModel):
    """Egress evaluation limits. Egress itself is always default-deny."""

    min_prefixlen_v4: Annotated[int, Field(ge=8, le=32)] = 24
    min_prefixlen_v6: Annotated[int, Field(ge=32, le=128)] = 64
    management_prefixes: tuple[str, ...] = ()
    """Platform management/control networks; never an egress destination."""

    @field_validator("management_prefixes")
    @classmethod
    def _prefixes(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        out = []
        for value in values:
            try:
                out.append(str(ipaddress.ip_network(value, strict=True)))
            except ValueError:
                raise PydanticCustomError(
                    "invalid_prefix", "management prefixes must be canonical networks"
                ) from None
        return _sorted_unique(tuple(out))


class ProjectQuota(DomainModel):
    project: Name
    limit: QuotaRequest


class TenantQuota(DomainModel):
    tenant: Name
    limit: QuotaRequest
    projects: tuple[ProjectQuota, ...] = ()

    @field_validator("projects")
    @classmethod
    def _projects(cls, projects: tuple[ProjectQuota, ...]) -> tuple[ProjectQuota, ...]:
        names = [p.project for p in projects]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_project_quota", "a project is listed twice")
        return tuple(sorted(projects, key=lambda p: p.project))


class QuotaPolicy(DomainModel):
    """Concurrent-usage limits per tenant (and project) and per-request limits per role.

    A tenant without an entry has no quota and is denied; a principal none of whose roles
    has a limit cannot request resources at all.
    """

    tenants: tuple[TenantQuota, ...] = ()
    roles: FrozenMap[Role, QuotaRequest] = Field(default_factory=dict)
    reservation_approval_required: bool = True
    auto_approve_tenants: tuple[Name, ...] = ()
    """Tenants whose reservations skip explicit approval (development only)."""

    @field_validator("tenants")
    @classmethod
    def _tenants(cls, tenants: tuple[TenantQuota, ...]) -> tuple[TenantQuota, ...]:
        names = [t.tenant for t in tenants]
        if len(set(names)) != len(names):
            raise PydanticCustomError("duplicate_tenant_quota", "a tenant is listed twice")
        return tuple(sorted(tenants, key=lambda t: t.tenant))

    @field_validator("auto_approve_tenants")
    @classmethod
    def _auto(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique(values)

    def tenant_entry(self, tenant: str) -> TenantQuota | None:
        return next((t for t in self.tenants if t.tenant == tenant), None)


LAUNCH_RULE_STANDARD_TRAINING = "launch.auto_approve.standard_training"
"""ID recorded on a launch the policy approves itself (decision D14)."""


class LaunchPolicy(DomainModel):
    """Which launches the policy approves by rule instead of by named approvers (D14).

    Only the lowest executable class (``standard_training``) can be listed; everything
    higher keeps the plan §11 approvers, and ``prohibited`` is never approvable."""

    auto_approve_classes: tuple[SafetyClass, ...] = ()

    @field_validator("auto_approve_classes")
    @classmethod
    def _only_lowest(cls, values: tuple[SafetyClass, ...]) -> tuple[SafetyClass, ...]:
        bad = sorted(c.value for c in values if c is not SafetyClass.STANDARD_TRAINING)
        if bad:
            raise PydanticCustomError(
                "launch_class_not_auto_approvable",
                "only the lowest safety class may be approved by rule, not: {classes}",
                {"classes": ", ".join(bad)},
            )
        return _sorted_unique(values)  # type: ignore[return-value]


class PolicyBundle(DomainModel):
    """A complete, versioned policy. Identified by ``version`` and ``compute_hash()``."""

    schema_version: Literal[1] = 1
    version: BundleVersion
    description: Text = ""
    authorization: tuple[AuthorizationRule, ...] = Field(min_length=1)
    safety: SafetyPolicy
    approvals: ApprovalSettings = ApprovalSettings()
    egress: EgressSettings = EgressSettings()
    quotas: QuotaPolicy = QuotaPolicy()
    launch: LaunchPolicy = LaunchPolicy()

    @field_validator("authorization")
    @classmethod
    def _rules(cls, rules: tuple[AuthorizationRule, ...]) -> tuple[AuthorizationRule, ...]:
        ids = [r.id for r in rules]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise PydanticCustomError(
                "duplicate_rule_id", "rule IDs must be unique: {ids}", {"ids": ", ".join(dupes)}
            )
        return tuple(sorted(rules, key=lambda r: r.id))

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        safety_ids = [self.safety.for_class(c).id for c in SAFETY_FLOORS]
        all_ids = [r.id for r in self.authorization] + safety_ids
        if len(set(all_ids)) != len(all_ids):
            raise PydanticCustomError(
                "duplicate_rule_id", "safety and authorization rule IDs must be unique"
            )
        return self

    @property
    def ref(self) -> PolicyRef:
        """Version and content hash, as recorded in run manifests and decisions."""
        return PolicyRef(version=self.version, content_hash=self.compute_hash())

    def rules_for(self, action: Action) -> tuple[AuthorizationRule, ...]:
        return tuple(r for r in self.authorization if action in r.actions)


def load_bundle(text: str) -> PolicyBundle:
    """Parse a bundle from YAML text; any problem raises ``DomainValidationError``."""
    try:
        return PolicyBundle.from_yaml(text)
    except DomainValidationError as exc:
        raise DomainValidationError(
            f"invalid policy bundle: {exc.message}",
            code="invalid_policy_bundle",
            details=exc.details,
        ) from exc


def default_bundle_text() -> str:
    """The YAML source of the default bundle shipped with the package."""
    return (
        resources.files("cyberrange.policy")
        .joinpath(DEFAULT_BUNDLE_RESOURCE)
        .read_text(encoding="utf-8")
    )


def load_default_bundle() -> PolicyBundle:
    """The default bundle shipped with the package."""
    return load_bundle(default_bundle_text())
