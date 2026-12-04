"""Default composition of the connection service (task T46).

Nothing real is reached by default: the only probing adapter registered is the in-memory mock
(``simulated`` connections). Connection types whose live adapters belong to opt-in exceptions
(vCenter, the IaC runner, the WireGuard gateway) register theirs explicitly, behind their own
site configuration, in ``ConnectionService.adapters``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from cyberrange.adapters import Adapter
from cyberrange.adapters.mock import MockProvider, build_mock_adapters
from cyberrange.connections.secrets import ChainSecretStore, EnvSecretStore, FileSecretStore
from cyberrange.connections.service import (
    CatalogConnectionPermissions,
    CompositeUsageIndex,
    ConnectionPermissions,
    ConnectionService,
)
from cyberrange.connections.store import (
    ConnectionStore,
    InMemoryConnectionStore,
    SqliteConnectionStore,
)
from cyberrange.connections.types import ConnectionTypeRegistry
from cyberrange.domain import AuditSink, Clock, IdFactory
from cyberrange.policy import RoleResolver

SECRET_DIR_VARIABLE = "CR_SECRET_DIR"
"""Optional: a directory of mounted secret files, consulted after the environment."""


def simulated_adapters(clock: Clock, ids: IdFactory, audit: AuditSink) -> dict[str, Adapter]:
    """The probing adapters of the default composition: the mock, for ``simulated``."""
    provider = MockProvider(site="simulated", ids=ids)
    site = build_mock_adapters(provider, clock=clock, ids=ids, audit=audit)
    return {"simulated": site.compute}


def operator_secret_store(environ: Mapping[str, str] | None = None) -> ChainSecretStore:
    """The operator-managed store: environment variables, then files under ``CR_SECRET_DIR``."""
    env = os.environ if environ is None else environ
    stores: list[EnvSecretStore | FileSecretStore] = [EnvSecretStore(environ)]
    directory = env.get(SECRET_DIR_VARIABLE)
    if directory:
        stores.append(FileSecretStore(Path(directory)))
    return ChainSecretStore(*stores)


def build_connection_service(
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink,
    data_dir: Path | None = None,
    environ: Mapping[str, str] | None = None,
    permissions: ConnectionPermissions | None = None,
    resolver: RoleResolver | None = None,
    store: ConnectionStore | None = None,
) -> ConnectionService:
    """sqlite under ``data_dir`` when given, else in memory."""
    if store is None:
        store = (
            SqliteConnectionStore(data_dir / "connections.db")
            if data_dir is not None
            else InMemoryConnectionStore()
        )
    return ConnectionService(
        store=store,
        types=ConnectionTypeRegistry.default(),
        secrets=operator_secret_store(environ),
        clock=clock,
        ids=ids,
        audit=audit,
        permissions=permissions or CatalogConnectionPermissions(resolver),
        usage=CompositeUsageIndex(),
        adapters=simulated_adapters(clock, ids, audit),
    )
