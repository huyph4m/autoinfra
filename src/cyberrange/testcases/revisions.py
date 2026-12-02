"""Immutable, versioned test-case revisions (plan §6.1 "pinned revisions").

A :class:`TestCaseRevision` is a frozen record: a test case, its monotonically increasing
revision number, and the content hash a stimulus plan and run manifest pin. Once created
it never changes; a new version of a test case is a new revision with the next number.
"""

from __future__ import annotations

from pydantic import PositiveInt, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    ContentHash,
    DomainModel,
    IdPrefix,
    Name,
    UtcDatetime,
    prefixed_id,
)
from cyberrange.testcases.models import TestCase, TestCaseId

TestCaseRevisionId = prefixed_id(IdPrefix.TEST_CASE_REVISION)


class TestCaseRef(DomainModel):
    """A pinned test-case revision and the chosen variant (what a plan records)."""

    test_case_id: TestCaseId  # type: ignore[valid-type]
    number: PositiveInt
    content_hash: ContentHash
    variant_id: Name


class TestCaseRevision(DomainModel):
    """One immutable revision of a logical test case (``test_case_id`` is the lineage)."""

    id: TestCaseRevisionId  # type: ignore[valid-type]
    test_case_id: TestCaseId  # type: ignore[valid-type]
    number: PositiveInt
    content_hash: ContentHash
    test_case: TestCase
    created_by: Name
    created_at: UtcDatetime
    comment: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> TestCaseRevision:
        if self.content_hash != self.test_case.compute_hash():
            raise PydanticCustomError(
                "content_hash_mismatch", "content_hash does not match the test-case content"
            )
        if self.test_case_id != self.test_case.id:
            raise PydanticCustomError(
                "test_case_id_mismatch", "revision test_case_id differs from the test case id"
            )
        return self

    def ref(self, variant_id: str) -> TestCaseRef:
        """A pin for ``variant_id`` (which must be a variant of the test case)."""
        self.test_case.variant(variant_id)
        return TestCaseRef(
            test_case_id=self.test_case_id,
            number=self.number,
            content_hash=self.content_hash,
            variant_id=variant_id,
        )
