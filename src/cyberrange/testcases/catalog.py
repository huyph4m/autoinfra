"""The test-case catalog and binding-rule set (plan §6.1, §6.3).

:class:`TestCaseCatalog` holds immutable, numbered :class:`TestCaseRevision` records and
the :class:`BindingRule` set. The shipped catalog (``data/test_cases.yaml`` and
``data/binding_rules.yaml``) is loaded by :func:`load_default_catalog`, which goes through
:func:`load_catalog`.

**Authored content is approved content only** (invariant 9): :func:`load_catalog` — and so
every shipped catalog — refuses any test case whose safety class is ``prohibited``, which
is "rejected by policy with no override path" (plan §11). This is a fail-closed guard on
*authored* content; it is deliberately *not* on :class:`TestCaseCatalog` construction or
:meth:`add`, so that a test can build a ``prohibited`` case in memory and prove that the
resolver's policy gate (not the catalog) refuses it. A catalog built in memory can also be
extended with :meth:`add`, which assigns the next revision number for a lineage and never
rewrites an existing revision.
"""

from __future__ import annotations

import importlib.resources as resources
from collections.abc import Iterable, Mapping
from typing import Any

from cyberrange.domain import (
    Clock,
    ConflictError,
    IdFactory,
    IdPrefix,
    NotFoundError,
    PolicyDeniedError,
    SafetyClass,
    load_yaml,
)
from cyberrange.testcases.models import BindingRule, TestCase
from cyberrange.testcases.revisions import TestCaseRevision

DATA_PACKAGE = "cyberrange.testcases.data"
TEST_CASES_FILE = "test_cases.yaml"
BINDING_RULES_FILE = "binding_rules.yaml"


class TestCaseCatalog:
    """An immutable, versioned set of test cases plus the binding rules."""

    def __init__(
        self,
        revisions: Iterable[TestCaseRevision] = (),
        binding_rules: Iterable[BindingRule] = (),
    ) -> None:
        self._by_lineage: dict[str, list[TestCaseRevision]] = {}
        for revision in revisions:
            self._insert(revision)
        self._rules: tuple[BindingRule, ...] = tuple(binding_rules)
        self._check_rules()

    # -- building ----------------------------------------------------------------------

    def _insert(self, revision: TestCaseRevision) -> None:
        lineage = self._by_lineage.setdefault(revision.test_case_id, [])
        if any(r.number == revision.number for r in lineage):
            raise ConflictError(
                f"revision {revision.number} of {revision.test_case_id} already exists",
                code="duplicate_test_case_revision",
            )
        expected = len(lineage) + 1
        if revision.number != expected:
            raise ConflictError(
                f"revision number {revision.number} is not the next ({expected}) for "
                f"{revision.test_case_id}",
                code="non_monotonic_revision",
            )
        lineage.append(revision)

    def _check_rules(self) -> None:
        ids = [r.id for r in self._rules]
        if len(set(ids)) != len(ids):
            raise ConflictError("duplicate binding-rule id", code="duplicate_binding_rule")

    def add(
        self,
        test_case: TestCase,
        *,
        clock: Clock,
        ids: IdFactory,
        created_by: str,
        comment: str = "",
    ) -> TestCaseRevision:
        """Catalogue a new revision of ``test_case``, numbered after its predecessors."""
        number = len(self._by_lineage.get(test_case.id, [])) + 1
        revision = TestCaseRevision(
            id=ids.new_id(IdPrefix.TEST_CASE_REVISION),
            test_case_id=test_case.id,
            number=number,
            content_hash=test_case.compute_hash(),
            test_case=test_case,
            created_by=created_by,
            created_at=clock.now(),
            comment=comment,
        )
        self._insert(revision)
        return revision

    # -- lookup ------------------------------------------------------------------------

    def get(self, test_case_id: str, number: int | None = None) -> TestCaseRevision:
        """A revision by lineage id; without a number, the latest."""
        lineage = self._by_lineage.get(test_case_id)
        if not lineage:
            raise NotFoundError(
                f"test case {test_case_id} is not in the catalog", code="test_case_not_found"
            )
        if number is None:
            return lineage[-1]
        for revision in lineage:
            if revision.number == number:
                return revision
        raise NotFoundError(
            f"test case {test_case_id} has no revision {number}",
            code="test_case_revision_not_found",
        )

    def latest(self) -> tuple[TestCaseRevision, ...]:
        """The latest revision of every test case, sorted by test-case id."""
        return tuple(self._by_lineage[k][-1] for k in sorted(self._by_lineage))

    def revisions(self, test_case_id: str) -> tuple[TestCaseRevision, ...]:
        lineage = self._by_lineage.get(test_case_id, [])
        return tuple(self.get(test_case_id, r.number) for r in lineage)

    @property
    def binding_rules(self) -> tuple[BindingRule, ...]:
        return self._rules

    def __len__(self) -> int:
        return len(self._by_lineage)


def _parse_test_cases(data: Mapping[str, Any] | str) -> tuple[TestCase, ...]:
    raw = load_yaml(data) if isinstance(data, str) else data
    cases = raw.get("test_cases", []) if isinstance(raw, Mapping) else []
    return tuple(TestCase.parse(entry) for entry in cases)


def _parse_binding_rules(data: Mapping[str, Any] | str) -> tuple[BindingRule, ...]:
    raw = load_yaml(data) if isinstance(data, str) else data
    rules = raw.get("binding_rules", []) if isinstance(raw, Mapping) else []
    return tuple(BindingRule.parse(entry) for entry in rules)


def _reject_prohibited_content(test_cases: tuple[TestCase, ...]) -> None:
    """Fail closed if authored content carries a ``prohibited`` test case (invariant 9).

    Prohibited scenarios are "rejected by policy with no override path" (plan §11); they
    must never be authored into a catalog. This guards *authored* (YAML) content only — a
    test may still build a prohibited case in memory via :class:`TestCaseCatalog` to prove
    the resolver's policy gate refuses it.
    """
    prohibited = sorted(tc.id for tc in test_cases if tc.safety_class is SafetyClass.PROHIBITED)
    if prohibited:
        raise PolicyDeniedError(
            "authored catalog content may not contain a prohibited test case",
            code="prohibited_content",
            details={"test_cases": prohibited},
        )


def load_catalog(
    test_cases_yaml: str,
    binding_rules_yaml: str,
    *,
    clock: Clock,
    ids: IdFactory,
) -> TestCaseCatalog:
    """Build a catalog from YAML text, numbering each test case as revision 1.

    Refuses authored ``prohibited`` content (invariant 9); see
    :func:`_reject_prohibited_content`.
    """
    test_cases = _parse_test_cases(test_cases_yaml)
    _reject_prohibited_content(test_cases)
    catalog = TestCaseCatalog(binding_rules=_parse_binding_rules(binding_rules_yaml))
    for test_case in test_cases:
        catalog.add(test_case, clock=clock, ids=ids, created_by="catalog")
    return catalog


def default_test_cases_text() -> str:
    return resources.files(DATA_PACKAGE).joinpath(TEST_CASES_FILE).read_text(encoding="utf-8")


def default_binding_rules_text() -> str:
    return resources.files(DATA_PACKAGE).joinpath(BINDING_RULES_FILE).read_text(encoding="utf-8")


def load_default_catalog(*, clock: Clock, ids: IdFactory) -> TestCaseCatalog:
    """The curated test-case catalog shipped with the package (plan §6.1, §6.3)."""
    return load_catalog(
        default_test_cases_text(), default_binding_rules_text(), clock=clock, ids=ids
    )
