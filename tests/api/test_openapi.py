"""Acceptance 6: ``docs/openapi.json`` matches the app, and a stale file fails the test."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cyberrange.api import export_openapi as export
from cyberrange.api import openapi_document

COMMITTED = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"


def test_the_committed_document_matches_the_app() -> None:
    expected = export.render(openapi_document())
    assert COMMITTED.read_text(encoding="utf-8") == expected, (
        "docs/openapi.json is stale; run: python -m cyberrange.api.export_openapi"
    )


def test_the_document_is_deterministic() -> None:
    assert export.render(openapi_document()) == export.render(openapi_document())


def test_a_stale_document_is_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stale = tmp_path / "openapi.json"
    document = json.loads(COMMITTED.read_text(encoding="utf-8"))
    document["paths"].pop("/api/v1/health")  # the app has a route the file lacks
    stale.write_text(export.render(document), encoding="utf-8")
    monkeypatch.setattr(export, "OPENAPI_PATH", stale)
    assert export.main(["--check"]) == 1
    assert export.main([]) == 0  # regenerating fixes it
    assert export.main(["--check"]) == 0
    assert stale.read_text(encoding="utf-8") == export.render(openapi_document())


def test_a_missing_document_is_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(export, "OPENAPI_PATH", tmp_path / "missing.json")
    assert export.main(["--check"]) == 1
    assert export.main(["--wat"]) == 2


def test_the_document_describes_the_contract() -> None:
    document = json.loads(COMMITTED.read_text(encoding="utf-8"))
    assert document["info"]["title"] == "Cyber Range Platform API"
    assert all(path.startswith("/api/v1/") for path in document["paths"])
    schemes = document["components"]["securitySchemes"]
    assert set(schemes) == {"BearerToken", "SessionCookie"}  # no header identity (T45)
    assert "TestHeaders" not in json.dumps(document)
    assert schemes["SessionCookie"]["in"] == "cookie"
    assert document["paths"]["/api/v1/health"]["get"]["security"] == []
    for public in ("sign-in", "accept-invitation", "complete-reset"):
        assert document["paths"][f"/api/v1/auth/{public}"]["post"]["security"] == []
    # idempotency is documented on mutating routes, and long operations answer 202
    create = document["paths"]["/api/v1/reservations"]["post"]
    assert any(p["name"] == "Idempotency-Key" for p in create["parameters"])
    assert "202" in document["paths"]["/api/v1/ranges"]["post"]["responses"]
    assert "Problem" in document["components"]["schemas"]
    for path, item in document["paths"].items():
        for method, operation in item.items():
            assert path.endswith("/health") or "401" in operation["responses"], (method, path)
