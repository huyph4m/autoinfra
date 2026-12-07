"""T66 acceptance criterion 3: ``docs/acceptance.md`` has a row for each of TR-1 to TR-11
naming the exact tests that prove it and what still needs real infrastructure; fails if any
target is omitted or any named test does not exist."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
ACCEPTANCE_DOC = ROOT / "docs" / "acceptance.md"
EXPECTED_TARGETS = tuple(f"TR-{i}" for i in range(1, 12))
PYTEST_REF_RE = re.compile(r"`(tests/[A-Za-z0-9_./-]+\.py)::([A-Za-z_][A-Za-z0-9_]*)`")
PLAYWRIGHT_REF_RE = re.compile(r"`(frontend/e2e/[A-Za-z0-9_./-]+\.spec\.ts)`")


@dataclass(frozen=True)
class TargetRow:
    target: str
    requirement: str
    pytest_refs: tuple[tuple[str, str], ...]
    playwright_refs: tuple[str, ...]
    real_infra: str


def parse_target_matrix(markdown: str, *, root: Path = ROOT) -> dict[str, TargetRow]:
    """Parse the TR-1..TR-11 table in ``docs/acceptance.md`` and validate completeness and
    existence of every cited test."""
    section_match = re.search(
        r"^## Revision 2 target requirements \(TR-1 to TR-11\)$(.*?)(?=^## |\Z)",
        markdown,
        re.S | re.M,
    )
    if section_match is None:
        raise ValueError("missing '## Revision 2 target requirements (TR-1 to TR-11)' section")

    rows: dict[str, TargetRow] = {}
    for raw_line in section_match.group(1).splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) != 4 or cells[0] in ("Target", "") or set(cells[0]) <= {"-"}:
            continue
        target, requirement, tests_cell, real_infra = cells
        if target in rows:
            raise ValueError(f"duplicate row for {target}")
        py_refs = tuple(PYTEST_REF_RE.findall(tests_cell))
        pw_refs = tuple(PLAYWRIGHT_REF_RE.findall(tests_cell))
        if not py_refs:
            raise ValueError(f"{target} cites no pytest test (`tests/...py::test_*`)")
        if not real_infra:
            raise ValueError(f"{target} omits 'Still needs real infrastructure' column")
        rows[target] = TargetRow(
            target=target,
            requirement=requirement,
            pytest_refs=py_refs,
            playwright_refs=pw_refs,
            real_infra=real_infra,
        )

    missing_targets = [t for t in EXPECTED_TARGETS if t not in rows]
    if missing_targets:
        raise ValueError(f"omitted target requirements: {', '.join(missing_targets)}")

    for row in rows.values():
        for rel_path, func_name in row.pytest_refs:
            file_path = root / rel_path
            if not file_path.is_file():
                raise FileNotFoundError(f"{row.target} cites missing test file: {rel_path}")
            source = file_path.read_text(encoding="utf-8")
            if not re.search(rf"^(?:async\s+)?def {re.escape(func_name)}\(", source, re.M):
                raise LookupError(
                    f"{row.target} cites missing top-level test function: {rel_path}::{func_name}"
                )
        for pw_path in row.playwright_refs:
            if not (root / pw_path).is_file():
                raise FileNotFoundError(
                    f"{row.target} cites missing Playwright spec file: {pw_path}"
                )

    return rows


def test_acceptance_matrix_covers_tr1_through_tr11_and_all_cited_tests_exist() -> None:
    markdown = ACCEPTANCE_DOC.read_text(encoding="utf-8")
    rows = parse_target_matrix(markdown)
    assert tuple(rows) == EXPECTED_TARGETS
    for target_id in EXPECTED_TARGETS:
        row = rows[target_id]
        assert row.requirement
        assert len(row.pytest_refs) >= 2
        assert row.real_infra


def test_parser_fails_when_a_target_is_omitted() -> None:
    markdown = ACCEPTANCE_DOC.read_text(encoding="utf-8")
    without_tr7 = "\n".join(
        line for line in markdown.splitlines() if not line.lstrip().startswith("| TR-7 |")
    )
    with pytest.raises(ValueError, match="TR-7"):
        parse_target_matrix(without_tr7)


def test_parser_fails_when_a_named_test_function_or_file_does_not_exist() -> None:
    markdown = ACCEPTANCE_DOC.read_text(encoding="utf-8")
    bad_func = markdown.replace(
        "test_target_a_scenario_lifecycle_with_provisioning_fault",
        "test_nonexistent_function_9999",
        1,
    )
    with pytest.raises(LookupError, match="test_nonexistent_function_9999"):
        parse_target_matrix(bad_func)

    bad_file = markdown.replace(
        "tests/e2e/targets/test_targets.py",
        "tests/e2e/targets/test_missing_file.py",
        1,
    )
    with pytest.raises(FileNotFoundError, match=r"test_missing_file\.py"):
        parse_target_matrix(bad_file)
