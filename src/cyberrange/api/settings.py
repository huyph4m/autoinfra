"""API settings: storage backend, sessions, quotas and job execution (tasks T16, T45).

Everything the composition root needs that is not code. Defaults are conservative and
fail closed: in-memory storage, **no user exists** until a platform administrator is
bootstrapped (every request is 401 until someone signs in) and no tenant quota (every
reservation is denied until a quota is configured, either here or in the policy bundle).

There is deliberately **no setting that selects a header-trusting identity**: the
non-production test identity (:mod:`cyberrange.api.testing`) can only be passed as a Python
argument to ``create_app``, and the retired ``CYBERRANGE_IDENTITY`` variable is refused.
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from cyberrange.domain import DomainValidationError, QuotaRequest
from cyberrange.identity import IdentityConfig

SECRET_REF_PATTERN = r"^secret://[a-z0-9][a-z0-9._/-]{0,254}$"
_SECRET_REF_RE = re.compile(SECRET_REF_PATTERN)
_ENDPOINT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{0,252}:([0-9]{1,5})$")
_PUBLIC_KEY_RE = re.compile(r"^[A-Za-z0-9+/=_.:-]{1,400}$")


class EsxiSiteSettings(BaseModel):
    """How one ``provider: esxi`` inventory site is backed (task T30).

    The default is the in-memory :class:`FakeVSphereClient`. The real ``PyVmomiClient`` is
    chosen only by ``client="pyvmomi"`` **and** ``allow_real_vcenter=True`` for that site
    (a deliberate two-key opt-in; either alone is refused at startup). The vCenter endpoint
    and its credential *reference* come from the inventory entry, never from here.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    client: Literal["fake", "pyvmomi"] = "fake"
    allow_real_vcenter: bool = False

    @model_validator(mode="after")
    def _opt_in(self) -> Self:
        if self.client == "pyvmomi" and not self.allow_real_vcenter:
            raise DomainValidationError(
                "the real vCenter client needs an explicit per-site opt-in "
                "(allow_real_vcenter=true)",
                code="real_vcenter_not_opted_in",
            )
        if self.client == "fake" and self.allow_real_vcenter:
            raise DomainValidationError(
                "allow_real_vcenter is set but the site's client is not pyvmomi",
                code="invalid_settings",
            )
        return self


