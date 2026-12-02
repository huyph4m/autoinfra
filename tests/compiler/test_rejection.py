"""AC2: unapproved or invalid revisions are rejected with no allocation made."""

from __future__ import annotations

import pytest

from cyberrange.compiler import CompilationError

from .conftest import Env, window
from .topologies import approved, draft, draft_with_errors, inline_topology


def _snapshot(env: Env) -> tuple[object, ...]:
    return (
        env.reservations.list(),
        env.allocations.list(include_released=True),
    )


def test_unapproved_revision_is_rejected_with_no_side_effect(env: Env) -> None:
    before = _snapshot(env)
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(draft(inline_topology()), window=window(), actor="alice")
    assert err.value.code == "revision_not_approved"
    assert err.value.source_revision_id == "rev_t10draft"
    assert _snapshot(env) == before == ((), ())


def test_invalid_revision_surfaces_diagnostics_and_makes_no_allocation(env: Env) -> None:
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(draft_with_errors(inline_topology()), window=window(), actor="alice")
    assert err.value.code == "revision_not_approved"
    codes = [d["code"] for d in err.value.details["diagnostics"]]
    assert "inspection_bypass" in codes
    assert env.reservations.list() == ()
    assert env.allocations.list(include_released=True) == ()


def test_rejection_is_audited_before_any_side_effect(env: Env) -> None:
    with pytest.raises(CompilationError):
        env.compiler.compile(draft(inline_topology()), window=window(), actor="bob")
    failures = env.audit.find(action="compiler.compile")
    assert failures and failures[-1].outcome.value == "failure"


def test_external_enclave_on_a_site_without_access_is_rejected() -> None:
    """T23: no longer ``unsupported_element``; the T20 operation-support check rejects it
    because the site's access adapter is missing (the mock site offers four families)."""
    from cyberrange.domain import ImageRef, Node, Port, PortType, Topology
    from cyberrange.inventory import InMemoryInventoryStore

    from .conftest import make_env

    topology = Topology(
        name="poc",
        tenant="tenant-a",
        nodes=(
            Node(
                id="ext",
                type="external_enclave",
                role="external_enclave",
                ports=(Port(id="t0", type=PortType.TUNNEL),),
            ),
            Node(
                id="web",
                type="vm",
                role="application",
                image=ImageRef(name="web", version="1"),
                ports=(Port(id="t0", type=PortType.TUNNEL),),
            ),
        ),
        links=({"id": "s2s", "type": "encrypted_site_to_site", "endpoints": ["ext:t0", "web:t0"]},),
    )
    env = make_env(InMemoryInventoryStore())
    with pytest.raises(CompilationError) as err:
        env.compiler.compile(approved(topology), window=window(), actor="alice")
    assert err.value.code == "unsupported_operation"
    assert {u["family"] for u in err.value.details["unsupported"]} == {"access"}
    assert env.reservations.list() == ()
