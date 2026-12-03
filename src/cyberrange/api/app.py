"""The FastAPI application factory (task T16; plan §3 portal/API).

``create_app(settings, ...)`` builds the services (the composition root in
:mod:`cyberrange.api.services`), installs the problem-response handlers and mounts every
router under ``/api/v1``. Run it with ``uvicorn "cyberrange.api:create_app" --factory``.

Identity is pluggable: pass ``identity_provider`` (anything implementing
:class:`~cyberrange.api.identity.IdentityProvider`); otherwise ``settings.identity`` picks the
fail-closed deny-all provider (default) or the **non-production** test-header provider.
Authorization is always the T03 policy engine, tenant scoping is always applied (see
:mod:`cyberrange.api.context`).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response

from cyberrange.api.errors import PROBLEM_MEDIA_TYPE, install_error_handlers
from cyberrange.api.identity import (
    NON_PRODUCTION_HEADER,
    NON_PRODUCTION_MARKER,
    DenyAllIdentityProvider,
    IdentityProvider,
    TestHeaderIdentityProvider,
)
from cyberrange.api.routes import (
    access,
    catalog,
    definitions,
    evidence,
    governance,
    poc,
    ranges,
    reservations,
    runs,
    testcases,
    topologies,
)
from cyberrange.api.schemas import Problem
from cyberrange.api.services import Services, build_services
from cyberrange.api.settings import Settings
from cyberrange.domain import Clock, IdFactory
from cyberrange.web import mount_designer

LOG = logging.getLogger("cyberrange.api")
API_PREFIX = "/api/v1"

_DESCRIPTION = """\
REST API of the cyber range platform: catalog and templates, topologies and revisions,
reservations, ranges, test cases and stimulus-plan resolution, runs, evidence, access grants,
POC charters/sessions/bake-offs/closeout (`/poc`) and audit.

* **Errors** are `application/problem+json` with a stable `code` (see `Problem`).
* **Identity** is pluggable. The MVP ships a header-based test provider that is **not for
  production**; every route except `/health` needs an identity and is authorised by the
  policy engine and scoped to the caller's tenant. Another tenant's resources are 404.
* **Idempotency**: mutating `POST` routes accept an `Idempotency-Key` header.
* **Long operations** (provision, reset, teardown, run start) answer `202` with a job to poll
  at `/api/v1/jobs/{id}`.
"""

_ROUTERS = (
    governance.router,
    catalog.router,
    definitions.router,
    topologies.router,
    reservations.router,
    ranges.router,
    testcases.router,
    runs.router,
    evidence.router,
    access.router,
    poc.router,
)


def create_app(
    settings: Settings | None = None,
    *,
    services: Services | None = None,
    identity_provider: IdentityProvider | None = None,
    clock: Clock | None = None,
    ids: IdFactory | None = None,
    **service_overrides: Any,
) -> FastAPI:
    """Build the application. ``services`` injects a prebuilt composition root (tests)."""
    settings = settings or Settings.from_env()
    if services is None:
        services = build_services(settings, clock=clock, ids=ids, **service_overrides)
    settings = services.settings
    if identity_provider is None:
        identity_provider = (
            TestHeaderIdentityProvider()
            if settings.identity == "test_headers"
            else DenyAllIdentityProvider()
        )
    if not identity_provider.production_ready:
        LOG.warning(
            "identity provider %r trusts request headers and is NOT for production",
            identity_provider.name,
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        services.close()

    app = FastAPI(
        title="Cyber Range Platform API",
        version="1.0.0",
        description=_DESCRIPTION,
        lifespan=lifespan,
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        responses={
            401: {"model": Problem, "description": "No valid identity."},
            403: {"model": Problem, "description": "The policy engine denied the action."},
            404: {"model": Problem, "description": "Not found (or another tenant's resource)."},
            409: {"model": Problem, "description": "Conflicts with the resource state."},
            422: {"model": Problem, "description": "Invalid request or document."},
        },
    )
    app.state.services = services
    app.state.identity_provider = identity_provider
    install_error_handlers(app)
    for router in _ROUTERS:
        app.include_router(router, prefix=API_PREFIX)
    # static designer bundle at /designer (GET only, outside the API schema and its auth)
    mount_designer(app)

    if not identity_provider.production_ready:

        @app.middleware("http")
        async def mark_non_production(request: Request, call_next: Any) -> Response:
            response: Response = await call_next(request)
            response.headers[NON_PRODUCTION_HEADER] = NON_PRODUCTION_MARKER
            return response

    security = identity_provider.openapi_security()
    original_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = original_openapi()
            if security:
                schema.setdefault("components", {})["securitySchemes"] = security
                schema["security"] = [{name: []} for name in security]
            # the health route needs no identity
            schema["paths"][f"{API_PREFIX}/health"]["get"]["security"] = []
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    assert PROBLEM_MEDIA_TYPE
    return app
