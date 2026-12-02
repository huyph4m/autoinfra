"""Test-case catalog, stimulus requirements, binding rules and resolver (task T12).

Plan §6 (all), §10.3 steps 1-5, §5 integration approach. A test case declares the desired
stimulus and evidence, not a tool; the :class:`StimulusResolver` uses capability manifests
(from the adapter registry) and the policy engine to choose the safest compatible bundle,
producing an explainable :class:`StimulusPlan` — or, with no eligible approved binding,
``NEEDS_AUTHORING`` (no silent fallback, no substitution).

Public surface (import from ``cyberrange.testcases``)
    * Catalog and mapping models - :class:`TestCase`, :class:`TestCaseVariant`,
      :class:`StimulusRequirement`, :class:`BindingRule`, :class:`BindingPredicate`,
      :class:`ExpectedObservation`, :class:`Assertion`, :class:`EnforcementMode`.
    * Revisions - :class:`TestCaseRevision`, :class:`TestCaseRef`.
    * Catalog - :class:`TestCaseCatalog`, :func:`load_catalog`, :func:`load_default_catalog`,
      :func:`default_test_cases_text`, :func:`default_binding_rules_text`.
    * Resolver - :class:`StimulusResolver`, :class:`ResolveRequest`.
    * Result - :class:`Resolution`, :class:`ResolutionStatus`, :class:`StimulusPlan`,
      :class:`RequirementBinding`, :class:`RejectedCandidate`, :class:`PhaseWindow`,
      :class:`UnmetRequirement`, :class:`Rejection`.
    * Registry of the real T11 manifests for dev and tests - :mod:`cyberrange.testcases.fixtures`.
"""

from cyberrange.testcases.catalog import (
    TestCaseCatalog,
    default_binding_rules_text,
    default_test_cases_text,
    load_catalog,
    load_default_catalog,
)
from cyberrange.testcases.models import (
    Assertion,
    BindingPredicate,
    BindingRule,
    EnforcementMode,
    ExpectedObservation,
    StimulusRequirement,
    TestCase,
    TestCaseId,
    TestCaseVariant,
)
from cyberrange.testcases.plan import (
    PhaseWindow,
    RejectedCandidate,
    Rejection,
    RequirementBinding,
    Resolution,
    ResolutionStatus,
    StimulusPlan,
    StimulusPlanId,
    UnmetRequirement,
)
from cyberrange.testcases.resolver import ResolveRequest, StimulusResolver
from cyberrange.testcases.revisions import TestCaseRef, TestCaseRevision, TestCaseRevisionId

__all__ = [
    "Assertion",
    "BindingPredicate",
    "BindingRule",
    "EnforcementMode",
    "ExpectedObservation",
    "PhaseWindow",
    "RejectedCandidate",
    "Rejection",
    "RequirementBinding",
    "Resolution",
    "ResolutionStatus",
    "ResolveRequest",
    "StimulusPlan",
    "StimulusPlanId",
    "StimulusRequirement",
    "StimulusResolver",
    "TestCase",
    "TestCaseCatalog",
    "TestCaseId",
    "TestCaseRef",
    "TestCaseRevision",
    "TestCaseRevisionId",
    "TestCaseVariant",
    "UnmetRequirement",
    "default_binding_rules_text",
    "default_test_cases_text",
    "load_catalog",
    "load_default_catalog",
]