class BootstrapAdminSettings(BaseModel):
    """The first platform administrator, created once at start-up (task T40, T45).

    The password is never configured here: ``password_ref`` is a ``secret://`` reference
    resolved through the operator-managed ``CR_SECRET_<REF>_PASSWORD`` environment variable
    (decision D11). If any platform administrator already exists nothing is created and the
    existing one is not reset.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    login: str
    display_name: str = "Platform administrator"
    tenant: str
    password_ref: str = Field(pattern=SECRET_REF_PATTERN)


class BootstrapAssignmentSettings(BaseModel):
    """One initial role assignment applied at start-up (task T48, decision D17).

    Approver-grade built-in roles (``security_approver``, ``tenant_admin``, ...) are never
    minted through the API (invariant 15), so the operator seeds the first holders here, at
    the same trust level as ``bootstrap_admin``. ``user`` is the login (the identifier the
    bootstrap administrator uses), ``role`` a built-in role other than ``platform_admin``
    (that stays the user's flag) and ``tenant`` a tenant the user belongs to. Applied
    idempotently and audited with a system actor; an unknown user, role or tenant stops
    start-up.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    user: str
    role: str
    tenant: str


class VirtualizationIssueThresholds(BaseModel):
    """Rule thresholds for read-only virtualization monitoring issues (amendment A4.2, A4.4)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_cpu_percent: int = Field(default=90, ge=1, le=100)
    host_memory_percent: int = Field(default=90, ge=1, le=100)
    datastore_used_percent: int = Field(default=85, ge=1, le=100)


class Settings(BaseModel):
    """Configuration of one API process. Immutable; parsed with ``extra="forbid"``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    storage: Literal["memory", "sqlite"] = "memory"
    """``memory`` keeps all state in the process; ``sqlite`` keeps the control-plane state
    (audit, revisions, reservations, workflows, runs, approvals, access, API jobs) in
    ``data_dir``. The simulated provider's infrastructure is always in memory."""
    data_dir: Path | None = None
    """Directory for sqlite files, evidence artifacts and exported packages. Required for
    ``sqlite``; with ``memory`` a temporary directory is used and removed on close."""
    identity: Literal["none"] = "none"
    """Retired (task T45). Identity is always sessions; the only value accepted is the
    fail-closed ``none``, so no setting can select a header-trusting identity. Kept so that
    callers written before T45 (the operator CLI) still construct ``Settings``."""
    identity_config: IdentityConfig = Field(default_factory=IdentityConfig)
    """Password policy, scrypt cost, lockout and session lifetimes (task T40)."""
    bootstrap_admin: BootstrapAdminSettings | None = None
    """The first platform administrator, created once from a ``secret://`` reference."""
    bootstrap_assignments: tuple[BootstrapAssignmentSettings, ...] = ()
    """Initial role assignments applied at start-up (decision D17); see
    :class:`BootstrapAssignmentSettings`."""
    max_request_bytes: int = Field(default=2 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024)
    """Largest accepted request body; larger bodies are refused with 413 before parsing."""
    inventory_file: Path | None = None
    """Inventory YAML (mock sites only in this build); default: the shipped mock sample."""
    tenant_quotas: Mapping[str, Mapping[str, int]] = Field(default_factory=dict)
    """Per-tenant concurrent-usage limits (``QuotaRequest`` fields). Empty: the policy
    bundle's limits apply, and a tenant without a limit is denied."""
    esxi_sites: Mapping[str, EsxiSiteSettings] = Field(default_factory=dict)
    """Per ``provider: esxi`` site: which vSphere client backs it. A site without an entry
    uses the in-memory fake. An entry for a site that is not an ESXi site of the inventory
    is refused at startup."""
    job_executor: Literal["thread", "inline"] = "thread"
    """``thread`` runs long operations on a background pool. ``inline`` runs them on the
    request thread (tests and debugging only; it blocks the request)."""
    job_workers: int = Field(default=4, ge=1, le=64)
    access_client_pool: str = "10.99.0.0/24"
    access_gateway_endpoint: str = "vpn.range.invalid:51820"
    access_gateway_public_key: str = "SIMULATED-GATEWAY-PUBLIC-KEY"
    signing_key_ref: str = "secret://runs/api/manifest-signing"
    probe_seed: int = Field(default=11, ge=0)
    health_scheduler: bool = False
    """Run the integration health scheduler on a daemon thread for the life of the app (task
    T50). Off by default, so tests and existing apps start no thread; deployments turn it on."""
    health_period_seconds: float = Field(default=5.0, gt=0, le=3600)
    """How often the scheduler looks for due checks (each integration has its own interval)."""
    instance_sweeper: bool = False
    """Run the instance expiry sweeper on a daemon thread for the life of the app (task T53).
    Off by default, so tests and existing apps start no thread; deployments turn it on."""
    instance_sweeper_period_seconds: float = Field(default=30.0, gt=0, le=3600)
    """How often the sweeper looks for instances to warn or expire."""
    audit_page_max: int = Field(default=500, ge=1, le=5000)
    knowledge_dir: Path | None = None
    """Where the knowledge center keeps uploaded demo videos and attachments (task T55), as
    content-addressed files. Default: ``knowledge/`` under ``data_dir`` (or the temporary
    directory with in-memory storage)."""
    knowledge_max_video_bytes: int = Field(
        default=500 * 1024 * 1024, ge=1024, le=64 * 1024 * 1024 * 1024
    )
    """Largest uploaded demo video (decision D12: default 500 MB)."""
    knowledge_max_attachment_bytes: int = Field(
        default=25 * 1024 * 1024, ge=1024, le=4 * 1024 * 1024 * 1024
    )
    knowledge_tenant_quota_bytes: int = Field(
        default=5 * 1024 * 1024 * 1024, ge=1024, le=1024 * 1024 * 1024 * 1024
    )
    """Per-tenant limit on stored plus in-flight knowledge center upload bytes."""
    knowledge_upload_ttl_seconds: int = Field(default=24 * 60 * 60, ge=60, le=30 * 24 * 3600)
    """An upload not completed in this time is abandoned and reaped (frees its quota)."""
    knowledge_max_uploads_per_tenant: int = Field(default=20, ge=1, le=1000)
    """Uploads in progress at once per tenant."""
    knowledge_max_presentation_bytes: int = Field(
        default=100 * 1024 * 1024, ge=1024, le=4 * 1024 * 1024 * 1024
    )
    """Largest uploaded presentation deck (.pptx, amendment A4.2 / A4.6)."""
    knowledge_max_document_bytes: int = Field(
        default=25 * 1024 * 1024, ge=1024, le=4 * 1024 * 1024 * 1024
    )
    """Largest uploaded document block (.pdf, .docx, .pptx, amendment A4.2 / A4.6)."""
    virtualization_monitor: bool = False
    """Run the read-only virtualization platform collector (amendment A4.2, A4.4)."""
    virtualization_poll_seconds: int = Field(default=300, ge=60, le=3600)
    """Default polling interval for monitored virtualization platforms (60 to 3600 s)."""
    virtualization_poll_timeout_seconds: int = Field(default=30, ge=5, le=300)
    """Per-poll deadline for a virtualization platform snapshot (5 to 300 s)."""
    virtualization_history_days: int = Field(default=30, ge=1, le=365)
    """Retention window for hourly virtualization utilization history (1 to 365 days)."""
    virtualization_issue_thresholds: VirtualizationIssueThresholds = Field(
        default_factory=VirtualizationIssueThresholds
    )
    """Utilization warning thresholds for host CPU, host memory and datastore usage."""
    secret_store_key_ref: str | None = None
    """Deployment-only secret:// reference to the master key for the encrypted secret store
    (amendment A4.2, task T72, decision D18)."""

    _env_vars: dict[str, tuple[str, ...]] = PrivateAttr(default_factory=dict)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Settings):
            return NotImplemented
        return self.__dict__ == other.__dict__

    @property
    def env_variables_by_field(self) -> Mapping[str, tuple[str, ...]]:
        """Environment variables that supplied fields on this ``Settings`` instance."""
        return MappingProxyType(dict(self._env_vars))

    def with_env_provenance(self, env_vars: Mapping[str, tuple[str, ...]]) -> Self:
        """Attach environment-variable provenance without mutating public fields."""
        self._env_vars = {k: tuple(v) for k, v in env_vars.items() if v}
        return self

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.storage == "sqlite" and self.data_dir is None:
            raise DomainValidationError("sqlite storage needs data_dir", code="invalid_settings")
        for tenant, limits in self.tenant_quotas.items():
            QuotaRequest.parse(dict(limits))  # unknown or negative fields are rejected
            if not tenant or tenant.strip() != tenant:
                raise DomainValidationError("empty tenant in quotas", code="invalid_settings")
        try:
            net = ipaddress.ip_network(self.access_client_pool, strict=True)
        except (ValueError, TypeError):
            raise DomainValidationError(
                "access_client_pool must be a canonical IPv4 CIDR",
                code="invalid_cidr",
            ) from None
        if not isinstance(net, ipaddress.IPv4Network):
            raise DomainValidationError(
                "access_client_pool must be an IPv4 CIDR",
                code="invalid_cidr",
            )
        endpoint_match = _ENDPOINT_RE.fullmatch(self.access_gateway_endpoint)
        if endpoint_match is None or not (1 <= int(endpoint_match.group(1)) <= 65535):
            raise DomainValidationError(
                "access_gateway_endpoint must be host:port with port 1..65535",
                code="invalid_endpoint",
            )
        if (
            _PUBLIC_KEY_RE.fullmatch(self.access_gateway_public_key) is None
            or "PRIVATE" in self.access_gateway_public_key.upper()
        ):
            raise DomainValidationError(
                "access_gateway_public_key must be valid single-line public key text",
                code="invalid_public_key",
            )
        if _SECRET_REF_RE.fullmatch(self.signing_key_ref) is None:
            raise DomainValidationError(
                "signing_key_ref must be a secret:// reference",
                code="invalid_secret_ref",
            )
        if (
            self.secret_store_key_ref is not None
            and _SECRET_REF_RE.fullmatch(self.secret_store_key_ref) is None
        ):
            raise DomainValidationError(
                "secret_store_key_ref must be a secret:// reference",
                code="invalid_secret_ref",
            )
        policy = self.identity_config.password_policy
        if policy.min_length > policy.max_length:
            raise DomainValidationError(
                "password_policy.min_length cannot exceed max_length",
                code="invalid_settings",
            )
        if (
            self.identity_config.session_idle_seconds
            > self.identity_config.session_absolute_seconds
        ):
            raise DomainValidationError(
                "session_idle_seconds cannot exceed session_absolute_seconds",
                code="invalid_settings",
            )
        return self

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self:
        """Read ``CYBERRANGE_STORAGE``, ``_DATA_DIR``, ``_INVENTORY_FILE``, ``_JOB_EXECUTOR``,
        ``_MAX_REQUEST_BYTES``, ``_HEALTH_SCHEDULER`` (``true``/``false``),
        ``_HEALTH_PERIOD_SECONDS``, ``_INSTANCE_SWEEPER``,
        ``_INSTANCE_SWEEPER_PERIOD_SECONDS``, ``_KNOWLEDGE_DIR``,
        ``_KNOWLEDGE_MAX_VIDEO_BYTES``, ``_KNOWLEDGE_MAX_ATTACHMENT_BYTES``,
        ``_KNOWLEDGE_TENANT_QUOTA_BYTES``, ``_KNOWLEDGE_UPLOAD_TTL_SECONDS``,
        ``_KNOWLEDGE_MAX_UPLOADS_PER_TENANT``, ``_KNOWLEDGE_MAX_PRESENTATION_BYTES``,
        ``_KNOWLEDGE_MAX_DOCUMENT_BYTES``, ``_VIRTUALIZATION_MONITOR``,
        ``_VIRTUALIZATION_POLL_SECONDS``, ``_VIRTUALIZATION_POLL_TIMEOUT_SECONDS``,
        ``_VIRTUALIZATION_HISTORY_DAYS``, ``_SECRET_STORE_KEY_REF``,
        ``CYBERRANGE_BOOTSTRAP_ADMIN_{LOGIN,DISPLAY_NAME,TENANT,
        PASSWORD_REF}``, ``CYBERRANGE_BOOTSTRAP_ASSIGNMENTS`` (comma-separated
        ``login:role:tenant``) and ``CYBERRANGE_ESXI_REAL_SITES`` (comma-separated site names that
        opt in to the real vCenter client; each gets ``client=pyvmomi``,
        ``allow_real_vcenter=true``). Unset variables keep the defaults; unknown values are
        rejected. The retired ``CYBERRANGE_IDENTITY`` is refused (code
        ``identity_setting_retired``; only the fail-closed ``none`` is tolerated) so nobody believes
        a header identity is switched on."""
        env = os.environ if environ is None else environ
        values: dict[str, Any] = {}
        env_sources: dict[str, tuple[str, ...]] = {}
        for field, name in (
            ("storage", "CYBERRANGE_STORAGE"),
            ("data_dir", "CYBERRANGE_DATA_DIR"),
            ("inventory_file", "CYBERRANGE_INVENTORY_FILE"),
            ("job_executor", "CYBERRANGE_JOB_EXECUTOR"),
            ("max_request_bytes", "CYBERRANGE_MAX_REQUEST_BYTES"),
            ("health_scheduler", "CYBERRANGE_HEALTH_SCHEDULER"),
            ("health_period_seconds", "CYBERRANGE_HEALTH_PERIOD_SECONDS"),
            ("instance_sweeper", "CYBERRANGE_INSTANCE_SWEEPER"),
            ("instance_sweeper_period_seconds", "CYBERRANGE_INSTANCE_SWEEPER_PERIOD_SECONDS"),
            ("knowledge_dir", "CYBERRANGE_KNOWLEDGE_DIR"),
            ("knowledge_max_video_bytes", "CYBERRANGE_KNOWLEDGE_MAX_VIDEO_BYTES"),
            ("knowledge_max_attachment_bytes", "CYBERRANGE_KNOWLEDGE_MAX_ATTACHMENT_BYTES"),
            ("knowledge_tenant_quota_bytes", "CYBERRANGE_KNOWLEDGE_TENANT_QUOTA_BYTES"),
            ("knowledge_upload_ttl_seconds", "CYBERRANGE_KNOWLEDGE_UPLOAD_TTL_SECONDS"),
            (
                "knowledge_max_uploads_per_tenant",
                "CYBERRANGE_KNOWLEDGE_MAX_UPLOADS_PER_TENANT",
            ),
            (
                "knowledge_max_presentation_bytes",
                "CYBERRANGE_KNOWLEDGE_MAX_PRESENTATION_BYTES",
            ),
            ("knowledge_max_document_bytes", "CYBERRANGE_KNOWLEDGE_MAX_DOCUMENT_BYTES"),
            ("virtualization_monitor", "CYBERRANGE_VIRTUALIZATION_MONITOR"),
            ("virtualization_poll_seconds", "CYBERRANGE_VIRTUALIZATION_POLL_SECONDS"),
            (
                "virtualization_poll_timeout_seconds",
                "CYBERRANGE_VIRTUALIZATION_POLL_TIMEOUT_SECONDS",
            ),
            ("virtualization_history_days", "CYBERRANGE_VIRTUALIZATION_HISTORY_DAYS"),
            ("secret_store_key_ref", "CYBERRANGE_SECRET_STORE_KEY_REF"),
        ):
            if name in env and env[name] != "":
                values[field] = env[name]
                env_sources[field] = (name,)
        raw_identity = env.get("CYBERRANGE_IDENTITY", "")
        if raw_identity not in ("", "none"):
            raise DomainValidationError(
                "CYBERRANGE_IDENTITY is retired: identity is always sessions; unset the variable",
                code="identity_setting_retired",
            )
        if raw_identity == "none":
            values["identity"] = "none"
            env_sources["identity"] = ("CYBERRANGE_IDENTITY",)
        boot: dict[str, str] = {}
        boot_vars: list[str] = []
        for field, name in (
            ("login", "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN"),
            ("display_name", "CYBERRANGE_BOOTSTRAP_ADMIN_DISPLAY_NAME"),
            ("tenant", "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT"),
            ("password_ref", "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF"),
        ):
            if env.get(name, "") != "":
                boot[field] = env[name]
                boot_vars.append(name)
        if boot:
            values["bootstrap_admin"] = boot
            env_sources["bootstrap_admin"] = tuple(boot_vars)
        entries = [e.strip() for e in env.get("CYBERRANGE_BOOTSTRAP_ASSIGNMENTS", "").split(",")]
        assignments = []
        for entry in (e for e in entries if e):
            parts = entry.split(":")
            if len(parts) != 3 or not all(parts):
                raise DomainValidationError(
                    "CYBERRANGE_BOOTSTRAP_ASSIGNMENTS entries are login:role:tenant",
                    code="invalid_settings",
                )
            assignments.append({"user": parts[0], "role": parts[1], "tenant": parts[2]})
        if assignments:
            values["bootstrap_assignments"] = assignments
            env_sources["bootstrap_assignments"] = ("CYBERRANGE_BOOTSTRAP_ASSIGNMENTS",)
        real = [n.strip() for n in env.get("CYBERRANGE_ESXI_REAL_SITES", "").split(",")]
        real = [n for n in real if n]
        if real:
            values["esxi_sites"] = {
                n: {"client": "pyvmomi", "allow_real_vcenter": True} for n in sorted(set(real))
            }
            env_sources["esxi_sites"] = ("CYBERRANGE_ESXI_REAL_SITES",)
        return cls.model_validate(values).with_env_provenance(env_sources)
