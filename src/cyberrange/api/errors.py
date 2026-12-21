"""Stable problem responses (task T16; plan §3, CLAUDE.md "Errors").

Every failure leaves the API as ``application/problem+json``::

    {
      "type":   "urn:cyberrange:problem:<code>",
      "title":  "<short, fixed text for the HTTP status>",
      "status": 409,
      "code":   "<the CyberRangeError code, stable and machine-readable>",
      "detail": "<human message>",
      "details": { ... JSON-friendly context, e.g. diagnostics or reasons ... },
      "instance": "<request path>"
    }

``code`` comes from :class:`~cyberrange.domain.CyberRangeError`; the HTTP status is a function
of the error class and, for a few codes, of the code itself (:func:`status_for`). Unexpected
exceptions become a generic 500 ``internal_error`` and are logged, never echoed; invariant
violations (a bug or tampering) are likewise 500 with a fixed message.
"""

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from cyberrange.access import AccessError, CredentialRevocationFailed, TeardownIncompleteError
from cyberrange.adapters import AdapterError
from cyberrange.catalog import TemplateError
from cyberrange.compiler import CompilationError
from cyberrange.domain import (
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    InvalidTransitionError,
    InvariantViolationError,
    NotFoundError,
    PolicyDeniedError,
    UnauthenticatedError,
)
from cyberrange.os_customization import (
    AiAgentCustomizationError,
    GuestTransportError,
    OsCustomizationExecutionError,
)
from cyberrange.poc import PocError
from cyberrange.runs import (
    AdapterCallError,
    RunError,
    RunNotFoundError,
)
from cyberrange.workflow import WorkflowError, WorkflowNotFoundError

LOG = logging.getLogger("cyberrange.api")
PROBLEM_MEDIA_TYPE = "application/problem+json"

_CODE_STATUS: dict[str, int] = {
    # a precondition of the resource's state, not a policy refusal
    "run_not_approved": 409,
    "run_approval_invalid": 409,
    "approval_required": 403,
    "extension_limit": 409,
    "rollback_failed": 500,
    # evidence recovery (task T37): an unbound package is a state precondition, not bad input
    "recovery_unbound": 409,
    # transport and browser-session guards (task T45)
    "request_too_large": 413,
    "csrf_invalid": 403,
    "csrf_origin": 403,
    "tenant_required": 422,
    # per-user knowledge asset download allowance (task T58, T55 review carry)
    "download_rate_limited": 429,
}


class ServiceUnavailableError(CyberRangeError):
    """A dependency the platform needs is down; the same request may succeed later (HTTP 503
    with ``Retry-After``). Carries ``retry_after_seconds`` in ``details``."""

    default_code = "service_unavailable"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        retry_after_seconds: int = 30,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            message,
            code=code,
            details={**(details or {}), "retry_after_seconds": retry_after_seconds},
        )


def status_for(exc: CyberRangeError) -> int:
    """The HTTP status of a domain error (by code first, then by class)."""
    if exc.code in _CODE_STATUS:
        return _CODE_STATUS[exc.code]
    if isinstance(exc, UnauthenticatedError):
        return 401
    if isinstance(exc, ServiceUnavailableError):
        return 503
    if isinstance(exc, PolicyDeniedError):
        return 403
    if isinstance(exc, NotFoundError | RunNotFoundError | WorkflowNotFoundError):
        return 404
    if isinstance(exc, ConflictError | InvalidTransitionError):  # idempotency conflicts too
        return 409
    if isinstance(exc, DomainValidationError | TemplateError | AiAgentCustomizationError):
        return 422
    if isinstance(exc, OsCustomizationExecutionError):
        return 409
    if isinstance(exc, GuestTransportError):
        return 502
    if isinstance(exc, CompilationError):
        return 422 if "unsupported" in exc.code or exc.code == "revision_invalid" else 409
    if isinstance(exc, WorkflowError | RunError | PocError) and not isinstance(
        exc, AdapterCallError
    ):
        return 409
    if isinstance(exc, AdapterCallError | AdapterError | CredentialRevocationFailed):
        return 502
    if isinstance(exc, TeardownIncompleteError):
        return 409
    if isinstance(exc, AccessError):
        return 409
    return 500


_TITLES = {
    400: "Bad request",
    401: "Authentication required",
    403: "Forbidden",
    404: "Not found",
    405: "Method not allowed",
    409: "Conflict",
    413: "Request too large",
    429: "Too many requests",
    422: "Unprocessable request",
    500: "Internal error",
    502: "Backend operation failed",
    503: "Service unavailable",
}


def problem(
    status: int,
    code: str,
    detail: str,
    *,
    details: dict[str, Any] | None = None,
    instance: str | None = None,
) -> dict[str, Any]:
    """The problem body (see the module docstring)."""
    body: dict[str, Any] = {
        "type": f"urn:cyberrange:problem:{code}",
        "title": _TITLES.get(status, HTTPStatus(status).phrase),
        "status": status,
        "code": code,
        "detail": detail,
        "details": details or {},
    }
    if instance is not None:
        body["instance"] = instance
    return body


def problem_response(
    status: int,
    code: str,
    detail: str,
    *,
    details: dict[str, Any] | None = None,
    instance: str | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    return JSONResponse(
        problem(status, code, detail, details=details, instance=instance),
        status_code=status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=headers,
    )


def problem_body(exc: CyberRangeError, instance: str | None = None) -> tuple[int, dict[str, Any]]:
    """``(status, problem body)`` of a domain error; invariant violations are redacted."""
    status = status_for(exc)
    if status >= 500:
        LOG.error("domain error %s: %s", exc.code, exc.message)
    if isinstance(exc, InvariantViolationError):
        # A bug or tampering: keep the stable code, never the message or details.
        return 500, problem(
            500,
            exc.code,
            "the request could not be completed because of an internal error",
            instance=instance,
        )
    return status, problem(status, exc.code, exc.message, details=exc.details, instance=instance)


def domain_problem(exc: CyberRangeError, instance: str | None = None) -> JSONResponse:
    status, body = problem_body(exc, instance)
    headers: dict[str, str] | None = None
    if status == 401:
        headers = {"WWW-Authenticate": 'Bearer realm="cyberrange"'}
    elif status in (429, 503):
        wait = exc.details.get("retry_after_seconds", 30)
        headers = {"Retry-After": str(wait if isinstance(wait, int) and wait > 0 else 30)}
    return JSONResponse(body, status_code=status, media_type=PROBLEM_MEDIA_TYPE, headers=headers)


def install_error_handlers(app: FastAPI) -> None:
    """Map every exception type to a problem response."""

    @app.exception_handler(CyberRangeError)
    async def _domain(request: Request, exc: CyberRangeError) -> JSONResponse:
        return domain_problem(exc, request.url.path)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": [str(p) for p in e.get("loc", ())], "type": e.get("type", ""), "msg": e["msg"]}
            for e in exc.errors()
        ]  # the offending input is deliberately not echoed
        return problem_response(
            422,
            "request_invalid",
            "the request does not match the API schema",
            details={"errors": errors},
            instance=request.url.path,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "route_not_found", 405: "method_not_allowed"}.get(
            exc.status_code, f"http_{exc.status_code}"
        )
        return problem_response(
            exc.status_code,
            code,
            str(exc.detail) if exc.status_code < 500 else "internal error",
            instance=request.url.path,
        )

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        LOG.exception("unhandled error serving %s", request.url.path)
        return problem_response(
            500,
            "internal_error",
            "the request could not be completed because of an internal error",
            instance=request.url.path,
        )
