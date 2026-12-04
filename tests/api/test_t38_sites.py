"""T38: inventory text loaded through api.sites gets the kernel YAML limits."""

from __future__ import annotations

import pytest

from cyberrange.api.sites import load_inventory_checked
from cyberrange.domain import DEFAULT_MAX_DOCUMENT_BYTES, DomainValidationError


def test_alias_document_rejected() -> None:
    text = "sites: &s []\nother: *s\n"
    with pytest.raises(DomainValidationError) as err:
        load_inventory_checked(text)
    assert err.value.code == "yaml_alias_forbidden"


def test_oversize_document_rejected() -> None:
    text = "sites: []\n# " + "x" * DEFAULT_MAX_DOCUMENT_BYTES + "\n"
    with pytest.raises(DomainValidationError) as err:
        load_inventory_checked(text)
    assert err.value.code == "document_too_large"
