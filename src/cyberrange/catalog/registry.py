"""The node definition registry: register, review, approve, deprecate, search, export, import.

:class:`DefinitionRegistry` is the service over a :class:`DefinitionStore`. It enforces:

* **Permissions** through an injected :class:`DefinitionPermissions` (``definition.manage``
  to register, submit, deprecate, export and import and to see ``iac/`` content;
  ``definition.approve`` to approve). The default :class:`RolePermissions` resolves them
  through the T41 role catalog, so a role holds them only once the catalog lists them.
* **Separation of duties** - the approver is never the author or the submitter.
* **Immutable versions** - a version is registered once; the same package again returns
  the existing record, different content under that version is refused.
* **Tenant scope on every read** - a caller sees platform definitions and the records of
  their own tenant that their visibility allows, and gets the same ``definition_not_found``
  for anything else.
* **Audit** of every state change and every refusal.

Lookups are tenant-bound: ``registry.lookup(tenant=..., identity=...)`` is both a
``DefinitionLookup`` (explicit statuses, nothing substituted) and a T04 ``ApprovalLookup``
(a definition ID used as ``Node.component`` is approved if an approved version is visible).
``registry.resolve(pin)`` is the platform-scope lookup (built-in definitions only).

The pin's digest is ``NodeDefinition.digest`` (manifest, status excluded). Versions are
immutable, so one ``(id, version)`` fixes the files too; the package digest
(:attr:`DefinitionRecord.package_digest`) is stored beside it and re-verified whenever
content is read (:meth:`DefinitionRegistry.load_package`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol, runtime_checkable

from cyberrange.catalog.definition_store import (
    DefinitionRecord,
    DefinitionStore,
    FileEntry,
    InMemoryDefinitionStore,
    sort_key,
)
from cyberrange.catalog.errors import (
    DefinitionIntegrityError,
    DefinitionNotFoundError,
    DefinitionPermissionError,
    DefinitionStateError,
    DefinitionVersionConflictError,
    PackageRejectedError,
    SelfApprovalError,
)
from cyberrange.catalog.package import (
    DEFAULT_LIMITS,
    IAC_DIR,
    ICON_FILE,
    DefinitionPackage,
    PackageLimits,
    PackageRule,
    screen_package,
)
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    DefinitionResolution,
    DefinitionStatus,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    ImageRef,
    Node,
    NodeDefinition,
    NodeDefinitionPin,
    PlatformRole,
    Principal,
    Visibility,
    classify_definition,
    looks_like_secret_value,
)
from cyberrange.policy import NoCustomRoles, RoleResolver, role_permissions
from cyberrange.policy.catalog import DEFINITION_APPROVE, DEFINITION_MANAGE, range_role_permissions
from cyberrange.topology import ApprovalState

PERMISSION_MANAGE = DEFINITION_MANAGE
"""Register, submit, deprecate, export and import definitions; see ``iac/`` content."""
PERMISSION_APPROVE = DEFINITION_APPROVE
"""Approve a definition version (approver-grade, restricted: never in a custom role)."""

_USER_VISIBILITIES = frozenset({Visibility.PRIVATE, Visibility.SHARED, Visibility.TENANT})
_TOKEN = re.compile(r"[a-z0-9]+")


@runtime_checkable
class DefinitionPermissions(Protocol):
    """Answers whether a principal holds a definition permission."""

    def holds(self, principal: Principal, permission: str) -> bool: ...


class RolePermissions:
    """Permissions held through the principal's roles (T41): platform and custom roles by the
    permission catalog, and the range roles ``template_owner`` (manage) and
    ``security_approver`` (approve) by ``RANGE_ROLE_PERMISSIONS``. An unknown role holds
    nothing."""

    def __init__(self, resolver: RoleResolver | None = None) -> None:
        self._resolver: RoleResolver = resolver or NoCustomRoles()

    def holds(self, principal: Principal, permission: str) -> bool:
        if permission in range_role_permissions(principal.roles):
            return True
        held = role_permissions(principal.roles, tenant=principal.tenant, resolver=self._resolver)
        return any(permission in perms for perms in held.values())


def keywords_for(definition: NodeDefinition) -> tuple[str, ...]:
    """Search keywords derived from the manifest (ID, name, category, kind, description,
    port types), sorted and unique."""
    text = " ".join(
        [
            definition.id,
            definition.display_name,
            definition.category,
            definition.kind.value,
            definition.description,
            *(p.type.value for p in definition.ports),
        ]
    ).lower()
    return tuple(sorted({t for t in _TOKEN.findall(text) if len(t) > 1}))


class DefinitionRegistry:
    """Registry service. See the module docstring."""

    def __init__(
        self,
        *,
        store: DefinitionStore | None = None,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        permissions: DefinitionPermissions | None = None,
        rules: Iterable[PackageRule] = (),
        limits: PackageLimits = DEFAULT_LIMITS,
    ) -> None:
        self._store: DefinitionStore = store or InMemoryDefinitionStore()
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._permissions: DefinitionPermissions = permissions or RolePermissions()
        self._rules = tuple(rules)
        self._limits = limits

    @property
    def limits(self) -> PackageLimits:
        return self._limits

    # ------------------------------------------------------------------- audit

    def _emit(
        self,
        action: str,
        actor: str,
        tenant: str | None,
        subject: str,
        outcome: AuditOutcome = AuditOutcome.SUCCESS,
        **details: Any,
    ) -> None:
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action=action,
                subject_type="definition",
                subject_id=subject[:200] or "-",
                tenant=tenant,
                correlation_id=self._ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    def _require(self, principal: Principal, permission: str, action: str, subject: str) -> None:
        if not self._permissions.holds(principal, permission):
            self._emit(
                action,
                principal.id,
                principal.tenant,
                subject,
                AuditOutcome.DENIED,
                permission=permission,
            )
            raise DefinitionPermissionError(
                f"the {permission} permission is required", details={"permission": permission}
            )

    def can_manage(self, principal: Principal) -> bool:
        return self._permissions.holds(principal, PERMISSION_MANAGE)

    def can_approve(self, principal: Principal) -> bool:
        return self._permissions.holds(principal, PERMISSION_APPROVE)

    # ------------------------------------------------------------------- reads

    def _visible(self, record: DefinitionRecord, principal: Principal) -> bool:
        """Visibility of the record, plus: a holder of ``definition.approve`` in the record's
        own tenant sees a version that is in review (whatever its visibility, so a private
        draft can be reviewed once submitted) and the versions they approved. Never across
        tenants."""
        if record.visible_to(principal.tenant, principal.id):
            return True
        if record.tenant is None or record.tenant != principal.tenant:
            return False
        reviewable = record.status is DefinitionStatus.IN_REVIEW or (
            record.approved_by == principal.id
        )
        return reviewable and self.can_approve(principal)

    def get(self, principal: Principal, record_id: str) -> DefinitionRecord:
        """A visible record, or ``definition_not_found`` (identical for every other case)."""
        try:
            record = self._store.get(record_id)
        except DefinitionNotFoundError:
            raise DefinitionNotFoundError("definition not found") from None
        if not self._visible(record, principal):
            raise DefinitionNotFoundError("definition not found")
        return record

    def list(
        self, principal: Principal, *, status: DefinitionStatus | None = None
    ) -> tuple[DefinitionRecord, ...]:
        """Visible records in a stable order (scope, ID, version)."""
        return tuple(
            r
            for r in self._store.list()
            if self._visible(r, principal) and (status is None or r.status is status)
        )

    def palette(
        self,
        principal: Principal,
        *,
        category: str | None = None,
        query: str | None = None,
    ) -> dict[str, tuple[dict[str, Any], ...]]:
        """Approved, visible definitions grouped by category (latest approved version per
        ID, the caller's own tenant before platform), filtered by category and by search
        terms (every term must prefix-match a keyword). Never includes ``iac/`` content."""
        terms = _TOKEN.findall((query or "").lower())
        best: dict[str, DefinitionRecord] = {}
        for record in self.list(principal, status=DefinitionStatus.APPROVED):
            current = best.get(record.definition_id)
            own, held = (
                record.tenant is not None,
                current is not None and current.tenant is not None,
            )
            newer = current is None or (
                (own and not held) or (own == held and sort_key(record)[2:] > sort_key(current)[2:])
            )
            if newer:
                best[record.definition_id] = record
        groups: dict[str, list[dict[str, Any]]] = {}
        for record in sorted(
            best.values(),
            key=lambda r: (r.manifest.category, r.manifest.display_name, r.definition_id),
        ):
            entry = palette_entry(record)
            if category is not None and record.manifest.category != category:
                continue
            if terms and not all(any(k.startswith(t) for k in entry["keywords"]) for t in terms):
                continue
            groups.setdefault(record.manifest.category, []).append(entry)
        return {k: tuple(v) for k, v in sorted(groups.items())}

    def detail(self, principal: Principal, record_id: str) -> dict[str, Any]:
        """The record as plain data. File names and the engine entry point are included only
        for a caller with ``definition.manage``; ``iac/`` content is never in this view."""
        record = self.get(principal, record_id)
        manage = self.can_manage(principal)
        data = record_view(record)
        if manage:
            data["files"] = [f.to_data() for f in record.files]
            data["engine"] = record.manifest.engine.to_data()
        else:
            data["engine"] = {"name": record.manifest.engine.name}
        return data

    def read_file(self, principal: Principal, record_id: str, path: str) -> bytes:
        """A file's content. ``iac/`` files need ``definition.manage``; icon and readme do not."""
        record = self.get(principal, record_id)
        if path.startswith(IAC_DIR + "/") and not self.can_manage(principal):
            self._emit(
                "definition.read_file",
                principal.id,
                principal.tenant,
                record.id,
                AuditOutcome.DENIED,
                permission=PERMISSION_MANAGE,
            )
            raise DefinitionPermissionError(
                f"the {PERMISSION_MANAGE} permission is required",
                details={"permission": PERMISSION_MANAGE},
            )
        return self._store.read_file(record.id, path)

    def load_package(self, record_id: str) -> DefinitionPackage:
        """The stored package, every file re-verified against its recorded digest and the
        package digest recomputed. For trusted callers (the IaC runner); no tenant scoping."""
        record = self._store.get(record_id)
        package = DefinitionPackage(
            manifest=record.manifest, files=self._store.read_files(record.id)
        )
        if package.digest != record.package_digest:
            raise DefinitionIntegrityError(
                "the stored package does not match its digest", details={"definition_id": record.id}
            )
        return package

    # ------------------------------------------------------------------ lookups

    def lookup(self, *, tenant: str | None, identity: str | None = None) -> ScopedLookup:
        return ScopedLookup(self._store, tenant, identity)

    def resolve(self, pin: NodeDefinitionPin) -> DefinitionResolution:
        """The platform-scope ``DefinitionLookup`` (built-in definitions only)."""
        return self.lookup(tenant=None).resolve(pin)

    def component_state(self, component: str) -> ApprovalState:
        return self.lookup(tenant=None).component_state(component)

    def image_state(self, image: ImageRef) -> ApprovalState:
        return self.lookup(tenant=None).image_state(image)

    def licence_state(self, node: Node) -> ApprovalState:
        return self.lookup(tenant=None).licence_state(node)

    # --------------------------------------------------------------- registration

    def register(
        self,
        principal: Principal,
        manifest: str | Mapping[str, Any] | NodeDefinition,
        files: Mapping[str, bytes],
        *,
        visibility: Visibility = Visibility.TENANT,
        shared_with: Sequence[str] = (),
        source: str = "register",
    ) -> DefinitionRecord:
        """Screen and register a package as a draft owned by the caller's tenant."""
        self._require(principal, PERMISSION_MANAGE, "definition.register", "-")
        if visibility not in _USER_VISIBILITIES:
            raise PackageRejectedError(
                "this visibility is not available for a registered definition",
                code="definition_visibility_invalid",
                details={"visibility": visibility.value},
            )
        try:
            package = DefinitionPackage.create(
                manifest, files, rules=self._rules, limits=self._limits
            )
        except PackageRejectedError as exc:
            self._emit(
                "definition.register",
                principal.id,
                principal.tenant,
                "-",
                AuditOutcome.FAILURE,
                reason=exc.code,
            )
            raise
        return self._add(
            principal.tenant,
            principal.id,
            package,
            visibility,
            tuple(shared_with),
            source,
            actor_tenant=principal.tenant,
        )

    def import_archive(
        self,
        principal: Principal,
        data: bytes,
        *,
        visibility: Visibility = Visibility.TENANT,
        shared_with: Sequence[str] = (),
    ) -> DefinitionRecord:
        """Register the package in a zip (as written by :meth:`export_archive`)."""
        self._require(principal, PERMISSION_MANAGE, "definition.import", "-")
        try:
            package = DefinitionPackage.from_archive(data, rules=self._rules, limits=self._limits)
        except PackageRejectedError as exc:
            self._emit(
                "definition.import",
                principal.id,
                principal.tenant,
                "-",
                AuditOutcome.FAILURE,
                reason=exc.code,
            )
            raise
        return self.register(
            principal,
            package.manifest,
            package.files,
            visibility=visibility,
            shared_with=shared_with,
            source="import",
        )

    def install_builtin(
        self, packages: Iterable[DefinitionPackage], *, author: str, approver: str
    ) -> tuple[DefinitionRecord, ...]:
        """Install platform-scope definitions approved by a second identity. A trusted
        composition path (never reachable from the API); idempotent by package digest."""
        if author == approver:
            raise SelfApprovalError("the approver must differ from the author")
        installed = []
        for package in packages:
            screen_package(package, rules=self._rules, limits=self._limits)
            existing = self._store.find(None, package.manifest.id, package.manifest.version)
            if existing is not None:
                if existing.package_digest != package.digest:
                    raise DefinitionVersionConflictError(
                        f"built-in definition {package.manifest.id!r} changed under version "
                        f"{package.manifest.version!r}",
                        details={"definition_id": package.manifest.id},
                    )
                installed.append(existing)
                continue
            record = self._add(
                None, author, package, Visibility.PLATFORM, (), "builtin", actor_tenant=None
            )
            record = self._advance(record, DefinitionStatus.IN_REVIEW, author, None)
            record = self._advance(record, DefinitionStatus.APPROVED, approver, None)
            installed.append(record)
        return tuple(installed)

    def _add(
        self,
        tenant: str | None,
        author: str,
        package: DefinitionPackage,
        visibility: Visibility,
        shared_with: tuple[str, ...],
        source: str,
        *,
        actor_tenant: str | None,
    ) -> DefinitionRecord:
        manifest = package.manifest
        existing = self._store.find(tenant, manifest.id, manifest.version)
        if existing is None and tenant is not None:
            existing = self._store.find(None, manifest.id, manifest.version)
        if existing is not None:
            if existing.tenant == tenant and existing.package_digest == package.digest:
                return existing  # the same package again: idempotent, nothing is stored twice
            self._emit(
                "definition.register",
                author,
                actor_tenant,
                "-",
                AuditOutcome.FAILURE,
                reason="definition_version_immutable",
                definition_id=manifest.id,
                version=manifest.version,
            )
            raise DefinitionVersionConflictError(
                f"definition {manifest.id!r} version {manifest.version!r} already exists; "
                "register a new version",
                details={"definition_id": manifest.id, "version": manifest.version},
            )
        now = self._clock.now()
        record = DefinitionRecord(
            id=self._ids.new_id(IdPrefix.NODE_DEFINITION),
            tenant=tenant,
            manifest=manifest.evolve(status=DefinitionStatus.DRAFT),
            package_digest=package.digest,
            files=tuple(
                FileEntry(path=p, size=len(d), digest=h)
                for (p, d), h in zip(
                    package.files.items(), package.file_digests.values(), strict=True
                )
            ),
            visibility=visibility,
            shared_with=shared_with,
            author=author,
            created_at=now,
            updated_at=now,
        )
        self._store.add(record, package.files)
        self._emit(
            "definition.register",
            author,
            actor_tenant,
            record.id,
            definition_id=manifest.id,
            version=manifest.version,
            digest=manifest.digest,
            package_digest=package.digest,
            visibility=visibility.value,
            source=source,
        )
        return record

    # ---------------------------------------------------------------- lifecycle

    def _advance(
        self,
        record: DefinitionRecord,
        to: DefinitionStatus,
        actor: str,
        tenant: str | None,
        *,
        reason: str = "",
    ) -> DefinitionRecord:
        now = self._clock.now()
        changes: dict[str, Any] = {"manifest": record.manifest.evolve(status=to), "updated_at": now}
        if to is DefinitionStatus.IN_REVIEW:
            changes.update(submitted_by=actor, submitted_at=now)
        elif to is DefinitionStatus.APPROVED:
            changes.update(approved_by=actor, approved_at=now)
        elif to is DefinitionStatus.DEPRECATED:
            changes.update(deprecated_by=actor, deprecated_at=now, deprecation_reason=reason)
        updated = record.evolve(**changes)
        self._store.update(updated)
        self._emit(
            f"definition.{_VERB[to]}",
            actor,
            tenant,
            record.id,
            definition_id=record.definition_id,
            version=record.version,
            digest=record.manifest.digest,
            from_status=record.status.value,
            to_status=to.value,
            **({"scope": "platform"} if record.tenant is None else {}),
            **({"reason": reason} if reason else {}),
        )
        return updated

    def _own(self, principal: Principal, record_id: str) -> DefinitionRecord:
        """A record the caller may mutate: visible, and of the caller's own tenant (platform
        definitions are read-only through callers)."""
        record = self.get(principal, record_id)
        if record.tenant != principal.tenant:
            raise DefinitionNotFoundError("definition not found")
        return record

    def submit(self, principal: Principal, record_id: str) -> DefinitionRecord:
        """Draft -> in review, after screening the stored package again (current rules)."""
        record = self._own(principal, record_id)
        self._require(principal, PERMISSION_MANAGE, "definition.submit", record.id)
        if record.status is not DefinitionStatus.DRAFT:
            raise DefinitionStateError(
                f"a {record.status.value} definition cannot be submitted",
                details={"status": record.status.value},
            )
        try:
            package = self.load_package(record.id)
            screen_package(package, rules=self._rules, limits=self._limits)
        except (PackageRejectedError, DefinitionIntegrityError) as exc:
            self._emit(
                "definition.submit",
                principal.id,
                principal.tenant,
                record.id,
                AuditOutcome.FAILURE,
                reason=exc.code,
            )
            raise
        return self._advance(record, DefinitionStatus.IN_REVIEW, principal.id, principal.tenant)

    def approve(self, principal: Principal, record_id: str) -> DefinitionRecord:
        """In review -> approved by someone other than the author and the submitter."""
        record = self._own(principal, record_id)
        self._require(principal, PERMISSION_APPROVE, "definition.approve", record.id)
        if principal.id in {record.author, record.submitted_by}:
            self._emit(
                "definition.approve",
                principal.id,
                principal.tenant,
                record.id,
                AuditOutcome.DENIED,
                reason="self_approval",
            )
            raise SelfApprovalError(
                "a definition cannot be approved by its author or submitter",
                details={"definition_id": record.definition_id, "version": record.version},
            )
        if record.status is not DefinitionStatus.IN_REVIEW:
            raise DefinitionStateError(
                f"a {record.status.value} definition cannot be approved",
                details={"status": record.status.value},
            )
        return self._advance(record, DefinitionStatus.APPROVED, principal.id, principal.tenant)

    def deprecate(
        self, principal: Principal, record_id: str, *, reason: str = ""
    ) -> DefinitionRecord:
        """Approved -> deprecated: no new topology may use it; existing pins report it.
        Platform-owned records may only be deprecated by a platform administrator."""
        record = self.get(principal, record_id)
        if record.tenant is None:
            if PlatformRole.PLATFORM_ADMIN.value not in principal.roles or not self.can_manage(
                principal
            ):
                self._emit(
                    "definition.deprecate",
                    principal.id,
                    principal.tenant,
                    record.id,
                    AuditOutcome.DENIED,
                    reason="platform_admin_required",
                    scope="platform",
                )
                raise DefinitionPermissionError(
                    "platform definitions may only be deprecated by a platform administrator",
                    details={
                        "permission": PERMISSION_MANAGE,
                        "role": PlatformRole.PLATFORM_ADMIN.value,
                        "rule_ids": ["role.platform_admin"],
                    },
                )
        elif record.tenant != principal.tenant:
            raise DefinitionNotFoundError("definition not found")
        else:
            self._require(principal, PERMISSION_MANAGE, "definition.deprecate", record.id)
        if looks_like_secret_value(reason):
            raise DomainValidationError(
                "the reason looks like a credential", code="secret_value_forbidden"
            )
        if record.status is not DefinitionStatus.APPROVED:
            raise DefinitionStateError(
                f"a {record.status.value} definition cannot be deprecated",
                details={"status": record.status.value},
            )
        return self._advance(
            record, DefinitionStatus.DEPRECATED, principal.id, principal.tenant, reason=reason[:500]
        )

    def export_archive(self, principal: Principal, record_id: str) -> bytes:
        """The package as a deterministic zip (needs ``definition.manage``: it holds ``iac/``)."""
        record = self.get(principal, record_id)
        self._require(principal, PERMISSION_MANAGE, "definition.export", record.id)
        package = self.load_package(record.id)
        self._emit(
            "definition.export",
            principal.id,
            principal.tenant,
            record.id,
            definition_id=record.definition_id,
            version=record.version,
            package_digest=record.package_digest,
        )
        return package.to_archive()


_VERB = {
    DefinitionStatus.IN_REVIEW: "submit",
    DefinitionStatus.APPROVED: "approve",
    DefinitionStatus.DEPRECATED: "deprecate",
    DefinitionStatus.DRAFT: "register",
}


# ----------------------------------------------------------------------- views


def record_view(record: DefinitionRecord) -> dict[str, Any]:
    """Plain data for a record without files or engine details (see ``detail``)."""
    manifest = record.manifest
    return {
        "id": record.id,
        "definition_id": manifest.id,
        "version": manifest.version,
        "display_name": manifest.display_name,
        "category": manifest.category,
        "kind": manifest.kind.value,
        "description": manifest.description,
        "status": record.status.value,
        "visibility": record.visibility.value,
        "scope": "platform" if record.tenant is None else "tenant",
        "digest": manifest.digest,
        "package_digest": record.package_digest,
        "ports": [p.to_data() for p in manifest.ports],
        "parameter_schema": manifest.to_data()["parameter_schema"],
        "default_resources": manifest.default_resources.to_data(exclude_defaults=True),
        "health_checks": [h.to_data(exclude_defaults=True) for h in manifest.health_checks],
        "author": record.author,
        "submitted_by": record.submitted_by,
        "approved_by": record.approved_by,
        "deprecated_by": record.deprecated_by,
        "deprecation_reason": record.deprecation_reason,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "has_icon": any(f.path == ICON_FILE for f in record.files),
    }


def palette_entry(record: DefinitionRecord) -> dict[str, Any]:
    """Designer palette data: category, icon, keywords, ports and parameter schema, and the
    pin to put on a node. Never any ``iac/`` content or file inventory."""
    view = record_view(record)
    manifest = record.manifest
    return {
        "id": record.id,
        "definition_id": manifest.id,
        "version": manifest.version,
        "display_name": manifest.display_name,
        "category": manifest.category,
        "kind": manifest.kind.value,
        "description": manifest.description,
        "icon": {"path": ICON_FILE, "media_type": "image/png"} if view["has_icon"] else None,
        "keywords": list(keywords_for(manifest)),
        "ports": view["ports"],
        "parameter_schema": view["parameter_schema"],
        "default_resources": view["default_resources"],
        "health_checks": view["health_checks"],
        "pin": manifest.pin().to_data(),
        "scope": view["scope"],
    }


# --------------------------------------------------------------------- lookups


class ScopedLookup:
    """A ``DefinitionLookup`` and T04 ``ApprovalLookup`` bound to one tenant and identity.

    It sees platform definitions and the tenant's records its visibility allows; anything
    else is *unknown*. Statuses are explicit (approved, unknown, unapproved, deprecated,
    digest mismatch) and nothing is substituted.
    """

    def __init__(self, store: DefinitionStore, tenant: str | None, identity: str | None) -> None:
        self._store = store
        self._tenant = tenant
        self._identity = identity

    def _records(self, definition_id: str) -> list[DefinitionRecord]:
        return [
            r
            for r in self._store.list()
            if r.definition_id == definition_id and r.visible_to(self._tenant, self._identity)
        ]

    def resolve(self, pin: NodeDefinitionPin) -> DefinitionResolution:
        candidates = [r for r in self._records(pin.id) if r.version == pin.version]
        matching = [r for r in candidates if r.manifest.digest == pin.digest]
        chosen = (matching or sorted(candidates, key=lambda r: r.tenant is None))[:1]
        return classify_definition(pin, chosen[0].manifest if chosen else None)

    def component_state(self, component: str) -> ApprovalState:
        records = self._records(component)
        if not records:
            return ApprovalState.UNKNOWN
        if any(r.status is DefinitionStatus.APPROVED for r in records):
            return ApprovalState.APPROVED
        return ApprovalState.UNAPPROVED

    def image_state(self, image: ImageRef) -> ApprovalState:
        return ApprovalState.UNKNOWN  # images are the component catalog's concern

    def licence_state(self, node: Node) -> ApprovalState:
        if node.definition is not None:
            return (
                ApprovalState.APPROVED
                if self.resolve(node.definition).usable
                else ApprovalState.UNAPPROVED
            )
        if node.component is not None:
            return self.component_state(node.component)
        return ApprovalState.UNKNOWN


class ChainedApprovalLookup:
    """Asks ``primary`` (the component catalog) first and falls back to ``secondary`` (the
    definition registry) only when the primary does not know the name. A name the primary
    knows is never overridden, so an unapproved component is not rescued by a definition."""

    def __init__(self, primary: Any, secondary: Any) -> None:
        self._primary = primary
        self._secondary = secondary

    def component_state(self, component: str) -> ApprovalState:
        state = self._primary.component_state(component)
        return (
            self._secondary.component_state(component) if state is ApprovalState.UNKNOWN else state
        )

    def image_state(self, image: ImageRef) -> ApprovalState:
        state = self._primary.image_state(image)
        return self._secondary.image_state(image) if state is ApprovalState.UNKNOWN else state

    def licence_state(self, node: Node) -> ApprovalState:
        state = self._primary.licence_state(node)
        return self._secondary.licence_state(node) if state is ApprovalState.UNKNOWN else state
