"""Shared builders for the node definition registry tests."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

from cyberrange.catalog import (
    PERMISSION_APPROVE,
    PERMISSION_MANAGE,
    DefinitionRegistry,
    DefinitionStore,
    InMemoryDefinitionStore,
    PackageLimits,
    SqliteDefinitionStore,
)
from cyberrange.domain import (
    FixedClock,
    PlatformRole,
    Principal,
    RecordingAuditSink,
    SequentialIdFactory,
)

TENANT = "tenant-a"
OTHER_TENANT = "tenant-b"
MARKER = "hunter2-MARKER-9f3a"
"""A planted credential: no error, view or audit event may ever contain it."""

AUTHOR_ROLE = "acme.definition_author"
APPROVER_ROLE = "acme.definition_approver"
READER_ROLE = "acme.reader"


class RolePermissionMap:
    """Test permissions by role (the T41 catalog does not list definition permissions yet)."""

    def __init__(self) -> None:
        self.by_role = {
            AUTHOR_ROLE: {PERMISSION_MANAGE},
            APPROVER_ROLE: {PERMISSION_APPROVE},
            PlatformRole.PLATFORM_ADMIN.value: {PERMISSION_MANAGE, PERMISSION_APPROVE},
            READER_ROLE: set(),
        }

    def holds(self, principal: Principal, permission: str) -> bool:
        return any(permission in self.by_role.get(r, ()) for r in principal.roles)


def who(identity: str, role: str = AUTHOR_ROLE, tenant: str = TENANT) -> Principal:
    return Principal(id=identity, tenant=tenant, roles=(role,))


AUTHOR = who("author-1")
OTHER_AUTHOR = who("author-2")
APPROVER = who("approver-1", APPROVER_ROLE)
PLATFORM_ADMIN = who("admin-1", PlatformRole.PLATFORM_ADMIN.value)
READER = who("reader-1", READER_ROLE)
OTHER_TENANT_AUTHOR = who("author-9", tenant=OTHER_TENANT)
OTHER_TENANT_APPROVER = who("approver-9", APPROVER_ROLE, OTHER_TENANT)

SIM_FILE = "iac/main.sim.yaml"
SIM_BODY = b"engine: simulated\nnode_kind: vm\noutputs:\n- management_address\n"


def manifest(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": "acme-sensor",
        "version": "1.0.0",
        "display_name": "Acme sensor",
        "category": "security",
        "kind": "sensor",
        "description": "A sensor appliance for tests.",
        "ports": [{"id": "mgmt", "type": "management"}, {"id": "mon0", "type": "mirror"}],
        "parameter_schema": {
            "type": "object",
            "properties": {"hostname": {"type": "string", "format": "hostname"}},
            "required": ["hostname"],
        },
        "health_checks": [{"name": "reachable", "kind": "icmp"}],
        "engine": {
            "name": "simulated",
            "entry_point": SIM_FILE,
            "inputs": ["hostname"],
            "outputs": ["management_address"],
        },
    }
    data.update(copy.deepcopy(overrides))
    return data


def _path(key: str) -> str:
    """``iac__main_tf`` -> ``iac/main.tf``; keys that already contain a dot are paths."""
    if "." in key:
        return key
    head, _, stem = key.replace("__", "/").rpartition("_")
    return f"{head}.{stem}"


def files(**extra: bytes) -> dict[str, bytes]:
    return {SIM_FILE: SIM_BODY, **{_path(k): v for k, v in extra.items()}}


def make_store(kind: str, tmp_path: Path) -> DefinitionStore:
    if kind == "memory":
        return InMemoryDefinitionStore()
    return SqliteDefinitionStore(tmp_path / "defs.db", tmp_path / "blobs")


def make_registry(
    kind: str,
    tmp_path: Path,
    *,
    rules: tuple[Any, ...] = (),
    limits: PackageLimits | None = None,
) -> tuple[DefinitionRegistry, RecordingAuditSink, DefinitionStore]:
    audit = RecordingAuditSink()
    store = make_store(kind, tmp_path)
    registry = DefinitionRegistry(
        store=store,
        clock=FixedClock(),
        ids=SequentialIdFactory(),
        audit=audit,
        permissions=RolePermissionMap(),
        rules=rules,
        **({} if limits is None else {"limits": limits}),
    )
    return registry, audit, store
