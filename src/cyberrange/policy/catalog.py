"""Permission catalog, platform roles and custom roles (decision D10, plan §8.1, §11).

The catalog is the fixed vocabulary custom roles are composed from. Every
:class:`~cyberrange.policy.actions.Action` maps to exactly one :class:`Permission`, grouped
by area and described. Bundle loading checks that every permission a rule names is in the
catalog (fail closed).

Role resolution
    * The plan §8.1/§11 range roles (:class:`~cyberrange.domain.Role`) are resolved by the
      engine itself from the bundle's rules and can never be redefined.
    * The platform roles (:class:`~cyberrange.domain.PlatformRole`) are resolved by the engine
      from :data:`PLATFORM_ROLE_PERMISSIONS`; also immutable.
    * Any other role identifier is a custom role, resolved through an injected
      :class:`RoleResolver` (T48 stores them). An unresolvable role grants nothing.

Evaluation of a permission
    A role that holds a permission (platform or custom) is allowed the permission's action
    under the *strictest* conditions of the bundle's allow rules for it: the union of their
    conditions, so a rule that is scoped to reservation members for one role is never
    widened by another role's wider rule. An ``approval_required`` rule still requires its
    approvers. Because platform and custom roles go through this one path, a custom role
    with the same permissions as a platform role decides exactly as that role does.

Approver powers
    Permissions marked ``restricted`` (approving, publishing, lifting a quarantine) cannot be
    placed in a custom role and are absent from every platform role. Safety and run
    approvals need ``Role`` approvers (plan §11), which a custom or platform role is not, so
    no such role can ever satisfy them; the prohibited class has no approval at all.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Protocol, Self, runtime_checkable

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    Name,
    Permission,
    PlatformRole,
    Role,
    RoleRef,
    Text,
    is_builtin_role,
)
from cyberrange.policy.actions import RANGE_ACCESS_ACTIONS, Action


class PermissionSpec(DomainModel):
    """One catalog entry."""

    id: Permission
    area: Name
    action: Action | None
    """The policy action this permission governs; ``None`` for a permission that a service
    enforces itself (the node definition registry's), which no bundle rule can name."""
    description: Text
    restricted: bool = False
    """Approver-grade: reserved to built-in roles, never grantable to a custom role."""


def _spec(
    area: str, action: Action, description: str, *, restricted: bool = False
) -> PermissionSpec:
    return PermissionSpec(
        id=action.value, area=area, action=action, description=description, restricted=restricted
    )


DEFINITION_MANAGE = "definition.manage"
"""Register, submit, deprecate, export and import node definitions; see their ``iac/``."""
DEFINITION_APPROVE = "definition.approve"
"""Approve a node definition version (approver-grade; by someone other than its author)."""
USER_MANAGE = "user.manage"
"""Invite, edit, disable and enable users, reset credentials and end sessions (T40, T48)."""
ROLE_VIEW = "role.view"
"""View custom roles, role assignments and effective permissions (T48)."""
ROLE_MANAGE = "role.manage"
"""Create, change and delete custom roles (T48); only from permissions the caller holds."""
ROLE_ASSIGN = "role.assign"
"""Assign and revoke roles (T48); only roles whose permissions the caller holds."""
CONNECTION_USE = "connection.use"
"""Select a saved connection for a launch; reads only its name and type (T46)."""
CONNECTION_MANAGE = "connection.manage"
"""Create, change, test, rotate, disable and delete saved connections (T46)."""
INTEGRATION_VIEW = "integration.view"
"""Read the health of the integrations the caller's tenant may see (T50)."""
INTEGRATION_MANAGE = "integration.manage"
"""Check an integration now and put it in or out of maintenance mode (T50)."""
VPN_SESSION_VIEW = "vpn.session.view"
"""List the VPN sessions of the caller's tenant's instances (T56)."""
VPN_SESSION_REVOKE = "vpn.session.revoke"
"""Revoke a single VPN session of the caller's tenant (T56)."""
KNOWLEDGE_VIEW = "knowledge.view"
"""Browse, search and read the knowledge center entries the caller's audience reaches (T55)."""
KNOWLEDGE_PUBLISH = "knowledge.publish"
"""Publish an approved scenario revision as a library entry and add versions, demo scripts,
videos and attachments to entries the caller may edit (T55)."""
KNOWLEDGE_MANAGE = "knowledge.manage"
"""Curate the library: publish to the platform audience, and unpublish, re-share and change any
entry of the caller's own tenant (T55)."""
DASHBOARD_VIEW = "dashboard.view"
"""Read the live operations dashboard summary and its change stream (T59)."""
SETTINGS_VIEW = "settings.view"
"""Read platform settings, the configuration catalog and environment or restart status (T70)."""
SETTINGS_MANAGE = "settings.manage"
"""Change and reset platform settings (approver-grade; T70)."""
VIRTUALIZATION_VIEW = "virtualization.view"
"""Read the Virtualization dashboard and widgets within visibility rules (T70, T75-T80)."""
VIRTUALIZATION_MANAGE = "virtualization.manage"
"""Add, change, poll, disable and delete virtualization platforms (approver-grade; T70, T75)."""
SECRET_WRITE = "secret.write"
"""Enter a write-only credential into the encrypted secret store (approver-grade; T70, T72)."""


def _service_spec(
    area: str, permission: str, description: str, *, restricted: bool = False
) -> PermissionSpec:
    """A permission enforced by a service rather than through a policy action."""
    return PermissionSpec(
        id=permission, area=area, action=None, description=description, restricted=restricted
    )


_SPECS: tuple[PermissionSpec, ...] = (
    _spec("catalog", Action.CATALOG_VIEW, "Browse the component catalog and templates."),
    _spec(
        "catalog",
        Action.TEMPLATE_PUBLISH,
        "Publish a topology template for others to use.",
        restricted=True,
    ),
    _spec("topology", Action.TOPOLOGY_VIEW, "View topologies and their revisions."),
    _spec("topology", Action.TOPOLOGY_EDIT, "Edit a topology draft."),
    _spec("topology", Action.TOPOLOGY_SUBMIT, "Submit a topology revision for approval."),
    _spec("topology", Action.TOPOLOGY_APPROVE, "Approve a topology revision.", restricted=True),
    _spec("reservation", Action.RESERVATION_CREATE, "Request a reservation."),
    _spec("reservation", Action.RESERVATION_VIEW, "View reservations."),
    _spec("reservation", Action.RESERVATION_APPROVE, "Approve a reservation.", restricted=True),
    _spec("reservation", Action.RESERVATION_CANCEL, "Cancel a reservation."),
    _spec("reservation", Action.RESERVATION_EXTEND, "Extend a reservation window."),
    _spec("range", Action.RANGE_VIEW, "View ranges and their state."),
    _spec("range", Action.RANGE_PROVISION, "Provision a range for a reservation."),
    _spec("range", Action.RANGE_CONNECT, "Connect to a range through the access plane."),
    _spec("range", Action.RANGE_RESET, "Reset a range to its baseline."),
    _spec("range", Action.RANGE_TEARDOWN, "Tear a range down."),
    _spec("range", Action.RANGE_RECONCILE, "Reconcile a range with its recorded manifest."),
    _spec("testcase", Action.TESTCASE_VIEW, "View test cases."),
    _spec("testcase", Action.TESTCASE_AUTHOR, "Author or revise a test case."),
    _spec("testcase", Action.TESTCASE_RESOLVE, "Resolve a test case into a stimulus plan."),
    _spec("run", Action.RUN_CREATE, "Create a run."),
    _spec("run", Action.RUN_APPROVE, "Approve a run (plan §11 approvers).", restricted=True),
    _spec("run", Action.RUN_START, "Start an approved run."),
    _spec("run", Action.RUN_VIEW, "View runs."),
    _spec("run", Action.RUN_EMERGENCY_STOP, "Emergency-stop a run."),
    _spec("evidence", Action.EVIDENCE_VIEW, "View evidence and scorecards."),
    _spec("evidence", Action.EVIDENCE_EXPORT, "Export an evidence package."),
    _spec("evidence", Action.EVIDENCE_RECOVER, "Recover evidence after a failure."),
    _spec("access", Action.ACCESS_REQUEST, "Request range access."),
    _spec("access", Action.ACCESS_REVOKE, "Revoke range access."),
    _spec(
        "access",
        Action.ACCESS_QUARANTINE_LIFT,
        "Lift an emergency access quarantine.",
        restricted=True,
    ),
    _spec("access", Action.VENDOR_MANAGEMENT_ACCESS, "Vendor access to a DUT management boundary."),
    _spec("poc", Action.POC_CHARTER_CREATE, "Create a POC charter."),
    _spec("poc", Action.POC_CHARTER_APPROVE, "Approve a POC charter.", restricted=True),
    _spec("poc", Action.POC_CHARTER_VIEW, "View POC charters."),
    _spec("poc", Action.POC_SESSION_ATTEST, "Attest what a POC session's gates rely on."),
    _spec("governance", Action.AUDIT_VIEW, "View the audit trail."),
    _spec("governance", Action.POLICY_VIEW, "View the active policy bundle."),
    _spec("governance", Action.QUOTA_VIEW, "View quotas and usage."),
    _service_spec(
        "definition",
        DEFINITION_MANAGE,
        "Register, submit, deprecate, export and import node definitions and see their IaC.",
    ),
    _service_spec(
        "definition",
        DEFINITION_APPROVE,
        "Approve a node definition version (never its own author).",
        restricted=True,
    ),
    _service_spec(
        "administration",
        USER_MANAGE,
        "Invite, edit, disable and enable users, reset credentials and end sessions.",
    ),
    _service_spec(
        "administration",
        ROLE_VIEW,
        "View custom roles, role assignments and effective permissions.",
    ),
    _service_spec(
        "administration",
        ROLE_MANAGE,
        "Create, change and delete custom roles (only from permissions the caller holds).",
    ),
    _service_spec(
        "administration",
        ROLE_ASSIGN,
        "Assign and revoke roles (only roles whose permissions the caller holds).",
    ),
    _service_spec(
        "connection",
        CONNECTION_USE,
        "Select a saved connection for a launch (reads only its name and type).",
    ),
    _service_spec(
        "connection",
        CONNECTION_MANAGE,
        "Create, change, test, rotate, disable and delete saved connections.",
    ),
    _service_spec(
        "integration",
        INTEGRATION_VIEW,
        "Read the health of integrations (status, last check, latency, history).",
    ),
    _service_spec(
        "integration",
        INTEGRATION_MANAGE,
        "Check an integration now and set or clear its maintenance mode.",
    ),
    _service_spec(
        "vpn",
        VPN_SESSION_VIEW,
        "List VPN sessions (user, instance, connected since, last seen) of the tenant.",
    ),
    _service_spec(
        "vpn",
        VPN_SESSION_REVOKE,
        "Revoke a single VPN session of the tenant.",
    ),
    _service_spec(
        "knowledge",
        KNOWLEDGE_VIEW,
        "Browse, search and read knowledge center entries the caller's audience reaches.",
    ),
    _service_spec(
        "knowledge",
        KNOWLEDGE_PUBLISH,
        "Publish an approved scenario revision as a library entry; add versions, scripts, "
        "videos and attachments to entries the caller may edit.",
    ),
    _service_spec(
        "knowledge",
        KNOWLEDGE_MANAGE,
        "Curate the library: publish to the platform audience; unpublish, re-share and "
        "change any entry of the caller's tenant.",
    ),
    _service_spec(
        "dashboard",
        DASHBOARD_VIEW,
        "Read the live operations dashboard summary and its change stream.",
    ),
    _service_spec(
        "settings",
        SETTINGS_VIEW,
        "Read platform settings, the configuration catalog and environment or restart status.",
    ),
    _service_spec(
        "settings",
        SETTINGS_MANAGE,
        "Change and reset platform settings (approver-grade).",
        restricted=True,
    ),
    _service_spec(
        "virtualization",
        VIRTUALIZATION_VIEW,
        "Read the Virtualization dashboard and widgets within tenant and platform visibility.",
    ),
    _service_spec(
        "virtualization",
        VIRTUALIZATION_MANAGE,
        "Add, change, poll, disable and delete virtualization platforms (approver-grade).",
        restricted=True,
    ),
    _service_spec(
        "secret",
        SECRET_WRITE,
        "Enter a write-only credential version into the encrypted secret store (approver-grade).",
        restricted=True,
    ),
)

PERMISSION_CATALOG: Mapping[str, PermissionSpec] = MappingProxyType(
    {spec.id: spec for spec in sorted(_SPECS, key=lambda s: (s.area, s.id))}
)
"""Permission identifier -> spec, ordered by area then identifier."""

_ACTION_SPECS = tuple(spec for spec in _SPECS if spec.action is not None)
_BY_ACTION: Mapping[Action, PermissionSpec] = MappingProxyType(
    {spec.action: spec for spec in _ACTION_SPECS if spec.action is not None}
)

if len(_BY_ACTION) != len(_ACTION_SPECS) or set(_BY_ACTION) != set(Action):  # pragma: no cover
    raise RuntimeError("the permission catalog must map every action to exactly one permission")


def permission_for(action: Action) -> str:
    """The one catalog permission that governs ``action``."""
    return _BY_ACTION[action].id


def actions_for(permission: str) -> tuple[Action, ...]:
    """The actions a catalog permission governs (none for a service-enforced permission);
    unknown permissions raise (fail closed)."""
    spec = PERMISSION_CATALOG.get(permission)
    if spec is None:
        raise DomainValidationError(f"unknown permission {permission!r}", code="unknown_permission")
    return () if spec.action is None else (spec.action,)


def catalog_by_area() -> dict[str, tuple[PermissionSpec, ...]]:
    """The catalog grouped by area (sorted)."""
    areas: dict[str, list[PermissionSpec]] = {}
    for spec in PERMISSION_CATALOG.values():
        areas.setdefault(spec.area, []).append(spec)
    return {area: tuple(specs) for area, specs in sorted(areas.items())}


def unknown_permissions(permissions: Iterable[str]) -> tuple[str, ...]:
    """The given permissions that the catalog lacks, sorted."""
    return tuple(sorted({p for p in permissions if p not in PERMISSION_CATALOG}))


def restricted_permissions() -> frozenset[str]:
    """Approver-grade permissions: built-in roles only."""
    return frozenset(p for p, spec in PERMISSION_CATALOG.items() if spec.restricted)


def _perms(*actions: Action) -> frozenset[str]:
    return frozenset(permission_for(a) for a in actions)


_DASHBOARD_VIEW = frozenset({DASHBOARD_VIEW})
_VIEWER = _perms(Action.CATALOG_VIEW, Action.TOPOLOGY_VIEW, Action.TESTCASE_VIEW) | _DASHBOARD_VIEW

_DEFINITION_MANAGE = frozenset({DEFINITION_MANAGE})
_CONNECTION_USE = frozenset({CONNECTION_USE})
_INTEGRATION_VIEW = frozenset({INTEGRATION_VIEW})
_VPN_VIEW = frozenset({VPN_SESSION_VIEW})
_KNOWLEDGE_VIEW = frozenset({KNOWLEDGE_VIEW})
_KNOWLEDGE_PUBLISH = frozenset({KNOWLEDGE_VIEW, KNOWLEDGE_PUBLISH})
_KNOWLEDGE_CURATE = frozenset({KNOWLEDGE_VIEW, KNOWLEDGE_PUBLISH, KNOWLEDGE_MANAGE})

PLATFORM_ROLE_PERMISSIONS: Mapping[PlatformRole, frozenset[str]] = MappingProxyType(
    {
        # Read-only access to definitions.
        PlatformRole.VIEWER: _VIEWER | _KNOWLEDGE_VIEW,
        # Authors topologies and test cases; submitting is not approving.
        PlatformRole.SCENARIO_AUTHOR: _VIEWER
        | _perms(Action.TOPOLOGY_EDIT, Action.TOPOLOGY_SUBMIT, Action.TESTCASE_AUTHOR)
        | _DEFINITION_MANAGE
        | _CONNECTION_USE
        | _KNOWLEDGE_PUBLISH,
        # Curates test-case and catalog knowledge, and the library (T55).
        PlatformRole.KNOWLEDGE_CURATOR: _VIEWER
        | _perms(Action.TESTCASE_AUTHOR)
        | _KNOWLEDGE_CURATE,
        # Administers the platform: everything except approver-grade permissions and the
        # actions that reach into a range (those stay with range roles and membership) -
        # plus the service-enforced approver-grade platform administration permissions
        # (definition approval, platform settings, virtualization platforms, credential entry).
        PlatformRole.PLATFORM_ADMIN: frozenset(
            p
            for p, spec in PERMISSION_CATALOG.items()
            if not spec.restricted and spec.action not in RANGE_ACCESS_ACTIONS
        )
        | {DEFINITION_APPROVE, SETTINGS_MANAGE, VIRTUALIZATION_MANAGE, SECRET_WRITE},
    }
)
"""Documented permission sets of the platform roles (immutable). Platform roles never gain
safety, run, topology, reservation or POC approver powers; those stay with the range
approver roles."""

RANGE_ROLE_PERMISSIONS: Mapping[Role, frozenset[str]] = MappingProxyType(
    {
        Role.TEMPLATE_OWNER: _DEFINITION_MANAGE
        | _CONNECTION_USE
        | _KNOWLEDGE_PUBLISH
        | _DASHBOARD_VIEW,
        Role.SECURITY_APPROVER: frozenset({DEFINITION_APPROVE}),
        # The roles that launch and observe ranges select connections for a launch (T46),
        # read the library (T55), view VPN sessions (T56) and read the dashboard (T59).
        Role.TRAINER: _CONNECTION_USE
        | _INTEGRATION_VIEW
        | _VPN_VIEW
        | _KNOWLEDGE_VIEW
        | _DASHBOARD_VIEW,
        Role.RANGE_OPERATOR: _CONNECTION_USE
        | _INTEGRATION_VIEW
        | _VPN_VIEW
        | _KNOWLEDGE_VIEW
        | _DASHBOARD_VIEW
        | frozenset({VIRTUALIZATION_VIEW}),
        Role.EVALUATOR: _DASHBOARD_VIEW,
        Role.AUDITOR: _DASHBOARD_VIEW,
        # A tenant administrator administers its own tenant's users, role assignments and
        # connections, curates its library, reads its tenant's dashboard and provisioned VMs,
        # and writes credentials inside its tenant's own namespace (A4.8).
        Role.TENANT_ADMIN: frozenset(
            {
                USER_MANAGE,
                ROLE_VIEW,
                ROLE_ASSIGN,
                CONNECTION_USE,
                CONNECTION_MANAGE,
                INTEGRATION_VIEW,
                INTEGRATION_MANAGE,
                VPN_SESSION_VIEW,
                VPN_SESSION_REVOKE,
                KNOWLEDGE_VIEW,
                KNOWLEDGE_PUBLISH,
                KNOWLEDGE_MANAGE,
                DASHBOARD_VIEW,
                VIRTUALIZATION_VIEW,
                SECRET_WRITE,
            }
        ),
    }
)
"""Catalog permissions that range roles hold in addition to what the bundle rules grant them.
Limited to service-enforced permissions (node definitions, tenant administration): range
roles otherwise act only through bundle rules, so :func:`role_permissions` still omits them."""


def range_role_permissions(roles: Iterable[str]) -> frozenset[str]:
    """The service-enforced permissions held through range roles among ``roles``."""
    held: set[str] = set()
    for role in roles:
        try:
            held |= RANGE_ROLE_PERMISSIONS.get(Role(role), frozenset())
        except ValueError:
            continue
    return frozenset(held)


class RoleDefinition(DomainModel):
    """A custom role: an identifier and a set of catalog permissions."""

    id: RoleRef
    description: Text = ""
    tenant: Name | None = None
    """If set, the role applies only to principals of that tenant."""
    permissions: tuple[Permission, ...] = Field(min_length=1)

    @field_validator("permissions")
    @classmethod
    def _sorted(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(sorted(set(values)))

    @model_validator(mode="after")
    def _valid(self) -> Self:
        if is_builtin_role(self.id):
            raise PydanticCustomError(
                "builtin_role_immutable",
                "{role} is a built-in role and cannot be defined or changed",
                {"role": self.id},
            )
        unknown = unknown_permissions(self.permissions)
        if unknown:
            raise PydanticCustomError(
                "unknown_permission",
                "permissions not in the catalog: {perms}",
                {"perms": ", ".join(unknown)},
            )
        restricted = sorted(set(self.permissions) & restricted_permissions())
        if restricted:
            raise PydanticCustomError(
                "restricted_permission",
                "approver-grade permissions are reserved to built-in roles: {perms}",
                {"perms": ", ".join(restricted)},
            )
        return self


@runtime_checkable
class RoleResolver(Protocol):
    """Supplies custom role definitions (T48 stores them). Built-ins never reach it."""

    def resolve(self, role: str, *, tenant: str) -> RoleDefinition | None:
        """The definition of custom role ``role`` for ``tenant``, or ``None`` if unknown."""
        ...


class StaticRoleResolver:
    """An in-memory :class:`RoleResolver` over a fixed set of definitions."""

    def __init__(self, definitions: Iterable[RoleDefinition] = ()) -> None:
        self._by_id = {d.id: d for d in definitions}

    def resolve(self, role: str, *, tenant: str) -> RoleDefinition | None:
        definition = self._by_id.get(role)
        if definition is None or (definition.tenant not in (None, tenant)):
            return None
        return definition


class NoCustomRoles:
    """The default resolver: no custom roles exist."""

    def resolve(self, role: str, *, tenant: str) -> RoleDefinition | None:
        return None


def role_permissions(
    roles: Iterable[str], *, tenant: str, resolver: RoleResolver
) -> dict[str, frozenset[str]]:
    """Catalog permissions held through each platform or custom role (range roles act through
    bundle rules, not permissions, and are omitted). Built-in roles are never sent to the
    resolver; a definition that does not match the request or is invalid grants nothing."""
    held: dict[str, frozenset[str]] = {}
    for role in sorted(set(roles)):
        if role in set(PlatformRole):
            held[role] = PLATFORM_ROLE_PERMISSIONS[PlatformRole(role)]
        elif is_builtin_role(role):
            continue
        else:
            definition = resolver.resolve(role, tenant=tenant)
            if definition is None or definition.id != role:
                continue
            if definition.tenant not in (None, tenant):
                continue
            try:
                # Re-validate: a resolver is outside the engine's control.
                checked = RoleDefinition.model_validate(definition.model_dump())
            except ValidationError:
                continue
            held[role] = frozenset(checked.permissions)
    return held
