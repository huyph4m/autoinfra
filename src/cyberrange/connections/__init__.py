"""Saved connections to external systems (task T46; decisions D11, D13).

``ConnectionService`` stores connections (endpoint and non-secret settings validated by a
type's schema, credential as ``secret://`` references), tests them through the adapter
contract's health probe, rotates credentials to a new secret version, and answers a
launch-time reference that adapters resolve through ``target_for``. See ``service`` for the
rights and visibility rules and ``secrets`` for the operator-managed secret stores.
"""

from cyberrange.connections.defaults import (
    build_connection_service,
    operator_secret_store,
    simulated_adapters,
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
from cyberrange.connections.probe import run_probe
from cyberrange.connections.secrets import (
    ChainSecretStore,
    EnvSecretStore,
    FileSecretStore,
    InMemorySecretStore,
    SecretStore,
    secret_variable,
)
from cyberrange.connections.service import (
    CONNECTION_MANAGE,
    CONNECTION_USE,
    CatalogConnectionPermissions,
    CompositeUsageIndex,
    ConnectionPermissions,
    ConnectionService,
    ConnectionUsage,
    UsageIndex,
)
from cyberrange.connections.store import (
    ConnectionStore,
    InMemoryConnectionStore,
    SqliteConnectionStore,
)
from cyberrange.connections.types import ConnectionTypeRegistry

__all__ = [
    "CONNECTION_MANAGE",
    "CONNECTION_USE",
    "CatalogConnectionPermissions",
    "ChainSecretStore",
    "CompositeUsageIndex",
    "Connection",
    "ConnectionDisabledError",
    "ConnectionInUseError",
    "ConnectionPermissionError",
    "ConnectionPermissions",
    "ConnectionScope",
    "ConnectionService",
    "ConnectionStatus",
    "ConnectionStore",
    "ConnectionTypeRegistry",
    "ConnectionUsage",
    "CredentialVersion",
    "EnvSecretStore",
    "FileSecretStore",
    "InMemoryConnectionStore",
    "InMemorySecretStore",
    "SecretStore",
    "SecretUnresolvedError",
    "SqliteConnectionStore",
    "UsageIndex",
    "build_connection_service",
    "operator_secret_store",
    "run_probe",
    "secret_variable",
    "simulated_adapters",
]
