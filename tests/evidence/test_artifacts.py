"""Artifact models: immutability, the secret guard, and fail-closed parsing (invariant 8)."""

from __future__ import annotations

import pytest

from cyberrange.domain import DomainValidationError, ImmutableError
from cyberrange.evidence import NewArtifact, StoredArtifact

from .conftest import new_artifact


def test_stored_artifact_is_frozen() -> None:
    record = StoredArtifact.parse(
        {
            "id": "art_000001",
            "tenant": "tenant-a",
            "reservation_id": "res_000001",
            "correlation_id": "cor_000001",
            "name": "x.json",
            "kind": "ground_truth",
            "content_hash": "sha256:" + "0" * 64,
            "size_bytes": 3,
            "retention_class": "standard",
            "restricted": False,
            "retention_hold": False,
            "created_at": "2026-01-02T00:00:00Z",
        }
    )
    with pytest.raises((ImmutableError, TypeError, ValueError)):
        record.name = "y.json"  # type: ignore[misc]


def test_labels_reject_secret_named_keys() -> None:
    with pytest.raises(DomainValidationError):
        new_artifact(labels={"password": "hunter2"})


def test_labels_reject_command_keys() -> None:
    with pytest.raises(DomainValidationError):
        new_artifact(labels={"script": "rm -rf /"})


def test_labels_accept_secret_reference() -> None:
    record = new_artifact(labels={"key_ref": "secret://evidence/key"})
    assert record.labels["key_ref"] == "secret://evidence/key"


def test_locator_rejects_credentialed_url() -> None:
    with pytest.raises(DomainValidationError):
        new_artifact(locator="https://user:pass@example.com/evidence")


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(DomainValidationError):
        NewArtifact.parse(
            {
                "tenant": "tenant-a",
                "reservation_id": "res_000001",
                "correlation_id": "cor_000001",
                "name": "x.json",
                "kind": "ground_truth",
                "surprise": True,
            }
        )


def test_name_with_slash_is_rejected() -> None:
    with pytest.raises(DomainValidationError):
        new_artifact(name="a/b.json")


def test_unknown_kind_is_rejected() -> None:
    with pytest.raises(DomainValidationError):
        new_artifact(kind="made_up_kind")
