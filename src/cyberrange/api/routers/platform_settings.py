"""Platform settings API routes (task T70; amendment A4.1, A4.2, A4.8; invariants 8, 13, 15, 16).

* ``GET /settings`` - settings catalog with effective values, sources, pending-restart flags,
  list pagination/search/sort and grouping by Settings page.
* ``GET /settings/status`` - changes waiting for a restart, overridden environment variables,
  redundant stored settings, bootstrap administrator status and ``secret://`` reference
  resolution status (by reference and variable name; never a secret value).
* ``GET /settings/{key}`` - one catalog entry and its resolved state.
* ``PUT /settings/{key}`` - validate a candidate value against the complete ``Settings`` model
  and persist it (compare-and-set ``revision`` and ``Idempotency-Key`` supported; audited).
* ``DELETE /settings/{key}`` - reset a stored override back to environment or default (audited).

``settings.view`` is required to read; ``settings.manage`` (approver-grade, reserved to platform
administrators and ungrantable to custom roles) is required to write or reset.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import Field

from cyberrange.api import schemas as m
from cyberrange.api.context import Gate, GateDep, IdempotencyKeyDep, authorizes, domain_key
from cyberrange.api.pagination import ListQueryDep, ListSpec, attr_sorts, paginate
from cyberrange.domain import SettingApply
from cyberrange.platform_settings import (
    PAGES_IN_ORDER,
    PlatformSettingsService,
    PlatformSettingsStatus,
    SettingSource,
    SettingValueState,
    SettingValueType,
)
from cyberrange.policy.catalog import SETTINGS_MANAGE, SETTINGS_VIEW
from cyberrange.rbac import requires_permission

router = APIRouter(tags=["settings"])


def get_platform_settings_service(request: Request) -> PlatformSettingsService:
    state = request.app.state
    service = getattr(state, "platform_settings_service", None) or state.services.platform_settings
    assert isinstance(service, PlatformSettingsService)
    return service


SettingsServiceDep = Annotated[PlatformSettingsService, Depends(get_platform_settings_service)]


@authorizes
def view_gate(g: GateDep, service: SettingsServiceDep) -> Gate:
    """Caller holds ``settings.view`` (or ``settings.manage``); refused and audited otherwise."""
    service.require_view(g.principal)
    return g


@authorizes
def manage_gate(g: GateDep, service: SettingsServiceDep) -> Gate:
    """Caller holds ``settings.manage``; refused and audited otherwise."""
    service.require_manage(g.principal)
    return g


requires_permission(view_gate, SETTINGS_VIEW)
requires_permission(manage_gate, SETTINGS_MANAGE)
ViewDep = Annotated[Gate, Depends(view_gate)]
ManageDep = Annotated[Gate, Depends(manage_gate)]


# ----------------------------------------------------------------------------- schemas


class SettingBoundsView(m.View):
    minimum: int | float | None = None
    exclusive_minimum: int | float | None = None
    maximum: int | float | None = None
    choices: list[str] = Field(default_factory=list)
    unit: str | None = None
    pattern: str | None = None
    properties: Any = None
    summary: str = ""


class SettingItemView(m.View):
    key: str
    settings_field: str | None = None
    sub_fields: list[str] = Field(default_factory=list)
    section: str
    page: str
    page_id: str
    label: str
    description: str
    value_type: SettingValueType
    bounds: SettingBoundsView
    default: Any = None
    source_variables: list[str] = Field(default_factory=list)
    apply: SettingApply
    editable: bool
    sensitive: bool = False
    warning: str | None = None
    read_only_reason: str | None = None
    effective_value: Any = None
    stored_value: Any = None
    has_stored_value: bool = False
    pending_value: Any = None
    pending_restart: bool = False
    source: SettingSource
    revision: int = 0
    change_id: str | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None
    secret_resolved: bool | None = None
    can_edit: bool = False


class SettingsPageGroupView(m.View):
    section: str
    page: str
    page_id: str
    items: list[SettingItemView]


class SettingsCatalogList(m.ListView):
    items: list[SettingItemView]
    pages: list[SettingsPageGroupView]
    pending_restart_count: int


class UpdateSettingRequest(m.StrictRequest):
    value: Any = Field(description="New value for the setting, validated against Settings.")
    revision: int | None = Field(
        default=None,
        ge=0,
        description="Optional compare-and-set revision (0 when never written).",
    )


class PendingRestartView(m.View):
    key: str
    label: str
    page: str
    page_id: str
    apply: SettingApply
    effective_value: Any = None
    pending_value: Any = None
    revision: int
    change_id: str | None = None
    updated_at: datetime | None = None
    updated_by: str | None = None


class OverriddenEnvVarView(m.View):
    key: str
    variable: str
    environment_value: Any = None
    effective_value: Any = None


class BootstrapAssignmentView(m.View):
    user: str
    role: str
    tenant: str


class BootstrapStatusView(m.View):
    configured: bool
    login: str | None = None
    display_name: str | None = None
    tenant: str | None = None
    password_ref: str | None = None
    password_variable: str | None = None
    password_ref_resolved: bool | None = None
    platform_admin_exists: bool = False
    assignments: list[BootstrapAssignmentView] = Field(default_factory=list)


class SecretUsageView(m.View):
    kind: str
    id: str
    name: str
    tenant: str | None = None


class SecretVersionStatusView(m.View):
    version: int
    username_variable: str
    password_variable: str
    file_dir_variable: str
    resolved: bool
    resolved_from: str | None = None


class SecretReferenceStatusView(m.View):
    ref: str
    used_by: list[SecretUsageView]
    versions: list[SecretVersionStatusView]
    resolved: bool


class SetupChecklistView(m.View):
    platform_admin_exists: bool
    durable_storage: bool
    tenant_quota_configured: bool
    health_scheduler_enabled: bool
    instance_sweeper_enabled: bool
    all_secrets_resolved: bool


class SettingsStatusView(m.View):
    storage: str
    storage_persistent: bool
    storage_warning: str | None = None
    pending_restarts: list[PendingRestartView]
    overridden_env_vars: list[OverriddenEnvVarView]
    redundant_stored_settings: list[str]
    bootstrap: BootstrapStatusView
    secret_references: list[SecretReferenceStatusView]
    setup_checklist: SetupChecklistView
    encrypted_secret_store_available: bool = False


# ----------------------------------------------------------------------------- helpers


def _item_view(state: SettingValueState, *, may_manage: bool) -> SettingItemView:
    e = state.entry
    b = e.bounds
    return SettingItemView(
        key=e.key,
        settings_field=e.settings_field,
        sub_fields=list(e.sub_fields),
        section=e.section,
        page=e.page,
        page_id=e.page_id,
        label=e.label,
        description=e.description,
        value_type=e.value_type,
        bounds=SettingBoundsView(
            minimum=b.minimum,
            exclusive_minimum=b.exclusive_minimum,
            maximum=b.maximum,
            choices=list(b.choices),
            unit=b.unit,
            pattern=b.pattern,
            properties=jsonable_encoder(b.properties),
            summary=b.summary,
        ),
        default=jsonable_encoder(e.default),
        source_variables=list(e.source_variables),
        apply=e.apply,
        editable=e.editable,
        sensitive=e.sensitive,
        warning=e.warning,
        read_only_reason=e.read_only_reason,
        effective_value=jsonable_encoder(state.effective_value),
        stored_value=jsonable_encoder(state.stored_value),
        has_stored_value=state.has_stored_value,
        pending_value=jsonable_encoder(state.pending_value),
        pending_restart=state.pending_restart,
        source=state.source,
        revision=state.revision,
        change_id=state.change_id,
        updated_at=state.updated_at,
        updated_by=state.updated_by,
        secret_resolved=state.secret_resolved,
        can_edit=bool(may_manage and e.editable and e.apply is not SettingApply.DEPLOYMENT),
    )


def _group_by_page(items: list[SettingItemView]) -> list[SettingsPageGroupView]:
    by_page: dict[str, list[SettingItemView]] = {}
    for item in items:
        by_page.setdefault(item.page, []).append(item)
    page_order = {name: idx for idx, name in enumerate(PAGES_IN_ORDER)}
    ordered_pages = sorted(by_page, key=lambda p: (page_order.get(p, 999), p))
    return [
        SettingsPageGroupView(
            section=by_page[p][0].section,
            page=p,
            page_id=by_page[p][0].page_id,
            items=by_page[p],
        )
        for p in ordered_pages
    ]


def _status_view(status: PlatformSettingsStatus) -> SettingsStatusView:
    return SettingsStatusView(
        storage=status.storage,
        storage_persistent=status.storage_persistent,
        storage_warning=status.storage_warning,
        pending_restarts=[
            PendingRestartView(
                key=p.key,
                label=p.label,
                page=p.page,
                page_id=p.page_id,
                apply=p.apply,
                effective_value=jsonable_encoder(p.effective_value),
                pending_value=jsonable_encoder(p.pending_value),
                revision=p.revision,
                change_id=p.change_id,
                updated_at=p.updated_at,
                updated_by=p.updated_by,
            )
            for p in status.pending_restarts
        ],
        overridden_env_vars=[
            OverriddenEnvVarView(
                key=o.key,
                variable=o.variable,
                environment_value=jsonable_encoder(o.environment_value),
                effective_value=jsonable_encoder(o.effective_value),
            )
            for o in status.overridden_env_vars
        ],
        redundant_stored_settings=list(status.redundant_stored_settings),
        bootstrap=BootstrapStatusView(
            configured=status.bootstrap.configured,
            login=status.bootstrap.login,
            display_name=status.bootstrap.display_name,
            tenant=status.bootstrap.tenant,
            password_ref=status.bootstrap.password_ref,
            password_variable=status.bootstrap.password_variable,
            password_ref_resolved=status.bootstrap.password_ref_resolved,
            platform_admin_exists=status.bootstrap.platform_admin_exists,
            assignments=[
                BootstrapAssignmentView(user=a.user, role=a.role, tenant=a.tenant)
                for a in status.bootstrap.assignments
            ],
        ),
        secret_references=[
            SecretReferenceStatusView(
                ref=r.ref,
                used_by=[
                    SecretUsageView(kind=u.kind, id=u.id, name=u.name, tenant=u.tenant)
                    for u in r.used_by
                ],
                versions=[
                    SecretVersionStatusView(
                        version=v.version,
                        username_variable=v.username_variable,
                        password_variable=v.password_variable,
                        file_dir_variable=v.file_dir_variable,
                        resolved=v.resolved,
                        resolved_from=v.resolved_from,
                    )
                    for v in r.versions
                ],
                resolved=r.resolved,
            )
            for r in status.secret_references
        ],
        setup_checklist=SetupChecklistView(
            platform_admin_exists=status.setup_checklist.platform_admin_exists,
            durable_storage=status.setup_checklist.durable_storage,
            tenant_quota_configured=status.setup_checklist.tenant_quota_configured,
            health_scheduler_enabled=status.setup_checklist.health_scheduler_enabled,
            instance_sweeper_enabled=status.setup_checklist.instance_sweeper_enabled,
            all_secrets_resolved=status.setup_checklist.all_secrets_resolved,
        ),
        encrypted_secret_store_available=status.encrypted_secret_store_available,
    )


_SETTINGS_SPEC = ListSpec[SettingItemView](
    sorts={
        **attr_sorts("key", "revision"),
        "label": lambda s: s.label.lower(),
        "page": lambda s: s.page.lower(),
        "apply": lambda s: s.apply.value,
        "source": lambda s: s.source.value,
    },
    default_sort=None,
    search=lambda s: (
        s.key,
        s.label,
        s.description,
        s.page,
        s.section,
        " ".join(s.source_variables),
    ),
)


# ----------------------------------------------------------------------------- routes


@router.get(
    "/settings",
    response_model=SettingsCatalogList,
    summary="Platform settings catalog, effective values, sources and pending-restart flags",
)
def list_settings(
    g: ViewDep,
    service: SettingsServiceDep,
    query: ListQueryDep,
    page: Annotated[str | None, Query(max_length=100)] = None,
    page_id: Annotated[str | None, Query(max_length=100)] = None,
    section: Annotated[str | None, Query(max_length=100)] = None,
    apply: SettingApply | None = None,
    source: SettingSource | None = None,
    editable: bool | None = None,
    pending_restart: bool | None = None,
) -> SettingsCatalogList:
    may_manage = service.can_manage(g.principal)
    all_states = service.list_settings(g.principal)
    pending_total = sum(1 for s in all_states if s.pending_restart)
    views = [
        _item_view(s, may_manage=may_manage)
        for s in all_states
        if (page is None or s.entry.page == page)
        and (page_id is None or s.entry.page_id == page_id)
        and (section is None or s.entry.section == section)
        and (apply is None or s.entry.apply is apply)
        and (source is None or s.source is source)
        and (editable is None or s.entry.editable is editable)
        and (pending_restart is None or s.pending_restart is pending_restart)
    ]
    sliced = paginate(views, query, _SETTINGS_SPEC)
    page_items = list(sliced.items)
    return SettingsCatalogList(
        items=page_items,
        pages=_group_by_page(page_items),
        pending_restart_count=pending_total,
        **sliced.meta(),
    )


@router.get(
    "/settings/status",
    response_model=SettingsStatusView,
    summary="Pending restarts, overridden environment variables, bootstrap and secret references",
)
def get_settings_status(g: ViewDep, service: SettingsServiceDep) -> SettingsStatusView:
    return _status_view(service.status(g.principal))


@router.get(
    "/settings/{setting_key}",
    response_model=SettingItemView,
    summary="One platform setting catalog entry and its resolved state",
)
def get_setting(setting_key: str, g: ViewDep, service: SettingsServiceDep) -> SettingItemView:
    state = service.get_setting(g.principal, setting_key)
    return _item_view(state, may_manage=service.can_manage(g.principal))


@router.put(
    "/settings/{setting_key}",
    response_model=SettingItemView,
    summary="Validate and store a platform setting value (effective at next start in T70)",
)
def update_setting(
    setting_key: str,
    body: UpdateSettingRequest,
    g: ManageDep,
    service: SettingsServiceDep,
    idempotency_key: IdempotencyKeyDep,
) -> Any:
    scoped_idem = domain_key(g.principal, f"PUT /api/v1/settings/{setting_key}", idempotency_key)
    state, replayed = service.set_setting(
        g.principal,
        setting_key,
        body.value,
        expected_revision=body.revision,
        idempotency_key=scoped_idem,
    )
    view = _item_view(state, may_manage=True)
    headers: dict[str, str] = {}
    if idempotency_key is not None:
        headers["Idempotent-Replayed"] = "true" if replayed else "false"
    return JSONResponse(view.model_dump(mode="json"), status_code=200, headers=headers)


@router.delete(
    "/settings/{setting_key}",
    response_model=SettingItemView,
    summary="Reset a stored platform setting back to its environment or default value",
)
def reset_setting(
    setting_key: str,
    g: ManageDep,
    service: SettingsServiceDep,
    revision: Annotated[
        int | None,
        Query(ge=0, description="Optional compare-and-set revision."),
    ] = None,
) -> SettingItemView:
    state = service.reset_setting(g.principal, setting_key, expected_revision=revision)
    return _item_view(state, may_manage=True)
