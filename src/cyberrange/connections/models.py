"""Connection records (task T46).

A :class:`Connection` is a saved, named connection to an external system. It holds the
endpoint and non-secret settings (validated by the type's schema) and the credential **only as
``secret://`` references**, one per secret version. The model has no field a secret value
could occupy; the name and description are screened.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, Field, PositiveInt, StringConstraints, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.adapters import ConnectionRef, ProbeResult
from cyberrange.adapters.connection import ConnectionTypeName
from cyberrange.domain import (
    ConnectionId,
    DomainModel,
    FrozenMap,
    Name,
    SecretRef,
    Text,
    UtcDatetime,
    looks_like_secret_value,
)


def _no_secret(value: str) -> str:
    if looks_like_secret_value(value):
        raise PydanticCustomError(
            "secret_value_forbidden", "text looks like it carries a credential"
        )
    return value


ConnectionName = Annotated[
    str,
    StringConstraints(min_length=1, max_length=100, strip_whitespace=True),
    AfterValidator(_no_secret),
]
SafeText = Annotated[Text, AfterValidator(_no_secret)]


class ConnectionScope(StrEnum):
    TENANT = "tenant"
    """Owned and managed by one tenant; usable only by it."""
    PLATFORM = "platform"
    """Owned by platform administrators; usable by a tenant only when shared with it."""


class ConnectionStatus(StrEnum):
    ENABLED = "enabled"
    DISABLED = "disabled"


class CredentialVersion(DomainModel):
    """One version of the credential: the reference that holds its value."""

    version: PositiveInt
    ref: SecretRef


class Connection(DomainModel):
    id: ConnectionId
    name: ConnectionName
    description: SafeText = ""
    connection_type: ConnectionTypeName
    scope: ConnectionScope
    tenant: Name | None
    """Owning tenant; ``None`` for a platform connection."""
    shared_with: tuple[Name, ...] = ()
    """Tenants a platform connection is shared with (always empty for a tenant connection)."""
    endpoint: str | None = None
    settings: FrozenMap[str, str | int | bool] = Field(default_factory=dict)
    credentials: tuple[CredentialVersion, ...] = ()
    """Credential references by version, oldest first; the last is current. Empty: none."""
    tls_verify: bool = True
    ca_ref: SecretRef | None = None
    status: ConnectionStatus = ConnectionStatus.ENABLED
    owner: Name
    revision: PositiveInt = 1
    created_at: UtcDatetime
    updated_at: UtcDatetime
    last_probe: ProbeResult | None = None

    @model_validator(mode="after")
    def _consistent(self) -> Connection:
        if (self.scope is ConnectionScope.TENANT) != (self.tenant is not None):
            raise PydanticCustomError(
                "scope_tenant_mismatch", "a tenant connection names its tenant, a platform one none"
            )
        if self.scope is ConnectionScope.TENANT and self.shared_with:
            raise PydanticCustomError("share_tenant_scope", "only a platform connection is shared")
        versions = [c.version for c in self.credentials]
        if versions != list(range(1, len(versions) + 1)):
            raise PydanticCustomError("credential_versions", "credential versions are 1..n")
        return self

    @property
    def secret_version(self) -> int:
        return self.credentials[-1].version if self.credentials else 1

    @property
    def credential(self) -> SecretRef | None:
        return self.credentials[-1].ref if self.credentials else None

    def credential_for(self, version: int) -> SecretRef | None:
        return next((c.ref for c in self.credentials if c.version == version), None)

    def reference(self) -> ConnectionRef:
        """What a workload context carries: ID, type and the version in force now."""
        return ConnectionRef(
            connection_id=self.id,
            connection_type=self.connection_type,
            secret_version=self.secret_version,
        )

    def usable_by(self, tenant: str) -> bool:
        if self.scope is ConnectionScope.TENANT:
            return self.tenant == tenant
        return tenant in self.shared_with

    def managed_by_tenant(self, tenant: str) -> bool:
        return self.scope is ConnectionScope.TENANT and self.tenant == tenant
