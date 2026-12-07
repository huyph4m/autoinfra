"""Platform settings catalog covering every item of amendment A4.2 (task T70, TR-13).

Every ``Settings`` field and every environment variable read by ``Settings.from_env`` maps to a
catalog entry here; ``tests/platform_settings/test_catalog_coverage.py`` fails on any drift.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from cyberrange.domain import JsonData, QuotaRequest, SettingApply, freeze
from cyberrange.platform_settings.models import CatalogEntry, SettingBounds, SettingValueType

if TYPE_CHECKING:
    from cyberrange.api.settings import Settings

ALLOW_EDIT_ESXI_SITES = False
"""Decision D20(b): ``esxi_sites`` stays read-only in Settings until the owner confirms."""

SECTION_PLATFORM = "PLATFORM CONFIGURATION"
SECTION_VIRTUALIZATION = "VIRTUALIZATION & INFRASTRUCTURE"
SECTION_USERS = "USERS, TENANTS & ACCESS"
SECTION_KNOWLEDGE = "KNOWLEDGE CENTER"
SECTION_SECURITY = "SECURITY, SECRETS & AUDIT"

PAGE_SLUGS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "Storage & data": ("storage-data", SECTION_PLATFORM),
        "API & jobs": ("api-jobs", SECTION_PLATFORM),
        "Schedulers": ("schedulers", SECTION_PLATFORM),
        "Environment & restart status": ("environment-status", SECTION_PLATFORM),
        "Advanced": ("advanced", SECTION_PLATFORM),
        "Monitoring & polling": ("monitoring-polling", SECTION_VIRTUALIZATION),
        "Inventory sites": ("inventory-sites", SECTION_VIRTUALIZATION),
        "Real vCenter opt-in": ("real-vcenter-opt-in", SECTION_VIRTUALIZATION),
        "VPN gateway": ("vpn-gateway", SECTION_VIRTUALIZATION),
        "Sign-in & session policy": ("signin-session-policy", SECTION_USERS),
        "Tenant quotas": ("tenant-quotas", SECTION_USERS),
        "Bootstrap administrator": ("bootstrap-admin", SECTION_USERS),
        "Knowledge ▸ Storage & limits": ("knowledge-storage-limits", SECTION_KNOWLEDGE),
        "Secret references": ("secret-references", SECTION_SECURITY),
        "Credential store": ("credential-store", SECTION_SECURITY),
        "Run-manifest signing": ("manifest-signing", SECTION_SECURITY),
        "Audit paging": ("audit-paging", SECTION_SECURITY),
    }
)

PAGES_IN_ORDER: tuple[str, ...] = tuple(PAGE_SLUGS.keys())


def _entry(
    *,
    key: str,
    settings_field: str | None,
    page: str,
    label: str,
    description: str,
    value_type: SettingValueType,
    bounds: SettingBounds,
    default: Any,
    apply: SettingApply,
    editable: bool,
    source_variables: tuple[str, ...] = (),
    sub_fields: tuple[str, ...] = (),
    sensitive: bool = False,
    warning: str | None = None,
    read_only_reason: str | None = None,
) -> CatalogEntry:
    page_id, section = PAGE_SLUGS[page]
    reason = read_only_reason
    if not editable and reason is None and apply is SettingApply.DEPLOYMENT:
        if source_variables:
            vars_text = ", ".join(source_variables)
            reason = f"Deployment-only setting; configure via {vars_text}."
        else:
            reason = "Deployment-only setting; configured by the deployment launcher."
    return CatalogEntry(
        key=key,
        settings_field=settings_field,
        sub_fields=sub_fields,
        section=section,
        page=page,
        page_id=page_id,
        label=label,
        description=description,
        value_type=value_type,
        bounds=bounds,
        default=freeze(default),
        source_variables=source_variables,
        apply=apply,
        editable=editable,
        sensitive=sensitive,
        warning=warning,
        read_only_reason=reason,
    )


_QUOTA_PROPERTIES: dict[str, dict[str, Any]] = {
    name: {"type": "integer", "minimum": 0}
    for name in (
        "vcpu",
        "memory_mb",
        "storage_gb",
        "physical_duts",
        "generator_ports",
        "licenses",
        "access_grants",
    )
}

CATALOG_ENTRIES: tuple[CatalogEntry, ...] = (
    # --- Storage & data ---
    _entry(
        key="storage",
        settings_field="storage",
        page="Storage & data",
        label="Control-plane storage backend",
        description=(
            "Where control-plane records and the platform settings store live "
            "(memory or durable sqlite)."
        ),
        value_type=SettingValueType.CHOICE,
        bounds=SettingBounds(choices=("memory", "sqlite"), summary="memory, sqlite"),
        default="memory",
        source_variables=("CYBERRANGE_STORAGE",),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
        read_only_reason=(
            "Deployment-only: storage backend decides where the settings store itself lives. "
            "Set CYBERRANGE_STORAGE in the process environment."
        ),
    ),
    _entry(
        key="data_dir",
        settings_field="data_dir",
        page="Storage & data",
        label="Data directory",
        description=(
            "Directory for sqlite databases, evidence artifacts and exported packages. "
            "Required when storage is sqlite; defaults to a temporary directory in memory mode."
        ),
        value_type=SettingValueType.PATH,
        bounds=SettingBounds(summary="A filesystem path (required with sqlite)"),
        default=None,
        source_variables=("CYBERRANGE_DATA_DIR",),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
    ),
    # --- API & jobs ---
    _entry(
        key="job_executor",
        settings_field="job_executor",
        page="API & jobs",
        label="Background job executor",
        description=(
            "How asynchronous lifecycle and run jobs execute: thread pool in production, "
            "or inline on the request thread for tests and debugging."
        ),
        value_type=SettingValueType.CHOICE,
        bounds=SettingBounds(choices=("thread", "inline"), summary="thread, inline"),
        default="thread",
        source_variables=("CYBERRANGE_JOB_EXECUTOR",),
        apply=SettingApply.RESTART,
        editable=True,
        warning="inline is for tests and debugging only; it blocks the request thread.",
    ),
    _entry(
        key="job_workers",
        settings_field="job_workers",
        page="API & jobs",
        label="Background job worker threads",
        description="Maximum concurrent worker threads when job_executor is thread.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=1, maximum=64, summary="1 to 64"),
        default=4,
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="max_request_bytes",
        settings_field="max_request_bytes",
        page="API & jobs",
        label="Maximum request body size",
        description=(
            "Largest accepted HTTP request body in bytes; larger bodies are refused with 413 "
            "before parsing."
        ),
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=1024,
            maximum=64 * 1024 * 1024,
            unit="bytes",
            summary="1 KiB to 64 MiB",
        ),
        default=2 * 1024 * 1024,
        source_variables=("CYBERRANGE_MAX_REQUEST_BYTES",),
        apply=SettingApply.RESTART,
        editable=True,
    ),
    # --- Schedulers ---
    _entry(
        key="health_scheduler",
        settings_field="health_scheduler",
        page="Schedulers",
        label="Integration health scheduler",
        description="Checks each configured integration on a background schedule.",
        value_type=SettingValueType.BOOLEAN,
        bounds=SettingBounds(summary="On, off"),
        default=False,
        source_variables=("CYBERRANGE_HEALTH_SCHEDULER",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="health_period_seconds",
        settings_field="health_period_seconds",
        page="Schedulers",
        label="Health check period",
        description="How often the integration health scheduler looks for due checks.",
        value_type=SettingValueType.NUMBER,
        bounds=SettingBounds(
            exclusive_minimum=0,
            maximum=3600,
            unit="s",
            summary="Above 0, up to 3600 s",
        ),
        default=5.0,
        source_variables=("CYBERRANGE_HEALTH_PERIOD_SECONDS",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="instance_sweeper",
        settings_field="instance_sweeper",
        page="Schedulers",
        label="Instance expiry sweeper",
        description="Checks scenario instances on a background schedule to warn or expire.",
        value_type=SettingValueType.BOOLEAN,
        bounds=SettingBounds(summary="On, off"),
        default=False,
        source_variables=("CYBERRANGE_INSTANCE_SWEEPER",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="instance_sweeper_period_seconds",
        settings_field="instance_sweeper_period_seconds",
        page="Schedulers",
        label="Instance sweeper period",
        description="How often the expiry sweeper checks active scenario instances.",
        value_type=SettingValueType.NUMBER,
        bounds=SettingBounds(
            exclusive_minimum=0,
            maximum=3600,
            unit="s",
            summary="Above 0, up to 3600 s",
        ),
        default=30.0,
        source_variables=("CYBERRANGE_INSTANCE_SWEEPER_PERIOD_SECONDS",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    # --- Environment & restart status ---
    _entry(
        key="identity",
        settings_field="identity",
        page="Environment & restart status",
        label="Legacy identity selector (retired)",
        description=(
            "Retired setting. Identity is always session-authenticated; any value other than "
            "'none' stops start-up with identity_setting_retired."
        ),
        value_type=SettingValueType.CHOICE,
        bounds=SettingBounds(choices=("none",), summary="none only"),
        default="none",
        source_variables=("CYBERRANGE_IDENTITY",),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
        warning="Retired",
        read_only_reason=(
            "Retired: authentication always uses sessions. Keep CYBERRANGE_IDENTITY unset."
        ),
    ),
    # --- Advanced ---
    _entry(
        key="probe_seed",
        settings_field="probe_seed",
        page="Advanced",
        label="Simulated range probe seed",
        description="Deterministic PRNG seed for the simulated evaluation range probe.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=0, summary="0 or more"),
        default=11,
        apply=SettingApply.RESTART,
        editable=True,
        warning="Simulation only",
    ),
    # --- Monitoring & polling (Revision 3) ---
    _entry(
        key="virtualization_monitor",
        settings_field="virtualization_monitor",
        page="Monitoring & polling",
        label="Virtualization platform monitoring",
        description="Run the read-only virtualization platform inventory and metrics collector.",
        value_type=SettingValueType.BOOLEAN,
        bounds=SettingBounds(summary="On, off"),
        default=False,
        source_variables=("CYBERRANGE_VIRTUALIZATION_MONITOR",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="virtualization_poll_seconds",
        settings_field="virtualization_poll_seconds",
        page="Monitoring & polling",
        label="Default virtualization polling interval",
        description=(
            "Default polling interval for newly added virtualization platforms "
            "(each platform may override its own interval)."
        ),
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=60, maximum=3600, unit="s", summary="60 to 3600 s"),
        default=300,
        source_variables=("CYBERRANGE_VIRTUALIZATION_POLL_SECONDS",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="virtualization_poll_timeout_seconds",
        settings_field="virtualization_poll_timeout_seconds",
        page="Monitoring & polling",
        label="Virtualization poll timeout",
        description="Maximum duration allowed for one virtualization platform poll.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=5, maximum=300, unit="s", summary="5 to 300 s"),
        default=30,
        source_variables=("CYBERRANGE_VIRTUALIZATION_POLL_TIMEOUT_SECONDS",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="virtualization_history_days",
        settings_field="virtualization_history_days",
        page="Monitoring & polling",
        label="Utilization history retention",
        description="Days to retain hourly utilization averages for monitored platforms.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=1, maximum=365, unit="days", summary="1 to 365 days"),
        default=30,
        source_variables=("CYBERRANGE_VIRTUALIZATION_HISTORY_DAYS",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="virtualization_issue_thresholds",
        settings_field="virtualization_issue_thresholds",
        page="Monitoring & polling",
        label="Virtualization issue thresholds",
        description=(
            "Utilization percentages above which read-only host CPU, host memory and datastore "
            "space warnings fire."
        ),
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(
            properties={
                "host_cpu_percent": {"type": "integer", "minimum": 1, "maximum": 100, "unit": "%"},
                "host_memory_percent": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "unit": "%",
                },
                "datastore_used_percent": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "unit": "%",
                },
            },
            summary="1 to 100 % each (host CPU, host memory, datastore used)",
        ),
        default={
            "host_cpu_percent": 90,
            "host_memory_percent": 90,
            "datastore_used_percent": 85,
        },
        apply=SettingApply.LIVE,
        editable=True,
    ),
    # --- Inventory sites ---
    _entry(
        key="inventory_file",
        settings_field="inventory_file",
        page="Inventory sites",
        label="Inventory sites file",
        description=(
            "Path to the inventory YAML file defining provisioning sites; None uses the "
            "shipped simulated mock site. Values set in Settings must lie inside inventory/ "
            "under data_dir."
        ),
        value_type=SettingValueType.PATH,
        bounds=SettingBounds(
            summary="Path to an inventory YAML inside <data_dir>/inventory/, or null for default"
        ),
        default=None,
        source_variables=("CYBERRANGE_INVENTORY_FILE",),
        apply=SettingApply.RESTART,
        editable=True,
    ),
    # --- Real vCenter opt-in ---
    _entry(
        key="esxi_sites",
        settings_field="esxi_sites",
        page="Real vCenter opt-in",
        label="Real vCenter provisioning opt-in sites",
        description=(
            "Per provider: esxi inventory site opt-in to the real PyVmomiClient. "
            "Sites not opted in use the in-memory fake vCenter."
        ),
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(summary="Names of provider: esxi sites in the inventory"),
        default={},
        source_variables=("CYBERRANGE_ESXI_REAL_SITES",),
        apply=SettingApply.RESTART,
        editable=ALLOW_EDIT_ESXI_SITES,
        read_only_reason=(
            "Read-only until real-vCenter UI provisioning opt-in (decision D20b) is enabled "
            "by the project owner; set CYBERRANGE_ESXI_REAL_SITES in the environment."
        ),
    ),
    # --- VPN gateway ---
    _entry(
        key="access_client_pool",
        settings_field="access_client_pool",
        page="VPN gateway",
        label="VPN client address pool",
        description="Canonical IPv4 CIDR from which client VPN tunnel addresses are allocated.",
        value_type=SettingValueType.CIDR,
        bounds=SettingBounds(summary="An IPv4 CIDR (e.g. 10.99.0.0/24)"),
        default="10.99.0.0/24",
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="access_gateway_endpoint",
        settings_field="access_gateway_endpoint",
        page="VPN gateway",
        label="VPN gateway public endpoint",
        description="External host:port written into rendered client VPN configurations.",
        value_type=SettingValueType.ENDPOINT,
        bounds=SettingBounds(
            pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}:[0-9]{1,5}$",
            summary="host:port (port 1 to 65535)",
        ),
        default="vpn.range.invalid:51820",
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="access_gateway_public_key",
        settings_field="access_gateway_public_key",
        page="VPN gateway",
        label="VPN gateway public key",
        description="Public key of the VPN access gateway (public material, never a private key).",
        value_type=SettingValueType.STRING,
        bounds=SettingBounds(
            pattern=r"^[A-Za-z0-9+/=_.:-]{1,400}$",
            summary="Single-line public key text",
        ),
        default="SIMULATED-GATEWAY-PUBLIC-KEY",
        apply=SettingApply.RESTART,
        editable=True,
    ),
    # --- Sign-in & session policy (five A4.2 groups of identity_config) ---
    _entry(
        key="identity_config.password_policy",
        settings_field="identity_config",
        sub_fields=("password_policy",),
        page="Sign-in & session policy",
        label="Password policy",
        description="Minimum/maximum password length and required character classes.",
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(
            properties={
                "min_length": {"type": "integer", "minimum": 8, "maximum": 128},
                "max_length": {"type": "integer", "minimum": 16, "maximum": 1024},
                "min_character_classes": {"type": "integer", "minimum": 1, "maximum": 4},
            },
            summary="min_length 8..128, max_length 16..1024 (min <= max), classes 1..4",
        ),
        default={"min_length": 12, "max_length": 256, "min_character_classes": 3},
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="identity_config.lockout",
        settings_field="identity_config",
        sub_fields=("max_failed_attempts", "lockout_seconds"),
        page="Sign-in & session policy",
        label="Account lockout policy",
        description="Failed sign-in attempts before temporary lockout and lockout duration.",
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(
            properties={
                "max_failed_attempts": {"type": "integer", "minimum": 1, "maximum": 100},
                "lockout_seconds": {"type": "integer", "minimum": 1, "unit": "s"},
            },
            summary="1 to 100 failed attempts; 1 s or more lockout",
        ),
        default={"max_failed_attempts": 5, "lockout_seconds": 900},
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="identity_config.sessions",
        settings_field="identity_config",
        sub_fields=(
            "session_idle_seconds",
            "session_absolute_seconds",
            "activity_interval_seconds",
        ),
        page="Sign-in & session policy",
        label="Session lifetimes and activity tracking",
        description="Idle and absolute session lifetimes and last-seen write throttle interval.",
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(
            properties={
                "session_idle_seconds": {"type": "integer", "minimum": 1, "unit": "s"},
                "session_absolute_seconds": {"type": "integer", "minimum": 1, "unit": "s"},
                "activity_interval_seconds": {"type": "integer", "minimum": 1, "unit": "s"},
            },
            summary="1 s or more each (idle <= absolute)",
        ),
        default={
            "session_idle_seconds": 1800,
            "session_absolute_seconds": 43200,
            "activity_interval_seconds": 60,
        },
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="identity_config.tokens",
        settings_field="identity_config",
        sub_fields=("invitation_ttl_seconds", "reset_ttl_seconds"),
        page="Sign-in & session policy",
        label="Invitation and password-reset token lifetimes",
        description="Expiry lifetimes for single-use invitation and credential-reset tokens.",
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(
            properties={
                "invitation_ttl_seconds": {"type": "integer", "minimum": 1, "unit": "s"},
                "reset_ttl_seconds": {"type": "integer", "minimum": 1, "unit": "s"},
            },
            summary="1 s or more each",
        ),
        default={"invitation_ttl_seconds": 7 * 86400, "reset_ttl_seconds": 3600},
        apply=SettingApply.RESTART,
        editable=True,
    ),
    _entry(
        key="identity_config.scrypt",
        settings_field="identity_config",
        sub_fields=("scrypt",),
        page="Sign-in & session policy",
        label="Password hashing scrypt cost",
        description="scrypt work factor (N, r, p) and derived key/salt byte lengths.",
        value_type=SettingValueType.OBJECT,
        bounds=SettingBounds(
            properties={
                "n": {"type": "integer", "minimum": 16, "maximum": 1048576},
                "r": {"type": "integer", "minimum": 1, "maximum": 32},
                "p": {"type": "integer", "minimum": 1, "maximum": 16},
                "key_length": {"type": "integer", "minimum": 16, "maximum": 128},
                "salt_length": {"type": "integer", "minimum": 16, "maximum": 64},
            },
            summary="Per ScryptParams (read-only advanced cryptographic parameter)",
        ),
        default={"n": 16384, "r": 8, "p": 1, "key_length": 32, "salt_length": 16},
        apply=SettingApply.RESTART,
        editable=False,
        read_only_reason=(
            "Advanced cryptographic work-factor parameters are configured in the deployment "
            "launcher only."
        ),
    ),
    # --- Tenant quotas ---
    _entry(
        key="tenant_quotas",
        settings_field="tenant_quotas",
        page="Tenant quotas",
        label="Per-tenant concurrent resource quotas",
        description=(
            "Per-tenant concurrent limits across compute, physical lab and access grants. "
            "When empty, the policy bundle's limits apply and tenants without a limit are denied."
        ),
        value_type=SettingValueType.TENANT_QUOTAS,
        bounds=SettingBounds(
            properties=_QUOTA_PROPERTIES,
            summary=(
                "Per tenant: vcpu, memory_mb, storage_gb, physical_duts, generator_ports, "
                "licenses, access_grants (each >= 0)"
            ),
        ),
        default={},
        apply=SettingApply.LIVE,
        editable=True,
    ),
    # --- Bootstrap administrator ---
    _entry(
        key="bootstrap_admin",
        settings_field="bootstrap_admin",
        page="Bootstrap administrator",
        label="Bootstrap platform administrator",
        description=(
            "First platform administrator created once at start-up from a secret:// password "
            "reference. Never displays or stores a password in clear."
        ),
        value_type=SettingValueType.STATUS,
        bounds=SettingBounds(summary="login, display_name, tenant and secret:// password_ref"),
        default=None,
        source_variables=(
            "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN",
            "CYBERRANGE_BOOTSTRAP_ADMIN_DISPLAY_NAME",
            "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT",
            "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF",
        ),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
        sensitive=True,
    ),
    _entry(
        key="bootstrap_assignments",
        settings_field="bootstrap_assignments",
        page="Bootstrap administrator",
        label="Bootstrap role assignments",
        description=(
            "Initial built-in role assignments (including approver-grade roles) applied "
            "idempotently at start-up."
        ),
        value_type=SettingValueType.LIST,
        bounds=SettingBounds(summary="login:role:tenant, comma-separated"),
        default=[],
        source_variables=("CYBERRANGE_BOOTSTRAP_ASSIGNMENTS",),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
    ),
    # --- Knowledge ▸ Storage & limits ---
    _entry(
        key="knowledge_dir",
        settings_field="knowledge_dir",
        page="Knowledge ▸ Storage & limits",
        label="Knowledge Center blob directory",
        description=(
            "Directory where uploaded Knowledge Center videos, documents and attachments are "
            "stored as content-addressed files (defaults to knowledge/ under data_dir)."
        ),
        value_type=SettingValueType.PATH,
        bounds=SettingBounds(summary="A filesystem path"),
        default=None,
        source_variables=("CYBERRANGE_KNOWLEDGE_DIR",),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
    ),
    _entry(
        key="knowledge_max_video_bytes",
        settings_field="knowledge_max_video_bytes",
        page="Knowledge ▸ Storage & limits",
        label="Maximum uploaded video size",
        description="Largest uploaded demo video accepted by the Knowledge Center.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=1024,
            maximum=64 * 1024 * 1024 * 1024,
            unit="bytes",
            summary="1 KiB to 64 GiB",
        ),
        default=500 * 1024 * 1024,
        source_variables=("CYBERRANGE_KNOWLEDGE_MAX_VIDEO_BYTES",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="knowledge_max_attachment_bytes",
        settings_field="knowledge_max_attachment_bytes",
        page="Knowledge ▸ Storage & limits",
        label="Maximum uploaded attachment size",
        description="Largest uploaded scenario attachment accepted by the Knowledge Center.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=1024,
            maximum=4 * 1024 * 1024 * 1024,
            unit="bytes",
            summary="1 KiB to 4 GiB",
        ),
        default=25 * 1024 * 1024,
        source_variables=("CYBERRANGE_KNOWLEDGE_MAX_ATTACHMENT_BYTES",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="knowledge_max_presentation_bytes",
        settings_field="knowledge_max_presentation_bytes",
        page="Knowledge ▸ Storage & limits",
        label="Maximum uploaded presentation size",
        description="Largest uploaded presentation deck (.pptx) accepted by the Knowledge Center.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=1024,
            maximum=4 * 1024 * 1024 * 1024,
            unit="bytes",
            summary="1 KiB to 4 GiB",
        ),
        default=100 * 1024 * 1024,
        source_variables=("CYBERRANGE_KNOWLEDGE_MAX_PRESENTATION_BYTES",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="knowledge_max_document_bytes",
        settings_field="knowledge_max_document_bytes",
        page="Knowledge ▸ Storage & limits",
        label="Maximum uploaded document size",
        description=(
            "Largest uploaded document block (.pdf, .docx, .pptx) accepted by the Knowledge Center."
        ),
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=1024,
            maximum=4 * 1024 * 1024 * 1024,
            unit="bytes",
            summary="1 KiB to 4 GiB",
        ),
        default=25 * 1024 * 1024,
        source_variables=("CYBERRANGE_KNOWLEDGE_MAX_DOCUMENT_BYTES",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="knowledge_tenant_quota_bytes",
        settings_field="knowledge_tenant_quota_bytes",
        page="Knowledge ▸ Storage & limits",
        label="Per-tenant Knowledge Center storage quota",
        description="Maximum stored plus in-flight Knowledge Center upload bytes per tenant.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=1024,
            maximum=1024 * 1024 * 1024 * 1024,
            unit="bytes",
            summary="1 KiB to 1 TiB",
        ),
        default=5 * 1024 * 1024 * 1024,
        source_variables=("CYBERRANGE_KNOWLEDGE_TENANT_QUOTA_BYTES",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="knowledge_upload_ttl_seconds",
        settings_field="knowledge_upload_ttl_seconds",
        page="Knowledge ▸ Storage & limits",
        label="Incomplete upload expiry",
        description="Time after which an unfinished upload is reaped and its quota freed.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(
            minimum=60,
            maximum=30 * 24 * 3600,
            unit="s",
            summary="60 s to 30 days",
        ),
        default=24 * 60 * 60,
        source_variables=("CYBERRANGE_KNOWLEDGE_UPLOAD_TTL_SECONDS",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    _entry(
        key="knowledge_max_uploads_per_tenant",
        settings_field="knowledge_max_uploads_per_tenant",
        page="Knowledge ▸ Storage & limits",
        label="Maximum concurrent uploads per tenant",
        description="Maximum Knowledge Center uploads in progress at once per tenant.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=1, maximum=1000, summary="1 to 1000"),
        default=20,
        source_variables=("CYBERRANGE_KNOWLEDGE_MAX_UPLOADS_PER_TENANT",),
        apply=SettingApply.LIVE,
        editable=True,
    ),
    # --- Secret references ---
    _entry(
        key="secret_values",
        settings_field=None,
        page="Secret references",
        label="Operator-managed secret values",
        description=(
            "Resolution status of secret:// references supplied via CR_SECRET_<REF>_* "
            "environment variables or mounted files under CR_SECRET_DIR. Secret values are "
            "never shown."
        ),
        value_type=SettingValueType.STATUS,
        bounds=SettingBounds(
            summary=(
                "CR_SECRET_<REF>_USERNAME, CR_SECRET_<REF>_PASSWORD, and _V<n>_PASSWORD "
                "(or files in CR_SECRET_DIR)"
            )
        ),
        default=None,
        source_variables=(
            "CR_SECRET_<REF>_USERNAME",
            "CR_SECRET_<REF>_PASSWORD",
            "CR_SECRET_<REF>_V<n>_PASSWORD",
            "CR_SECRET_DIR",
        ),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
        sensitive=True,
        read_only_reason=(
            "Credentials are write-only and resolved from CR_SECRET_<REF>_* environment "
            "variables or mounted files in CR_SECRET_DIR."
        ),
    ),
    # --- Credential store (Revision 3) ---
    _entry(
        key="secret_store_key_ref",
        settings_field="secret_store_key_ref",
        page="Credential store",
        label="Encrypted credential store master key reference",
        description=(
            "secret:// reference to the master key for the encrypted credential store "
            "(resolved from the environment or a mounted file only)."
        ),
        value_type=SettingValueType.SECRET_REF,
        bounds=SettingBounds(
            pattern=r"^secret://[a-z0-9][a-z0-9._/-]{0,254}$",
            summary="A secret:// reference resolved from environment or mounted file only",
        ),
        default=None,
        source_variables=("CYBERRANGE_SECRET_STORE_KEY_REF",),
        apply=SettingApply.DEPLOYMENT,
        editable=False,
        sensitive=True,
    ),
    # --- Run-manifest signing ---
    _entry(
        key="signing_key_ref",
        settings_field="signing_key_ref",
        page="Run-manifest signing",
        label="Run-manifest signing key reference",
        description="secret:// reference to the signing key used to sign evaluation run manifests.",
        value_type=SettingValueType.SECRET_REF,
        bounds=SettingBounds(
            pattern=r"^secret://[a-z0-9][a-z0-9._/-]{0,254}$",
            summary="A secret:// reference",
        ),
        default="secret://runs/api/manifest-signing",
        apply=SettingApply.RESTART,
        editable=True,
        sensitive=True,
    ),
    # --- Audit paging ---
    _entry(
        key="audit_page_max",
        settings_field="audit_page_max",
        page="Audit paging",
        label="Maximum audit log page size",
        description="Largest limit parameter accepted on GET /audit queries.",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(minimum=1, maximum=5000, summary="1 to 5000"),
        default=500,
        apply=SettingApply.RESTART,
        editable=True,
    ),
)

SETTINGS_CATALOG: Mapping[str, CatalogEntry] = MappingProxyType(
    {entry.key: entry for entry in CATALOG_ENTRIES}
)


def extract_entry_value(
    settings: Settings,
    entry: CatalogEntry,
    *,
    secret_summary: JsonData = None,
) -> JsonData:
    """Serialize the value of ``entry`` from a ``Settings`` object as immutable ``JsonData``."""
    if entry.settings_field is None:
        return freeze(secret_summary)
    raw = getattr(settings, entry.settings_field)
    if entry.settings_field in ("data_dir", "knowledge_dir", "inventory_file"):
        return None if raw is None else str(raw)
    if entry.settings_field == "esxi_sites":
        return freeze(
            {
                site: {
                    "client": cfg.client,
                    "allow_real_vcenter": cfg.allow_real_vcenter,
                }
                for site, cfg in sorted(raw.items())
            }
        )
    if entry.settings_field == "identity_config":
        if entry.sub_fields == ("password_policy",):
            return freeze(raw.password_policy.to_data())
        if entry.sub_fields == ("scrypt",):
            return freeze(raw.scrypt.to_data())
        return freeze({sub: getattr(raw, sub) for sub in entry.sub_fields})
    if entry.settings_field == "tenant_quotas":
        return freeze(
            {
                tenant: QuotaRequest.parse(dict(limits)).to_data()
                for tenant, limits in sorted(raw.items())
            }
        )
    if entry.settings_field == "bootstrap_admin":
        if raw is None:
            return None
        return freeze(
            {
                "login": raw.login,
                "display_name": raw.display_name,
                "tenant": raw.tenant,
                "password_ref": raw.password_ref,
            }
        )
    if entry.settings_field == "bootstrap_assignments":
        return freeze([{"user": a.user, "role": a.role, "tenant": a.tenant} for a in raw])
    if entry.settings_field == "virtualization_issue_thresholds":
        return freeze(
            {
                "host_cpu_percent": raw.host_cpu_percent,
                "host_memory_percent": raw.host_memory_percent,
                "datastore_used_percent": raw.datastore_used_percent,
            }
        )
    return freeze(raw)
