"""Acceptance 6 (deterministic runs) and acceptance 7 (single import point, documented)."""

from __future__ import annotations

import ast
import importlib
import pkgutil
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

import cyberrange.domain as domain
from cyberrange.domain import (
    AuditEvent,
    FixedClock,
    IdPrefix,
    RecordingAuditSink,
    Reservation,
    RunManifest,
    RunState,
    SequentialIdFactory,
    Topology,
    canonical_hash,
    run_state_machine,
)

from .conftest import TOPOLOGY_DATA, manifest_data

DOC = Path(__file__).resolve().parents[2] / "docs" / "domain.md"


def simulate_run() -> dict[str, Any]:
    """A miniature end-to-end flow using only injected time and IDs."""
    clock, ids, sink = FixedClock(), SequentialIdFactory(), RecordingAuditSink()
    topology = Topology.parse(TOPOLOGY_DATA)
    correlation = ids.new_id(IdPrefix.CORRELATION)
    reservation = Reservation.parse(
        {
            "id": ids.new_id(IdPrefix.RESERVATION),
            "tenant": "tenant-a",
            "owner": "trainer-1",
            "window": {"start": clock.now(), "end": clock.now() + timedelta(hours=4)},
            "correlation_id": correlation,
            "created_at": clock.now(),
        }
    )
    sink.emit(
        AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="trainer-1",
            action="reservation.create",
            subject_type="reservation",
            subject_id=reservation.id,
            tenant="tenant-a",
            correlation_id=correlation,
        )
    )
    clock.advance(30)
    manifest = RunManifest.parse(manifest_data(clock, ids))
    machine = run_state_machine(clock, subject_id=manifest.run_id)
    for state in [RunState.APPROVED, RunState.PLANNED, RunState.PROVISIONING]:
        clock.advance(5)
        machine.transition(state, actor="run-controller")
        sink.emit(
            AuditEvent.new(
                clock=clock,
                ids=ids,
                actor="run-controller",
                action="run.transition",
                subject_type="run",
                subject_id=manifest.run_id,
                tenant="tenant-a",
                correlation_id=manifest.correlation_id,
                details={"to": state.value},
            )
        )
    return {
        "topology": topology,
        "reservation": reservation,
        "manifest": manifest,
        "history": machine.history,
        "events": sink.events,
    }


def test_two_identical_runs_produce_identical_objects() -> None:
    first, second = simulate_run(), simulate_run()
    assert first == second
    assert canonical_hash(first) == canonical_hash(second)
    assert [e.to_json() for e in first["events"]] == [e.to_json() for e in second["events"]]
    assert first["manifest"].run_id == "run_000001"
    assert [e.id for e in first["events"]] == [f"evt_00000{i}" for i in range(1, 5)]


def test_library_code_does_not_read_wall_clock_or_unseeded_randomness() -> None:
    """Only SystemClock/RandomIdFactory may touch the real clock or the OS RNG."""
    root = Path(domain.__file__).parent
    allowed = {("clock.py", "SystemClock"), ("ids.py", "RandomIdFactory")}
    forbidden = {"now", "utcnow", "time", "uuid4", "uuid1", "token_hex", "random"}
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text())
        exempt = {
            id(node)
            for cls in ast.walk(tree)
            if isinstance(cls, ast.ClassDef) and (path.name, cls.name) in allowed
            for node in ast.walk(cls)
        }
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in forbidden
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id in {"datetime", "time", "uuid", "secrets"}
            ):
                assert id(node) in exempt, (path, node.lineno)


# --------------------------------------------------------------------------- acceptance 7


def test_every_public_name_is_reexported_from_the_package() -> None:
    assert domain.__all__ == sorted(set(domain.__all__), key=domain.__all__.index)
    assert len(domain.__all__) == len(set(domain.__all__))
    for name in domain.__all__:
        assert hasattr(domain, name), name
    # Every name a submodule declares public is reachable from cyberrange.domain.
    for info in pkgutil.walk_packages(domain.__path__, prefix="cyberrange.domain."):
        module = importlib.import_module(info.name)
        for name in getattr(module, "__all__", ()):
            assert name in domain.__all__, (info.name, name)
            assert getattr(domain, name) is getattr(module, name)
        # Classes defined in a submodule are public unless underscored.
        for name, value in vars(module).items():
            if (
                isinstance(value, type)
                and value.__module__ == info.name
                and not name.startswith("_")
            ):
                assert name in domain.__all__, (info.name, name)


def test_docs_list_exactly_the_public_names() -> None:
    text = DOC.read_text()
    documented = set(re.findall(r"^\| `([A-Za-z_][A-Za-z0-9_]*)` \|", text, re.MULTILINE))
    assert documented == set(domain.__all__), {
        "undocumented": sorted(set(domain.__all__) - documented),
        "stale": sorted(documented - set(domain.__all__)),
    }
