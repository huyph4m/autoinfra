"""``docs/acceptance.md`` references only tests that exist, and covers every plan §13 gate
(T18 acceptance 4)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOC = ROOT / "docs" / "acceptance.md"
PLAN = ROOT / "docs" / "plan" / "implementation-plan.md"
REFERENCE = re.compile(r"`(tests/[A-Za-z0-9_./-]+\.py)::([A-Za-z_][A-Za-z0-9_]*)`")


def references() -> list[tuple[str, str]]:
    return REFERENCE.findall(DOC.read_text(encoding="utf-8"))


def plan_gates() -> list[str]:
    """The capability names of the plan §13 acceptance-gate table."""
    text = PLAN.read_text(encoding="utf-8")
    table = text.split("## Acceptance Gates", 1)[1].split("# 14.", 1)[0]
    gates = []
    for line in table.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if (
            len(cells) == 2
            and cells[0] not in ("**Capability**", "")
            and not set(cells[0]) <= {"-"}
        ):
            gates.append(cells[0])
    return gates


def test_the_plan_has_the_six_gates_this_page_must_cover() -> None:
    assert plan_gates() == [
        "Foundation",
        "Orchestrator",
        "Traffic and test selection",
        "POC",
        "Access",
        "Pilot exit",
    ]


def test_every_plan_gate_has_a_section_with_tests_and_a_real_infrastructure_statement() -> None:
    text = DOC.read_text(encoding="utf-8")
    for gate in plan_gates():
        match = re.search(rf"^## {re.escape(gate)}$(.*?)(?=^## |\Z)", text, re.S | re.M)
        assert match, f"no section for gate {gate!r}"
        body = match.group(1)
        assert REFERENCE.search(body), f"gate {gate!r} cites no test"
        assert "Needs real infrastructure" in body, f"gate {gate!r} omits what needs real infra"


def test_the_page_cites_a_meaningful_number_of_tests() -> None:
    assert len(set(references())) >= 40


@pytest.mark.parametrize(("path", "name"), sorted(set(references())))
def test_every_cited_test_exists(path: str, name: str) -> None:
    file = ROOT / path
    assert file.is_file(), f"{path} does not exist"
    source = file.read_text(encoding="utf-8")
    assert re.search(rf"^\s*(?:async\s+)?def {re.escape(name)}\(", source, re.M), (
        f"{path} defines no {name}"
    )


def test_cited_test_functions_are_collected_by_pytest_when_they_are_tests() -> None:
    """A cited ``test_*`` name that is defined but nested or commented out would pass the
    check above; it must be a top-level function."""
    for path, name in set(references()):
        if name.startswith("test_"):
            source = (ROOT / path).read_text(encoding="utf-8")
            assert re.search(rf"^(?:async\s+)?def {re.escape(name)}\(", source, re.M), (path, name)
