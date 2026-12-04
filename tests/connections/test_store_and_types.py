"""Stores (both implementations behind one protocol), the type registry and the model."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from cyberrange.adapters import ConnectionRequirement, SettingSpec
from cyberrange.adapters.mock import mock_manifest
from cyberrange.connections import (
    Connection,
    ConnectionScope,
    ConnectionTypeRegistry,
    CredentialVersion,
)
from cyberrange.domain import DEFAULT_EPOCH, AdapterFamily, ConflictError, NotFoundError

from .conftest import REF, TENANT, Harness


def test_the_store_enforces_revisions_and_names(h: Harness) -> None:
    cid = h.simulated(name="One")
    stored = h.store.get(cid)
    h.store.update(stored.evolve(revision=2), expected_revision=1)
    with pytest.raises(ConflictError) as stale:
        h.store.update(stored.evolve(revision=2), expected_revision=1)
    assert stale.value.details["current_revision"] == 2
    other = h.simulated(name="Two")
    with pytest.raises(ConflictError) as clash:
        h.store.update(h.store.get(other).evolve(name="one"), expected_revision=1)
    assert clash.value.code == "connection_name_taken"
    with pytest.raises(ConflictError):
        h.store.add(stored)
    with pytest.raises(NotFoundError):
        h.store.get("con_424242")
    with pytest.raises(NotFoundError):
        h.store.delete("con_424242")
    with pytest.raises(NotFoundError):
        h.store.update(stored.evolve(id="con_424242"), expected_revision=1)


def test_the_listing_is_sorted_by_name_then_id(h: Harness) -> None:
    for name in ("b", "A", "c"):
        h.simulated(name=name)
    assert [c.name for c in h.store.list_all()] == ["A", "b", "c"]


def test_a_sqlite_store_survives_a_reopen(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from cyberrange.connections import SqliteConnectionStore

    path = tmp_path / "c.db"
    first = SqliteConnectionStore(path)
    now = DEFAULT_EPOCH
    record = Connection(
        id="con_000001",
        name="kept",
        connection_type="simulated",
        scope=ConnectionScope.TENANT,
        tenant=TENANT,
        owner="a",
        created_at=now,
        updated_at=now,
        credentials=(CredentialVersion(version=1, ref={"ref": REF}),),  # type: ignore[arg-type]
    )
    first.add(record)
    first.close()
    second = SqliteConnectionStore(path)
    assert second.get("con_000001") == record
    second.close()


def test_the_model_refuses_inconsistent_records() -> None:

    now = DEFAULT_EPOCH
    base = {
        "id": "con_000001",
        "name": "x",
        "connection_type": "simulated",
        "owner": "a",
        "created_at": now,
        "updated_at": now,
    }
    with pytest.raises(ValidationError):
        Connection(**base, scope=ConnectionScope.TENANT, tenant=None)
    with pytest.raises(ValidationError):
        Connection(**base, scope=ConnectionScope.PLATFORM, tenant=TENANT)
    with pytest.raises(ValidationError):
        Connection(**base, scope=ConnectionScope.TENANT, tenant=TENANT, shared_with=("b",))
    with pytest.raises(ValidationError):
        Connection(
            **base,
            scope=ConnectionScope.TENANT,
            tenant=TENANT,
            credentials=(CredentialVersion(version=2, ref={"ref": REF}),),  # type: ignore[arg-type]
        )
    with pytest.raises(ValidationError):
        Connection(**{**base, "name": "password=hunter2"}, scope="tenant", tenant=TENANT)


def test_the_registry_knows_the_builtins_and_is_extensible() -> None:
    types = ConnectionTypeRegistry.default()
    assert types.names() == [
        "container_host",
        "git_source",
        "simulated",
        "vcenter",
        "vpn_gateway",
    ]
    iac = ConnectionRequirement(
        connection_type="iac_engine",
        label="IaC engine",
        settings=(SettingSpec(name="host", is_endpoint=True, required=True),),
    )
    types.register(iac)
    types.register(iac)  # the same definition again is a no-op
    assert types.get("iac_engine") == iac
    with pytest.raises(ConflictError) as clash:
        types.register(iac.evolve(label="Different"))
    assert clash.value.code == "connection_type_conflict"


def test_types_come_from_manifests() -> None:
    types = ConnectionTypeRegistry()
    types.register_manifest(mock_manifest(AdapterFamily.COMPUTE))
    assert types.names() == ["simulated"]
    bare = mock_manifest(AdapterFamily.NETWORK).evolve(connection=None).sealed()
    types.register_manifest(bare)  # declares nothing: ignored
    assert types.names() == ["simulated"]
