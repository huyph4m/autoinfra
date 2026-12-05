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

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cyberrange.domain import DomainValidationError, QuotaRequest
from cyberrange.identity import IdentityConfig

SECRET_REF_PATTERN = r"^secret://[A-Za-z0-9][A-Za-z0-9_./-]{0,200}$"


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

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.storage == "sqlite" and self.data_dir is None:
            raise DomainValidationError("sqlite storage needs data_dir", code="invalid_settings")
        for tenant, limits in self.tenant_quotas.items():
            QuotaRequest.parse(dict(limits))  # unknown or negative fields are rejected
            if not tenant:
                raise DomainValidationError("empty tenant in quotas", code="invalid_settings")
        return self

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self:
        """Read ``CYBERRANGE_STORAGE``, ``_DATA_DIR``, ``_INVENTORY_FILE``, ``_JOB_EXECUTOR``,
        ``_MAX_REQUEST_BYTES``, ``_HEALTH_SCHEDULER`` (``true``/``false``),
        ``_HEALTH_PERIOD_SECONDS``, ``_INSTANCE_SWEEPER``,
        ``_INSTANCE_SWEEPER_PERIOD_SECONDS``, ``_KNOWLEDGE_DIR``,
        ``_KNOWLEDGE_MAX_VIDEO_BYTES``, ``_KNOWLEDGE_MAX_ATTACHMENT_BYTES``,
        ``_KNOWLEDGE_TENANT_QUOTA_BYTES``,
        ``CYBERRANGE_BOOTSTRAP_ADMIN_{LOGIN,DISPLAY_NAME,TENANT,
        PASSWORD_REF}``, ``CYBERRANGE_BOOTSTRAP_ASSIGNMENTS`` (comma-separated
        ``login:role:tenant``) and ``CYBERRANGE_ESXI_REAL_SITES`` (comma-separated site names that
        opt in to the real vCenter client; each gets ``client=pyvmomi``,
        ``allow_real_vcenter=true``). Unset variables keep the defaults; unknown values are
        rejected. The retired ``CYBERRANGE_IDENTITY`` is refused (code
        ``identity_setting_retired``; only the fail-closed ``none`` is tolerated) so nobody believes
        a header identity is switched on."""
        env = os.environ if environ is None else environ
        values: dict[str, object] = {}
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
        ):
            if name in env and env[name] != "":
                values[field] = env[name]
        if env.get("CYBERRANGE_IDENTITY", "") not in ("", "none"):
            raise DomainValidationError(
                "CYBERRANGE_IDENTITY is retired: identity is always sessions; unset the variable",
                code="identity_setting_retired",
            )
        boot = {
            field: env[name]
            for field, name in (
                ("login", "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN"),
                ("display_name", "CYBERRANGE_BOOTSTRAP_ADMIN_DISPLAY_NAME"),
                ("tenant", "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT"),
                ("password_ref", "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF"),
            )
            if env.get(name, "") != ""
        }
        if boot:
            values["bootstrap_admin"] = boot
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
        real = [n.strip() for n in env.get("CYBERRANGE_ESXI_REAL_SITES", "").split(",")]
        real = [n for n in real if n]
        if real:
            values["esxi_sites"] = {
                n: {"client": "pyvmomi", "allow_real_vcenter": True} for n in sorted(set(real))
            }
        return cls.model_validate(values)
