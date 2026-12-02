"""The run controller's catalog: a thin loader of the single shipped catalog.

There is one shipped test-case catalog and one binding-rule set, both in
:mod:`cyberrange.testcases` (``data/test_cases.yaml`` and ``data/binding_rules.yaml``), written
in the real T11 stimulus vocabulary and including multi-requirement bundles. This module only
re-exposes its text and loader under the names the run controller's callers already use; it
adds no content of its own.
"""

from __future__ import annotations

from cyberrange.domain import Clock, IdFactory
from cyberrange.testcases import (
    TestCaseCatalog,
    default_binding_rules_text,
    default_test_cases_text,
    load_default_catalog,
)

RUN_TEST_CASES_YAML = default_test_cases_text()
RUN_BINDING_RULES_YAML = default_binding_rules_text()


def load_run_catalog(*, clock: Clock, ids: IdFactory) -> TestCaseCatalog:
    """The shipped catalog (identical to ``load_default_catalog``)."""
    return load_default_catalog(clock=clock, ids=ids)
