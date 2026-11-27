"""API settings: storage backend, identity provider, quotas and job execution (task T16).

Everything the composition root needs that is not code. Defaults are conservative and
fail closed: in-memory storage, **no identity provider** (every request is 401 until one is
chosen) and no tenant quota (every reservation is denied until a quota is configured, either
here or in the policy bundle).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from cyberrange.domain import DomainValidationError, QuotaRequest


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
    identity: Literal["none", "test_headers"] = "none"
    """``none`` rejects every request (401). ``test_headers`` trusts ``X-Test-*`` request
    headers and is **not for production**; a real identity provider is injected through
    ``create_app(identity_provider=...)``."""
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
    audit_page_max: int = Field(default=500, ge=1, le=5000)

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
        """Read ``CYBERRANGE_STORAGE``, ``_DATA_DIR``, ``_IDENTITY``, ``_INVENTORY_FILE``,
        ``_JOB_EXECUTOR`` and ``CYBERRANGE_ESXI_REAL_SITES`` (comma-separated site names that
        opt in to the real vCenter client; each gets ``client=pyvmomi``,
        ``allow_real_vcenter=true``). Unset variables keep the defaults; unknown values are
        rejected."""
        env = os.environ if environ is None else environ
        values: dict[str, object] = {}
        for field, name in (
            ("storage", "CYBERRANGE_STORAGE"),
            ("data_dir", "CYBERRANGE_DATA_DIR"),
            ("identity", "CYBERRANGE_IDENTITY"),
            ("inventory_file", "CYBERRANGE_INVENTORY_FILE"),
            ("job_executor", "CYBERRANGE_JOB_EXECUTOR"),
        ):
            if name in env and env[name] != "":
                values[field] = env[name]
        real = [n.strip() for n in env.get("CYBERRANGE_ESXI_REAL_SITES", "").split(",")]
        real = [n for n in real if n]
        if real:
            values["esxi_sites"] = {
                n: {"client": "pyvmomi", "allow_real_vcenter": True} for n in sorted(set(real))
            }
        return cls.model_validate(values)
