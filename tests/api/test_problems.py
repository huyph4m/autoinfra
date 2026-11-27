"""Acceptance 3: invalid topologies return diagnostics; domain errors return the documented
problem shape with the stable code."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from cyberrange.access import AccessError, CredentialRevocationFailed, TeardownIncompleteError
from cyberrange.api.errors import problem, status_for
from cyberrange.catalog import TemplateError, VariableError
from cyberrange.compiler import CompilationError
from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    IdempotencyConflictError,
    InvalidTransitionError,
    InvariantViolationError,
    NotFoundError,
    PolicyDeniedError,
    UnauthenticatedError,
)
from cyberrange.runs import (
    AdapterCallError,
    RunNotApprovedError,
    RunNotFoundError,
    RunPreconditionError,
    RunStateError,
)
from cyberrange.workflow import WorkflowNotFoundError, WorkflowStateError

from .conftest import AUTHOR, TRAINER, Api, Env, instantiate

PROBLEM_KEYS = {"type", "title", "status", "code", "detail", "details", "instance"}


def assert_problem(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert set(body) == PROBLEM_KEYS
    assert body["status"] == status and body["code"] == code
    assert body["type"] == f"urn:cyberrange:problem:{code}"
    assert isinstance(body["details"], dict) and body["instance"].startswith("/api/v1/")
    return body


def broken(api: Api, mutate: Any) -> dict[str, Any]:
    document = copy.deepcopy(instantiate(api))
    mutate(document)
    return document


def test_a_structurally_invalid_document_is_422_with_diagnostics(api: Api) -> None:
    document = broken(api, lambda d: d["nodes"].append(dict(d["nodes"][0])))  # duplicate node id
    response = api.post("/topologies", AUTHOR, {"topology": document})
    body = assert_problem(response, 422, "topology_invalid")
    codes = {d["code"] for d in body["details"]["diagnostics"]}
    assert "duplicate_node_id" in codes
    assert all(d["severity"] == "error" for d in body["details"]["diagnostics"])
    # nothing was stored
    assert api.get("/topologies", AUTHOR).json()["count"] == 0


def test_validate_reports_diagnostics_without_storing(api: Api) -> None:
    document = broken(api, lambda d: d.update(links=[]))  # no path between the nodes
    response = api.post("/topologies/validate", AUTHOR, {"topology": document})
    assert response.status_code == 200
    report = response.json()
    assert report["ok"] is False and report["error_count"] >= 1
    assert report["diagnostics"] and {"code", "severity", "message"} <= set(
        report["diagnostics"][0]
    )
    junk = api.post("/topologies/validate", AUTHOR, {"topology": {"name": "x", "nodes": "no"}})
    assert junk.status_code == 200 and junk.json()["ok"] is False


def test_a_semantically_invalid_draft_is_stored_with_diagnostics_and_cannot_be_approved(
    api: Api,
) -> None:
    document = broken(api, lambda d: d.update(links=[]))
    created = api.post("/topologies", AUTHOR, {"topology": document})
    assert created.status_code == 201
    draft = created.json()
    assert draft["validation"]["ok"] is False and draft["validation"]["error_count"] >= 1
    diagnostics = api.get(f"/revisions/{draft['id']}/diagnostics", AUTHOR).json()
    assert diagnostics["ok"] is False

    refused = api.post(f"/revisions/{draft['id']}/approve", AUTHOR, {})
    body = assert_problem(refused, 422, "revision_has_errors")
    assert body["details"]["diagnostics"] and body["details"]["revision_id"] == draft["id"]
    assert api.get(f"/revisions/{draft['id']}", AUTHOR).json()["status"] == "draft"


def test_unapproved_content_is_flagged_by_the_catalog(api: Api) -> None:
    document = broken(api, lambda d: d["nodes"][0].update(component="not-in-the-catalog"))
    report = api.post("/topologies/validate", AUTHOR, {"topology": document}).json()
    assert not report["ok"]
    assert any("component" in d["code"] for d in report["diagnostics"])


def test_approved_revisions_are_immutable(api: Api) -> None:
    document = instantiate(api)
    revision = api.post("/topologies", AUTHOR, {"topology": document}).json()
    api.post(f"/revisions/{revision['id']}/approve", AUTHOR, {})
    again = api.post(f"/revisions/{revision['id']}/approve", AUTHOR, {})
    assert_problem(again, 409, "revision_not_draft")
    edit = api.put(f"/revisions/{revision['id']}", AUTHOR, {"topology": document})
    assert_problem(edit, 409, "revision_immutable")


def test_not_found_conflict_and_validation_codes(api: Api, env: Env) -> None:
    assert_problem(api.get("/revisions/rev_424242", AUTHOR), 404, "revision_not_found")
    assert_problem(api.get("/revisions/not-an-id", AUTHOR), 404, "revision_not_found")
    assert_problem(api.get("/catalog/templates/nope", AUTHOR), 404, "template_not_found")
    assert_problem(api.get("/testcases/tcs_nope", AUTHOR), 404, "testcase_not_found")
    assert_problem(api.get("/no/such/route", AUTHOR), 404, "route_not_found")
    assert_problem(api.call("PATCH", "/revisions/rev_1", AUTHOR), 405, "method_not_allowed")
    bad_variable = api.post(
        "/catalog/templates/inline-dut/instantiate", AUTHOR, {"variables": {"nope": 1}}
    )
    assert_problem(bad_variable, 422, "variable_unknown")
    window = {"start": "2026-01-02T04:00:00Z", "end": "2026-01-02T00:00:00Z"}
    revision = api.post("/topologies", AUTHOR, {"topology": instantiate(api)}).json()
    api.post(f"/revisions/{revision['id']}/approve", AUTHOR, {})
    backwards = api.post(
        "/reservations", TRAINER, {"revision_id": revision["id"], "window": window}
    )
    body = assert_problem(backwards, 422, "validation_error")
    assert body["details"]["errors"][0]["type"] == "empty_time_window"
    naive = api.post(
        "/reservations",
        TRAINER,
        {
            "revision_id": revision["id"],
            "window": {"start": "2026-01-02T00:00:00", "end": "2026-01-02T04:00:00"},
        },
    )
    assert naive.status_code == 422  # a window needs a timezone
    past = api.post(
        "/reservations",
        TRAINER,
        {
            "revision_id": revision["id"],
            "window": {"start": "2025-01-01T00:00:00Z", "end": "2025-01-01T04:00:00Z"},
        },
    )
    assert_problem(past, 422, "window_in_past")


def test_request_validation_errors_do_not_echo_the_input(api: Api) -> None:
    response = api.post(
        "/topologies", AUTHOR, {"topology": {}, "comment": "x", "surprise": "SECRET-VALUE"}
    )
    body = assert_problem(response, 422, "request_invalid")
    assert "SECRET-VALUE" not in response.text
    assert body["details"]["errors"][0]["type"] == "extra_forbidden"
    not_json = api.call(
        "POST",
        "/topologies",
        AUTHOR,
        content=b"{nope",
        headers={"content-type": "application/json"},
    )
    assert_problem(not_json, 422, "request_invalid")


def test_compilation_failures_keep_their_stable_codes(api: Api, env: Env) -> None:
    draft = api.post("/topologies", AUTHOR, {"topology": instantiate(api)}).json()
    window = {"start": "2026-01-02T00:00:00Z", "end": "2026-01-02T04:00:00Z"}
    response = api.post("/reservations", TRAINER, {"revision_id": draft["id"], "window": window})
    body = assert_problem(response, 409, "revision_not_approved")
    assert body["details"]["status"] == "draft"


def test_an_unexpected_exception_is_a_generic_500(api: Api, env: Env, monkeypatch: Any) -> None:
    def boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(env.services.revisions, "validate", boom)
    response = api.get("/revisions/rev_000001/diagnostics", AUTHOR)
    assert response.status_code == 404  # unknown id never reaches the service
    document = instantiate(api)
    revision = api.post("/topologies", AUTHOR, {"topology": document})
    assert revision.status_code == 500  # submit validates through the patched method
    body = revision.json()
    assert body["code"] == "internal_error" and "secret internal detail" not in revision.text


def test_invariant_violations_are_redacted(api: Api, env: Env, monkeypatch: Any) -> None:
    def broken_store(*args: Any, **kwargs: Any) -> Any:
        raise InvariantViolationError("row 17 of table x is corrupt", code="corrupt_history")

    monkeypatch.setattr(env.services.revisions, "list", broken_store)
    response = api.get("/topologies", AUTHOR)
    body = assert_problem(response, 500, "corrupt_history")
    assert "row 17" not in response.text and body["details"] == {}


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (UnauthenticatedError("x"), 401),
        (PolicyDeniedError("x"), 403),
        (PolicyDeniedError("x", code="approval_required"), 403),
        (RunNotApprovedError("x"), 409),
        (NotFoundError("x"), 404),
        (RunNotFoundError("x"), 404),
        (WorkflowNotFoundError("x"), 404),
        (ConflictError("x"), 409),
        (IdempotencyConflictError("x"), 409),
        (InvalidTransitionError("x"), 409),
        (DomainValidationError("x"), 422),
        (TemplateError("x"), 422),
        (VariableError("x"), 422),
        (CompilationError("x", code="revision_not_approved"), 409),
        (CompilationError("x", code="unsupported_operation"), 422),
        (CompilationError("x", code="rollback_failed"), 500),
        (WorkflowStateError("x"), 409),
        (RunStateError("x"), 409),
        (RunPreconditionError("x"), 409),
        (AdapterCallError("x"), 502),
        (CredentialRevocationFailed("x"), 502),
        (TeardownIncompleteError("x"), 409),
        (AccessError("x"), 409),
        (InvariantViolationError("x"), 500),
    ],
)
def test_status_mapping(error: Exception, status: int) -> None:
    assert status_for(error) == status  # type: ignore[arg-type]


def test_problem_builder_shape() -> None:
    body = problem(409, "conflict", "msg", details={"a": 1}, instance="/x")
    assert set(body) == PROBLEM_KEYS and body["title"] == "Conflict"
    assert body["type"] == "urn:cyberrange:problem:conflict"
