"""The connection service (task T46; decisions D11, D13).

Saved connections to external systems, with credentials held only as ``secret://`` references.

Visibility and rights (invariants 13, 15, 16)
    * ``connection.manage`` creates, changes, tests, rotates, disables and deletes **tenant**
      connections of the caller's own tenant; platform connections need the platform
      administrator role. ``connection.use`` selects a connection for a launch. A holder of
      use only reads **id, name and type** of a connection and nothing else.
    * A tenant sees its own connections plus platform connections shared with it. Anything
      else is a ``connection_not_found`` identical to a missing one.
    * The credential value is never read except through :meth:`ConnectionService.target_for`
      (handed to an adapter as a callable) and the rotation check; it is never stored,
      returned, logged or put in an audit event or error.

Secret reference namespaces (review findings 4 and 7)
    The store maps a reference to a variable / file name lossily (upper-case, every run of
    non-alphanumerics becomes ``_``), so namespaces are enforced on an injective subset: a
    connection reference is ``secret://`` plus ``/``-separated segments, each non-empty
    ``[a-z0-9]+`` (no ``.``, ``..``, empty, hyphen or underscore segments). Such a reference
    and its store key determine each other.
    A tenant connection may only reference ``secret://tenants/<tenant segment>/<name>...``
    where the segment is :func:`~cyberrange.connections.secrets.tenant_segment` of its tenant
    (the ID itself when it is ``[a-z0-9]+``, else ``h`` + the hex of its UTF-8 bytes, so
    ``acme``, ``acme-x`` and ``acme_x`` are unrelated namespaces); a platform connection may
    only reference anything whose first segment is not ``tenants`` (and whose store key does
    not start ``CR_SECRET_TENANTS_``). Anything else is refused with exactly the error a
    missing reference gives (``secret_unresolved``): no resolve oracle, and one tenant's
    credential can never be sent to an endpoint another tenant chose.

Disabled connections fail closed for **new** launches (:meth:`select_for_launch`,
:meth:`target_for` with ``new_launch=True``) with a clear reason, while
:meth:`target_for` with ``new_launch=False`` still serves teardown of existing instances.

Rotation moves a connection to the next secret version after proving the new version
resolves; :meth:`Connection.reference` pins the version in force when an operation starts, and
``target_for`` resolves exactly that version, so a running operation finishes with the version
it started with.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from cyberrange.adapters import (
    Adapter,
    ConnectionRef,
    ProbeReason,
    ProbeResult,
    ProbeTarget,
)
from cyberrange.connections.errors import (
    ConnectionDisabledError,
    ConnectionInUseError,
    ConnectionPermissionError,
    SecretUnresolvedError,
)
from cyberrange.connections.models import (
    Connection,
    ConnectionScope,
    ConnectionStatus,
    CredentialVersion,
)
from cyberrange.connections.probe import failure, run_probe
from cyberrange.connections.secrets import (
    TENANT_NAMESPACE,
    SecretStore,
    reference_segments,
    secret_variable,
    tenant_segment,
    unresolved_reference,
)
from cyberrange.connections.store import ConnectionStore
from cyberrange.connections.types import ConnectionTypeRegistry
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    PlatformRole,
    Principal,
    SecretRef,
)
from cyberrange.policy import NoCustomRoles, RoleResolver, role_permissions
from cyberrange.policy.catalog import CONNECTION_MANAGE, CONNECTION_USE, range_role_permissions

MAX_SHARED_TENANTS = 100


@runtime_checkable
class ConnectionPermissions(Protocol):
    def holds(self, principal: Principal, permission: str) -> bool: ...


class CatalogConnectionPermissions:
    """``connection.use`` / ``connection.manage`` as catalog permissions (T48): held through a
    platform role, a custom role the ``resolver`` knows (the app's role source), or a range
    role's service-enforced grants (``tenant_admin`` manages; the roles that launch ranges
    use). An unknown role holds nothing."""

    def __init__(self, resolver: RoleResolver | None = None) -> None:
        self._resolver: RoleResolver = resolver or NoCustomRoles()

    def holds(self, principal: Principal, permission: str) -> bool:
        if permission in range_role_permissions(principal.roles):
            return True
        held = role_permissions(principal.roles, tenant=principal.tenant, resolver=self._resolver)
        return any(permission in perms for perms in held.values())


@dataclass(frozen=True)
class ConnectionUsage:
    """One thing that refers to a connection (a scenario, an instance, a node definition)."""

    kind: str
    id: str
    name: str
    tenant: str | None = None


@runtime_checkable
class UsageIndex(Protocol):
    def usages(self, connection_id: str) -> Iterable[ConnectionUsage]: ...


class CompositeUsageIndex:
    """Usage from every registered provider (scenarios T47, instances T53, definitions T43
    each register theirs)."""

    def __init__(self) -> None:
        self._providers: list[Callable[[str], Iterable[ConnectionUsage]]] = []

    def register(self, provider: Callable[[str], Iterable[ConnectionUsage]]) -> None:
        self._providers.append(provider)

    def usages(self, connection_id: str) -> tuple[ConnectionUsage, ...]:
        found = [u for provider in self._providers for u in provider(connection_id)]
        return tuple(sorted(found, key=lambda u: (u.kind, u.name, u.id)))


_DENIED_MANAGE = {"permission": CONNECTION_MANAGE, "rule_ids": [f"permission.{CONNECTION_MANAGE}"]}
_CONNECTION_ID = re.compile(r"^con_[A-Za-z0-9]{1,64}$")


_SENTINEL = SecretRef.parse({"ref": "secret://cyberrange-namespace-check/none"})


def _not_found() -> NotFoundError:
    return NotFoundError("connection not found", code="connection_not_found", details={})


class ConnectionService:
    def __init__(
        self,
        *,
        store: ConnectionStore,
        types: ConnectionTypeRegistry,
        secrets: SecretStore,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        permissions: ConnectionPermissions | None = None,
        usage: UsageIndex | None = None,
        adapters: Mapping[str, Adapter] | None = None,
    ) -> None:
        self.store = store
        self.types = types
        self.secrets = secrets
        self.clock = clock
        self.ids = ids
        self.audit = audit
        self.permissions: ConnectionPermissions = permissions or CatalogConnectionPermissions()
        self.usage: UsageIndex = usage or CompositeUsageIndex()
        self.adapters: Mapping[str, Adapter] = adapters if adapters is not None else {}

    def register_probe(self, connection_type: str, adapter: Adapter) -> None:
        """Register the adapter whose ``probe()`` tests connections of ``connection_type``
        (composition time; a type is registered once). Nothing is probed by registering."""
        if connection_type in self.adapters:
            raise ConflictError(
                "a probe adapter is already registered for this connection type",
                code="probe_registered",
                details={"connection_type": connection_type},
            )
        self.adapters = {**self.adapters, connection_type: adapter}

    # ------------------------------------------------------------------ rights

    def can_manage(self, principal: Principal) -> bool:
        return self.permissions.holds(principal, CONNECTION_MANAGE)

    def can_use(self, principal: Principal) -> bool:
        return self.can_manage(principal) or self.permissions.holds(principal, CONNECTION_USE)

    def require_use(self, principal: Principal) -> None:
        """Refuse (audited) a caller who may neither use nor manage connections."""
        self._require(principal, CONNECTION_USE, "view")

    def require_manage(self, principal: Principal) -> None:
        """Refuse (audited) a caller without ``connection.manage``."""
        self._require(principal, CONNECTION_MANAGE, "manage")

    def _is_platform_admin(self, principal: Principal) -> bool:
        return PlatformRole.PLATFORM_ADMIN.value in principal.roles

    def _require(self, principal: Principal, permission: str, action: str) -> None:
        allowed = (
            self.can_manage(principal)
            if permission == CONNECTION_MANAGE
            else self.can_use(principal)
        )
        if not allowed:
            self._emit(principal, f"connection.{action}", "-", AuditOutcome.DENIED, None)
            raise ConnectionPermissionError(
                f"the {permission} permission is required",
                details={"permission": permission, "rule_ids": [f"permission.{permission}"]},
            )

    def _visible(self, principal: Principal, connection_id: str) -> Connection:
        """The connection if the caller's tenant may see it, else the one 404."""
        if not _CONNECTION_ID.match(connection_id):
            raise _not_found()
        try:
            connection = self.store.get(connection_id)
        except NotFoundError:
            raise _not_found() from None
        if connection.usable_by(principal.tenant):
            return connection
        if connection.scope is ConnectionScope.PLATFORM and self._is_platform_admin(principal):
            return connection
        raise _not_found()

    def _check_namespace(self, scope: ConnectionScope, tenant: str | None, ref: SecretRef) -> None:
        """Refuse a reference outside the connection's namespace like a missing one.

        Checked on the segments of the reference (charset ``[a-z0-9]+`` only, so the store
        key is injective) and, for platform connections, also on the store key itself."""
        segments = reference_segments(ref)
        if segments is None:
            allowed = False
        elif scope is ConnectionScope.TENANT:
            allowed = (
                tenant is not None
                and len(segments) >= 3
                and segments[:2] == (TENANT_NAMESPACE, tenant_segment(tenant))
            )
        else:
            allowed = segments[0] != TENANT_NAMESPACE and not secret_variable(ref).startswith(
                f"CR_SECRET_{TENANT_NAMESPACE.upper()}_"
            )
        if not allowed:
            # Same answer as a missing reference from the configured store: ask it about a
            # reference nobody provisioned and reuse its reason text.
            try:
                self.secrets.resolve(_SENTINEL, 1)
                reason = "variable is not set"
            except SecretUnresolvedError as exc:
                reason = str(exc.details.get("reason", "variable is not set"))
            raise unresolved_reference(ref, 1, reason)

    def _managed(self, principal: Principal, connection_id: str, action: str) -> Connection:
        """A connection the caller may manage (rights, then visibility)."""
        self._require(principal, CONNECTION_MANAGE, action)
        connection = self._visible(principal, connection_id)
        if connection.scope is ConnectionScope.PLATFORM and not self._is_platform_admin(principal):
            self._emit(principal, f"connection.{action}", connection.id, AuditOutcome.DENIED, None)
            raise ConnectionPermissionError(
                "platform connections are managed by platform administrators",
                details={
                    "permission": CONNECTION_MANAGE,
                    "rule_ids": [f"permission.{CONNECTION_MANAGE}"],
                },
            )
        return connection

    # ------------------------------------------------------------------- audit

    def _emit(
        self,
        principal: Principal,
        action: str,
        subject: str,
        outcome: AuditOutcome,
        details: Mapping[str, Any] | None,
    ) -> None:
        self.audit.emit(
            AuditEvent.new(
                clock=self.clock,
                ids=self.ids,
                actor=principal.id,
                action=action,
                subject_type="connection",
                subject_id=subject,
                tenant=principal.tenant,
                correlation_id=self.ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    # ------------------------------------------------------------------- reads

    def list_for(self, principal: Principal) -> tuple[tuple[Connection, bool], ...]:
        """``(connection, may_manage)`` for every connection the caller's tenant may see.

        Platform administrators also see every platform connection. Empty for a caller who
        may neither use nor manage connections (never an error that hints at content)."""
        if not self.can_use(principal):
            return ()
        manage = self.can_manage(principal)
        platform_admin = self._is_platform_admin(principal)
        out: list[tuple[Connection, bool]] = []
        for connection in self.store.list_all():
            if connection.scope is ConnectionScope.TENANT:
                if connection.tenant == principal.tenant:
                    out.append((connection, manage))
            elif platform_admin:
                out.append((connection, manage))
            elif connection.usable_by(principal.tenant):
                out.append((connection, False))
        return tuple(out)

    def get(self, principal: Principal, connection_id: str) -> tuple[Connection, bool]:
        """``(connection, may_manage)``; the caller needs use or manage rights."""
        self._require(principal, CONNECTION_USE, "view")
        connection = self._visible(principal, connection_id)
        return connection, self._may_manage(principal, connection)

    def _may_manage(self, principal: Principal, connection: Connection) -> bool:
        if not self.can_manage(principal):
            return False
        if connection.scope is ConnectionScope.PLATFORM:
            return self._is_platform_admin(principal)
        return connection.managed_by_tenant(principal.tenant)

    def usage_of(self, principal: Principal, connection_id: str) -> tuple[ConnectionUsage, ...]:
        connection = self._managed(principal, connection_id, "usage")
        found = self.usage.usages(connection.id)
        if connection.scope is ConnectionScope.PLATFORM and not self._is_platform_admin(principal):
            found = tuple(u for u in found if u.tenant == principal.tenant)
        return tuple(found)

    # ------------------------------------------------------------------ create

    def _scope_for(self, principal: Principal, scope: ConnectionScope) -> str | None:
        if scope is ConnectionScope.PLATFORM:
            if not self._is_platform_admin(principal):
                self._emit(principal, "connection.create", "-", AuditOutcome.DENIED, None)
                raise ConnectionPermissionError(
                    "platform connections are managed by platform administrators",
                    details={
                        "permission": CONNECTION_MANAGE,
                        "rule_ids": [f"permission.{CONNECTION_MANAGE}"],
                    },
                )
            return None
        return principal.tenant

    def _settings(
        self, connection_type: str, endpoint: str | None, settings: Mapping[str, Any]
    ) -> tuple[str | None, dict[str, str | int | bool]]:
        requirement = self.types.get(connection_type)
        values = dict(settings)
        endpoint_spec = requirement.endpoint_setting
        if endpoint is not None:
            if endpoint_spec is None:
                raise DomainValidationError(
                    "this connection type has no endpoint",
                    code="connection_settings_invalid",
                    details={"problems": [{"path": "endpoint", "code": "unknown_setting"}]},
                )
            values[endpoint_spec.name] = endpoint
        normal = requirement.normalise(values)
        if endpoint_spec is None:
            return None, normal
        found = normal.pop(endpoint_spec.name, None)
        return (str(found) if found is not None else None), normal

    def _check_shared(self, scope: ConnectionScope, shared_with: Iterable[str]) -> tuple[str, ...]:
        shared = tuple(sorted(set(shared_with)))
        if shared and scope is not ConnectionScope.PLATFORM:
            raise DomainValidationError(
                "only a platform connection is shared with tenants", code="share_tenant_scope"
            )
        if len(shared) > MAX_SHARED_TENANTS:
            raise DomainValidationError("too many tenants", code="too_many_shared_tenants")
        return shared

    def create(
        self,
        principal: Principal,
        *,
        name: str,
        connection_type: str,
        scope: ConnectionScope = ConnectionScope.TENANT,
        endpoint: str | None = None,
        settings: Mapping[str, Any] | None = None,
        credential: str | None = None,
        tls_verify: bool = True,
        ca_ref: str | None = None,
        description: str = "",
        shared_with: Iterable[str] = (),
    ) -> Connection:
        self._require(principal, CONNECTION_MANAGE, "create")
        tenant = self._scope_for(principal, scope)
        requirement = self.types.get(connection_type)
        endpoint_value, normal = self._settings(connection_type, endpoint, settings or {})
        credentials: tuple[CredentialVersion, ...] = ()
        if credential is not None:
            if not requirement.requires_credential:
                raise DomainValidationError(
                    "this connection type takes no credential",
                    code="credential_not_accepted",
                    details={"connection_type": connection_type},
                )
            first = SecretRef.parse({"ref": credential})
            self._check_namespace(scope, tenant, first)
            credentials = (CredentialVersion(version=1, ref=first),)
        elif requirement.requires_credential:
            raise DomainValidationError(
                "this connection type needs a credential reference",
                code="credential_required",
                details={"connection_type": connection_type},
            )
        if ca_ref is not None and not requirement.supports_tls:
            raise DomainValidationError("this type has no TLS", code="tls_not_supported")
        if ca_ref is not None:
            self._check_namespace(scope, tenant, SecretRef.parse({"ref": ca_ref}))
        now = self.clock.now()
        connection = Connection.parse(
            {
                "id": self.ids.new_id(IdPrefix.CONNECTION),
                "name": name,
                "description": description,
                "connection_type": connection_type,
                "scope": scope,
                "tenant": tenant,
                "shared_with": self._check_shared(scope, shared_with),
                "endpoint": endpoint_value,
                "settings": normal,
                "credentials": credentials,
                "tls_verify": tls_verify,
                "ca_ref": None if ca_ref is None else {"ref": ca_ref},
                "owner": principal.id,
                "created_at": now,
                "updated_at": now,
            }
        )
        self.store.add(connection)
        self._emit(
            principal,
            "connection.create",
            connection.id,
            AuditOutcome.SUCCESS,
            {
                "connection_type": connection_type,
                "scope": scope.value,
                "tls_verify": tls_verify,
                "has_credential": bool(credentials),
            },
        )
        return connection

    # ------------------------------------------------------------------ change

    def update(
        self,
        principal: Principal,
        connection_id: str,
        *,
        expected_revision: int | None = None,
        name: str | None = None,
        description: str | None = None,
        endpoint: str | None = None,
        settings: Mapping[str, Any] | None = None,
        tls_verify: bool | None = None,
        ca_ref: str | None = None,
        clear_ca_ref: bool = False,
        shared_with: Iterable[str] | None = None,
    ) -> Connection:
        current = self._managed(principal, connection_id, "update")
        changes: dict[str, Any] = {}
        if name is not None:
            changes["name"] = name
        if description is not None:
            changes["description"] = description
        if endpoint is not None or settings is not None:
            keep = dict(current.settings)
            requirement = self.types.get(current.connection_type)
            spec = requirement.endpoint_setting
            if spec is not None and current.endpoint is not None:
                keep[spec.name] = current.endpoint
            merged = dict(settings) if settings is not None else keep
            if spec is not None and spec.name not in merged and current.endpoint is not None:
                merged[spec.name] = current.endpoint
            end, normal = self._settings(current.connection_type, endpoint, merged)
            changes["endpoint"] = end
            changes["settings"] = normal
        if tls_verify is not None:
            changes["tls_verify"] = tls_verify
        if clear_ca_ref:
            changes["ca_ref"] = None
        elif ca_ref is not None:
            new_ca = SecretRef.parse({"ref": ca_ref})
            self._check_namespace(current.scope, current.tenant, new_ca)
            changes["ca_ref"] = new_ca
        if shared_with is not None:
            changes["shared_with"] = self._check_shared(current.scope, shared_with)
        if not changes:
            return current
        return self._save(principal, current, changes, "connection.update", expected_revision)

    def _save(
        self,
        principal: Principal,
        current: Connection,
        changes: dict[str, Any],
        action: str,
        expected_revision: int | None,
        details: Mapping[str, Any] | None = None,
    ) -> Connection:
        expected = current.revision if expected_revision is None else expected_revision
        updated = current.evolve(
            **changes, revision=current.revision + 1, updated_at=self.clock.now()
        )
        self.store.update(updated, expected_revision=expected)
        self._emit(
            principal,
            action,
            current.id,
            AuditOutcome.SUCCESS,
            {"changed": sorted(changes), **(details or {})},
        )
        return updated

    def set_status(
        self,
        principal: Principal,
        connection_id: str,
        status: ConnectionStatus,
        *,
        expected_revision: int | None = None,
    ) -> Connection:
        current = self._managed(principal, connection_id, "set_status")
        if current.status is status:
            return current
        action = "connection.enable" if status is ConnectionStatus.ENABLED else "connection.disable"
        return self._save(
            principal,
            current,
            {"status": status},
            action,
            expected_revision,
            {"status": status.value},
        )

    def rotate(
        self,
        principal: Principal,
        connection_id: str,
        *,
        new_ref: str | None = None,
        expected_revision: int | None = None,
    ) -> Connection:
        """Move to the next secret version (optionally under a new reference).

        The new version must resolve in the secret store before anything changes, so a
        rotation never strands the connection on a value nobody provisioned. Operations
        that started earlier keep the version in their :class:`ConnectionRef`."""
        current = self._managed(principal, connection_id, "rotate")
        requirement = self.types.get(current.connection_type)
        if not requirement.requires_credential:
            raise DomainValidationError(
                "this connection type has no credential", code="credential_not_accepted"
            )
        ref = SecretRef.parse({"ref": new_ref}) if new_ref is not None else current.credential
        if ref is None:
            raise DomainValidationError(
                "the connection has no credential; give the new reference",
                code="credential_required",
            )
        if new_ref is not None:
            self._check_namespace(current.scope, current.tenant, ref)
        version = len(current.credentials) + 1
        self.secrets.resolve(ref, version)  # SecretUnresolvedError names the ref, never a value
        credentials = (*current.credentials, CredentialVersion(version=version, ref=ref))
        return self._save(
            principal,
            current,
            {"credentials": credentials},
            "connection.rotate",
            expected_revision,
            {"new_version": version, "previous_version": version - 1, "ref": str(ref)},
        )

    def delete(self, principal: Principal, connection_id: str) -> None:
        connection = self._managed(principal, connection_id, "delete")
        used = self.usage_of(principal, connection_id)
        if connection.scope is ConnectionScope.PLATFORM:
            used = tuple(self.usage.usages(connection.id))  # any user anywhere blocks it
        if used:
            self._emit(
                principal,
                "connection.delete",
                connection.id,
                AuditOutcome.FAILURE,
                {"reason": "in_use", "used_by_count": len(used)},
            )
            raise ConnectionInUseError(
                "the connection is referenced and cannot be deleted",
                details={
                    "used_by": [
                        {"kind": u.kind, "id": u.id, "name": u.name}
                        for u in used[:50]
                        if u.tenant in (None, principal.tenant)
                        or self._is_platform_admin(principal)
                    ],
                    "used_by_count": len(used),
                },
            )
        self.store.delete(connection.id)
        self._emit(principal, "connection.delete", connection.id, AuditOutcome.SUCCESS, None)

    # ----------------------------------------------------------------- probing

    def target_for(self, ref: ConnectionRef, *, tenant: str, new_launch: bool) -> ProbeTarget:
        """Resolve a reference carried in a workload context into what an adapter uses.

        ``new_launch`` refuses a disabled connection (fail closed); teardown of an existing
        instance passes ``False`` and is still served. The credential is returned only as a
        callable that resolves the version the operation started with."""
        if not _CONNECTION_ID.match(ref.connection_id):
            raise _not_found()
        try:
            connection = self.store.get(ref.connection_id)
        except NotFoundError:
            raise _not_found() from None
        if not connection.usable_by(tenant):
            raise _not_found()
        if connection.connection_type != ref.connection_type:
            raise ConflictError(
                "the reference names another connection type",
                code="connection_type_mismatch",
                details={"connection_id": connection.id},
            )
        if new_launch and connection.status is ConnectionStatus.DISABLED:
            raise ConnectionDisabledError(
                "the connection is disabled, so no new launch can use it",
                details={"connection_id": connection.id, "name": connection.name},
            )
        return self._target(connection, ref.secret_version)

    def _target(self, connection: Connection, version: int) -> ProbeTarget:
        secret = connection.credential_for(version)
        if secret is None and self.types.get(connection.connection_type).requires_credential:
            raise ConflictError(
                "the connection has no such secret version",
                code="connection_secret_version_unknown",
                details={"connection_id": connection.id, "secret_version": version},
            )
        secrets = self.secrets
        credential: Callable[[], str] | None = None
        if secret is not None:

            def credential(_ref: SecretRef = secret, _v: int = version) -> str:
                return secrets.resolve(_ref, _v)

        return ProbeTarget(
            ref=ConnectionRef(
                connection_id=connection.id,
                connection_type=connection.connection_type,
                secret_version=version,
            ),
            endpoint=connection.endpoint,
            settings=dict(connection.settings),
            tls_verify=connection.tls_verify,
            ca_ref=connection.ca_ref,
            credential=credential,
        )

    def select_for_launch(self, principal: Principal, connection_id: str) -> Connection:
        """The connection to carry in a launch (``connection.reference()``): needs use rights,
        visibility, and an enabled connection."""
        self._require(principal, CONNECTION_USE, "select")
        connection = self._visible(principal, connection_id)
        if connection.status is ConnectionStatus.DISABLED:
            self._emit(
                principal,
                "connection.select",
                connection.id,
                AuditOutcome.DENIED,
                {"reason": "disabled"},
            )
            raise ConnectionDisabledError(
                "the connection is disabled, so no new launch can use it",
                details={"connection_id": connection.id, "name": connection.name},
            )
        self._emit(principal, "connection.select", connection.id, AuditOutcome.SUCCESS, None)
        return connection

    def test(
        self, principal: Principal, connection_id: str, *, timeout_seconds: float | None = None
    ) -> ProbeResult:
        """Probe through the adapter contract (the mock for the simulated type; a type with no
        registered adapter is ``down``/``not_configured``: nothing real is ever reached by
        default). The result is sanitised, remembered on the record and audited."""
        connection = self._managed(principal, connection_id, "test")
        result = self._probe(connection, timeout_seconds)
        current = self.store.get(connection.id)
        self.store.update(current.evolve(last_probe=result), expected_revision=current.revision)
        self._emit(
            principal,
            "connection.test",
            connection.id,
            AuditOutcome.SUCCESS if result.reason == ProbeReason.OK.value else AuditOutcome.FAILURE,
            {
                "status": result.status.value,
                "reason": result.reason,
                "latency_ms": result.latency_ms,
            },
        )
        return result

    def _stored(self, connection_id: str) -> Connection:
        if not _CONNECTION_ID.match(connection_id):
            raise _not_found()
        try:
            return self.store.get(connection_id)
        except NotFoundError:
            raise _not_found() from None

    def _recheck_references(self, connection: Connection) -> None:
        """Re-apply the namespace rule to every stored reference before one is resolved."""
        refs = [c.ref for c in connection.credentials]
        if connection.ca_ref is not None:
            refs.append(connection.ca_ref)
        for ref in refs:
            self._check_namespace(connection.scope, connection.tenant, ref)

    def probe_as_system(
        self, connection_id: str, *, timeout_seconds: float | None = None
    ) -> ProbeResult:
        """Probe a stored connection with no principal (the health scheduler's entry point).

        Keeps every guard of :meth:`test`: references are re-checked against the connection's
        namespace, the secret version must exist, the adapter runs under the deadline and the
        process-wide probe cap, and the answer is the sanitised :class:`ProbeResult` (a stable
        reason; never an exception text or a value). A reference or version that fails its
        check is ``down`` / ``credential_unresolved``. Nothing is stored and nothing audited
        here: the caller records the outcome. An unknown ID is the one ``not found``."""
        connection = self._stored(connection_id)
        try:
            self._recheck_references(connection)
            return self._probe(connection, timeout_seconds)
        except (SecretUnresolvedError, ConflictError):
            return failure(self.clock, ProbeReason.CREDENTIAL_UNRESOLVED)

    def target_as_system(self, connection_id: str) -> ProbeTarget:
        """The resolved target of a stored connection at its current secret version, for
        system callers that need more than reachability (the health checks beyond it). The
        credential is only a callable resolved when the adapter asks; the same guards as
        :meth:`probe_as_system` apply, and they raise instead of answering."""
        connection = self._stored(connection_id)
        self._recheck_references(connection)
        return self._target(connection, connection.secret_version)

    def _probe(self, connection: Connection, timeout_seconds: float | None) -> ProbeResult:
        if connection.status is ConnectionStatus.DISABLED:
            return failure(self.clock, ProbeReason.DISABLED)
        adapter = self.adapters.get(connection.connection_type)
        if adapter is None:
            return failure(self.clock, ProbeReason.NOT_CONFIGURED)
        requirement = self.types.get(connection.connection_type)
        if requirement.requires_credential and connection.credential is None:
            return failure(self.clock, ProbeReason.CREDENTIAL_UNRESOLVED)
        target = self._target(connection, connection.secret_version)
        return run_probe(adapter, target, timeout_seconds=timeout_seconds, clock=self.clock)
