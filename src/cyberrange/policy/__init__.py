"""Policy: roles, RBAC + ABAC, safety classes, approvals, egress and quotas (task T03).

Plan §11 (both tables), §8.1, §2 non-goals, §6.2 step 2. A pure, deterministic engine
over a versioned :class:`PolicyBundle`; every evaluation returns an explainable
:class:`PolicyDecision` (effect allow / deny / approval_required, reasons, rule IDs, the
bundle version and hash, and the hash of the evaluated input).

Entry points
    ``PolicyEngine(bundle)`` / ``PolicyEngine.default()``:
    ``authorize`` / ``require`` (role + tenant/project/site/reservation/window checks;
    default deny; range-access actions always need membership and the window),
    ``evaluate_safety`` (plan §11 class rules; ``prohibited`` always denied),
    ``evaluate_approval_request``, ``evaluate_egress`` / ``evaluate_egress_rules``
    (default deny; no default routes, broad or private-wide prefixes, reserved,
    management or cross-tenant destinations), ``evaluate_quota``, ``quota_limits()``
    and ``reservation_approval_gate()`` (shapes the inventory consumes), ``ref``.

Approvals
    ``ApprovalService`` over an ``ApprovalStore`` (``InMemoryApprovalStore``,
    ``SqliteApprovalStore``): request / approve / reject / revoke / evaluate, audited.
    No self-approval, approver role checks, one role per approver, expiry, and binding to
    the subject's content hash. ``Approval.to_record()`` gives the domain
    ``ApprovalRecord`` a run manifest carries.

Permissions and roles (T41, D10, D14)
    ``PERMISSION_CATALOG`` (one permission per action, grouped by area),
    ``PLATFORM_ROLE_PERMISSIONS``, ``RoleDefinition`` / ``RoleResolver`` for custom roles
    (never approvers: restricted permissions are rejected and approvals need ``Role``),
    ``PolicyEngine(bundle, roles)``, and ``evaluate_launch`` (lowest class within quota is
    approved by rule ``launch.auto_approve.standard_training``).

Bundles
    ``load_bundle(yaml_text)``, ``load_default_bundle()``, ``default_bundle_text()``.
    Bundles below the plan §11 floor (``SAFETY_FLOORS``), or granting a range-access
    action without reservation membership and window, are rejected at load.
"""

from cyberrange.policy.actions import (
    NON_APPROVER_ROLES,
    RANGE_ACCESS_ACTIONS,
    RULE_APPROVER_ROLES,
    SAFETY_APPROVER_ROLES,
    Action,
    Condition,
    RuleEffect,
)
from cyberrange.policy.approvals import (
    Approval,
    ApprovalRequest,
    ApprovalService,
    ApprovalStore,
    InMemoryApprovalStore,
    SqliteApprovalStore,
    approval_problem,
    evaluate_approvals,
    evaluate_request,
)
from cyberrange.policy.authorization import (
    DEFAULT_DENY_RULE,
    AuthorizationRequest,
    ResourceContext,
    evaluate_authorization,
)
from cyberrange.policy.bundle import (
    LAUNCH_RULE_STANDARD_TRAINING,
    SAFETY_FLOORS,
    ApprovalSettings,
    AuthorizationRule,
    EgressSettings,
    LaunchPolicy,
    PolicyBundle,
    ProjectQuota,
    QuotaPolicy,
    SafetyClassRule,
    SafetyPolicy,
    SafetyRequirement,
    TenantQuota,
    default_bundle_text,
    load_bundle,
    load_default_bundle,
)
from cyberrange.policy.catalog import (
    PERMISSION_CATALOG,
    PLATFORM_ROLE_PERMISSIONS,
    NoCustomRoles,
    PermissionSpec,
    RoleDefinition,
    RoleResolver,
    StaticRoleResolver,
    actions_for,
    catalog_by_area,
    permission_for,
    restricted_permissions,
    role_permissions,
)
from cyberrange.policy.decision import DecisionKind, Effect, PolicyDecision
from cyberrange.policy.egress import (
    EgressContext,
    EgressRequest,
    allowance_problems,
    evaluate_egress,
    evaluate_egress_rules,
    prefix_problems,
)
from cyberrange.policy.engine import PolicyEngine, decision_audit_event
from cyberrange.policy.launch import evaluate_launch
from cyberrange.policy.quotas import (
    BundleApprovalGate,
    BundleQuotaLimits,
    QuotaQuery,
    evaluate_quota,
    role_limit,
)
from cyberrange.policy.safety import SafetyContext, evaluate_safety

__all__ = [
    "DEFAULT_DENY_RULE",
    "LAUNCH_RULE_STANDARD_TRAINING",
    "NON_APPROVER_ROLES",
    "PERMISSION_CATALOG",
    "PLATFORM_ROLE_PERMISSIONS",
    "RANGE_ACCESS_ACTIONS",
    "RULE_APPROVER_ROLES",
    "SAFETY_APPROVER_ROLES",
    "SAFETY_FLOORS",
    "Action",
    "Approval",
    "ApprovalRequest",
    "ApprovalService",
    "ApprovalSettings",
    "ApprovalStore",
    "AuthorizationRequest",
    "AuthorizationRule",
    "BundleApprovalGate",
    "BundleQuotaLimits",
    "Condition",
    "DecisionKind",
    "Effect",
    "EgressContext",
    "EgressRequest",
    "EgressSettings",
    "InMemoryApprovalStore",
    "LaunchPolicy",
    "NoCustomRoles",
    "PermissionSpec",
    "PolicyBundle",
    "PolicyDecision",
    "PolicyEngine",
    "ProjectQuota",
    "QuotaPolicy",
    "QuotaQuery",
    "ResourceContext",
    "RoleDefinition",
    "RoleResolver",
    "RuleEffect",
    "SafetyClassRule",
    "SafetyContext",
    "SafetyPolicy",
    "SafetyRequirement",
    "SqliteApprovalStore",
    "StaticRoleResolver",
    "TenantQuota",
    "actions_for",
    "allowance_problems",
    "approval_problem",
    "catalog_by_area",
    "decision_audit_event",
    "default_bundle_text",
    "evaluate_approvals",
    "evaluate_authorization",
    "evaluate_egress",
    "evaluate_egress_rules",
    "evaluate_launch",
    "evaluate_quota",
    "evaluate_request",
    "evaluate_safety",
    "load_bundle",
    "load_default_bundle",
    "permission_for",
    "prefix_problems",
    "restricted_permissions",
    "role_limit",
    "role_permissions",
]
