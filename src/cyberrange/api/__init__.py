"""REST API: FastAPI application, composition root and routes (task T16; plan §3, §4.1, §13).

Public surface (import from ``cyberrange.api``):

* :func:`create_app` - the application factory (``uvicorn "cyberrange.api:create_app" --factory``).
* :class:`Settings` - storage (memory/sqlite), sessions, bootstrap administrator, quotas, job
  executor.
* :func:`build_services` / :class:`Services` - the composition root wiring every package.
* :class:`IdentityProvider` with :class:`SessionIdentityProvider` (the default) and
  :class:`DenyAllIdentityProvider`; the NON-PRODUCTION header identity is
  ``cyberrange.api.testing.TestHeaderIdentityProvider`` (a Python argument, never a setting).
* :func:`openapi_document` - the OpenAPI schema committed at ``docs/openapi.json``; regenerate
  it with ``python -m cyberrange.api.export_openapi`` (a test fails when it is stale).

Design notes live in the module docstrings: :mod:`cyberrange.api.context` (the order every route
follows: authenticate, tenant-scoped lookup, authorize, act), :mod:`cyberrange.api.errors`
(problem responses), :mod:`cyberrange.api.jobs` (long-running operations as job resources) and
:mod:`cyberrange.api.store` (idempotency records).
"""

from typing import Any

from cyberrange.api.app import create_app
from cyberrange.api.identity import (
    DenyAllIdentityProvider,
    IdentityProvider,
    SessionIdentityProvider,
)
from cyberrange.api.services import Services, build_services
from cyberrange.api.settings import Settings


def openapi_document() -> dict[str, Any]:
    """The OpenAPI schema of the application as shipped (deterministic)."""
    from cyberrange.api.export_openapi import openapi_document as build

    return build()


__all__ = [
    "DenyAllIdentityProvider",
    "IdentityProvider",
    "Services",
    "SessionIdentityProvider",
    "Settings",
    "build_services",
    "create_app",
    "openapi_document",
]
