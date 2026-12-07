"""The FastAPI application factory (tasks T16, T45; plan §3 portal/API).

``create_app(settings, ...)`` builds the services (the composition root in
:mod:`cyberrange.api.services`), installs the problem-response handlers and the transport
guards (request size limit, response headers) and mounts every discovered router under
``/api/v1`` (:func:`cyberrange.api.routers.discover_routers`; nothing is registered by hand).
Run it with ``uvicorn "cyberrange.api:create_app" --factory``.

Identity is sessions (:class:`~cyberrange.api.identity.SessionIdentityProvider`): a bearer
token for the CLI, an ``HttpOnly``/``Secure``/``SameSite`` cookie plus CSRF token for browsers.
``identity_provider`` is a **Python argument for the test suite** (the header-trusting
:class:`~cyberrange.api.testing.TestHeaderIdentityProvider`); no setting selects it.
Authorization is always the policy engine, tenant scoping is always applied (see
:mod:`cyberrange.api.context`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request, Response

from cyberrange.api.errors import PROBLEM_MEDIA_TYPE, install_error_handlers
from cyberrange.api.identity import IdentityProvider, SessionIdentityProvider
from cyberrange.api.middleware import RequestSizeLimit, ResponseHeaders
from cyberrange.api.routers import discover_routers
from cyberrange.api.schemas import Problem
from cyberrange.api.services import Services, build_services
from cyberrange.api.settings import Settings
from cyberrange.domain import Clock, IdFactory
from cyberrange.instances import SweeperThread
from cyberrange.integrations import HealthScheduler, SchedulerThread
from cyberrange.virtualization import CollectorThread
from cyberrange.web import mount_designer

LOG = logging.getLogger("cyberrange.api")
API_PREFIX = "/api/v1"

_DESCRIPTION = """\
REST API of the cyber range platform: sign-in and user administration (`/auth`, `/users`),
catalog and templates, topologies and revisions, reservations, ranges, test cases and
stimulus-plan resolution, runs, evidence, access grants, POC charters/sessions/bake-offs/closeout
(`/poc`) and audit.

* **Errors** are `application/problem+json` with a stable `code` (see `Problem`).
* **Identity** is a session: `POST /auth/sign-in` with `delivery=bearer` returns a token for
  `Authorization: Bearer`; the default sets an HttpOnly, Secure, SameSite=Strict cookie and
  returns a CSRF token that browser requests change state with in `X-CSRF-Token`. Every route
  but the public ones (health, sign-in, accept-invitation, complete-reset) needs a session and
  is authorised by the policy engine and scoped to the caller's tenant. Another tenant's
  resources are 404.
* **Lists** share one convention: `limit`, `offset`, `sort`, `q` and exact-match filters; the
  envelope is `items`, `count`, `total`, `limit`, `offset`, `next_offset`.
* **Idempotency**: mutating `POST` routes accept an `Idempotency-Key` header.
* **Size**: a request body over the configured limit is a 413 before it is parsed.
* **Long operations** (provision, reset, teardown, run start) answer `202` with a job to poll
  at `/api/v1/jobs/{id}`.
"""

PUBLIC_PATHS = frozenset(
    {
        f"{API_PREFIX}/health",
        f"{API_PREFIX}/auth/sign-in",
        f"{API_PREFIX}/auth/accept-invitation",
        f"{API_PREFIX}/auth/complete-reset",
    }
)
"""Routes that need no identity (documented as such in the OpenAPI document)."""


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
    services.platform_settings.log_startup_overrides_once(LOG)
    if identity_provider is None:
        identity_provider = SessionIdentityProvider(services.identity, services.role_source)
    if not identity_provider.production_ready:
        LOG.warning(
            "identity provider %r trusts request headers and is NOT for production",
            identity_provider.name,
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        live = services.platform_settings.live
        lifecycle_lock = threading.Lock()
        active = True
        runner: SchedulerThread | None = None
        sweeper: SweeperThread | None = None
        collector: CollectorThread | None = None

        def sync_health() -> None:
            nonlocal runner
            if not active:
                return
            if live.health_scheduler_enabled():
                if runner is None or not runner.alive:
                    runner = SchedulerThread(
                        HealthScheduler(services.integration_health),
                        period_seconds=live.health_period_seconds,
                    )
                    app.state.health_thread = runner
                    runner.start()
                else:
                    runner.wake()
            elif runner is not None:
                runner.stop()
                runner = None
                if hasattr(app.state, "health_thread"):
                    delattr(app.state, "health_thread")

        def sync_sweeper() -> None:
            nonlocal sweeper
            if not active:
                return
            if live.instance_sweeper_enabled():
                if sweeper is None or not sweeper.alive:
                    sweeper = SweeperThread(
                        services.instance_sweeper,
                        period_seconds=live.instance_sweeper_period_seconds,
                    )
                    app.state.instance_sweeper_thread = sweeper
                    sweeper.start()
                else:
                    sweeper.wake()
            elif sweeper is not None:
                sweeper.stop()
                sweeper = None
                if hasattr(app.state, "instance_sweeper_thread"):
                    delattr(app.state, "instance_sweeper_thread")

        def sync_collector() -> None:
            nonlocal collector
            if not active:
                return
            if live.virtualization_monitor_enabled():
                if collector is None or not collector.alive:
                    collector = CollectorThread(
                        services.virtualization_collector,
                        period_seconds=services.virtualization_collector.next_sleep_seconds,
                    )
                    app.state.virtualization_collector_thread = collector
                    collector.start()
                else:
                    collector.wake()
            elif collector is not None:
                collector.stop()
                collector = None
                if hasattr(app.state, "virtualization_collector_thread"):
                    delattr(app.state, "virtualization_collector_thread")

        def on_scheduler_setting_change(_event: Any) -> None:
            with lifecycle_lock:
                sync_health()
                sync_sweeper()
                sync_collector()

        with lifecycle_lock:
            sync_health()
            sync_sweeper()
            sync_collector()
        unsubscribe = live.subscribe(
            on_scheduler_setting_change,
            keys=(
                "health_scheduler",
                "health_period_seconds",
                "instance_sweeper",
                "instance_sweeper_period_seconds",
                "virtualization_monitor",
                "virtualization_poll_seconds",
                "virtualization_poll_timeout_seconds",
            ),
        )
        try:
            yield
        finally:
            unsubscribe()
            with lifecycle_lock:
                active = False
                if collector is not None:
                    collector.stop()
                    collector = None
                if sweeper is not None:
                    sweeper.stop()
                    sweeper = None
                if runner is not None:
                    runner.stop()
                    runner = None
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
            413: {"model": Problem, "description": "The request body is over the size limit."},
            422: {"model": Problem, "description": "Invalid request or document."},
        },
    )
    app.state.services = services
    app.state.identity_provider = identity_provider
    install_error_handlers(app)
    for router in discover_routers():
        app.include_router(router, prefix=API_PREFIX)
    # path prefix -> bytes. The package import route enforces the registry's exact archive limit
    # itself and answers 422 package_too_large, so the generic cap is only a coarse outer bound.
    app.state.body_limit_overrides = {f"{API_PREFIX}/definitions/import": 16 * 1024 * 1024}

    def body_limit(path: str) -> int:
        overrides: dict[str, int] = app.state.body_limit_overrides
        best = max((p for p in overrides if path.startswith(p)), key=len, default=None)
        return overrides[best] if best is not None else settings.max_request_bytes

    app.add_middleware(RequestSizeLimit, limit=body_limit)
    app.add_middleware(ResponseHeaders)
    # static designer bundle at /designer (GET only, outside the API schema and its auth)
    mount_designer(app)

    marker: tuple[str, str] | None = getattr(identity_provider, "response_marker", None)
    if not identity_provider.production_ready and marker is not None:

        @app.middleware("http")
        async def mark_non_production(request: Request, call_next: Any) -> Response:
            response: Response = await call_next(request)
            response.headers[marker[0]] = marker[1]
            return response

    security = identity_provider.openapi_security()
    original_openapi = app.openapi

    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            schema = original_openapi()
            if security:
                schema.setdefault("components", {})["securitySchemes"] = security
                schema["security"] = [{name: []} for name in security]
            # the public routes need no identity
            for path in PUBLIC_PATHS:
                for operation in schema["paths"][path].values():
                    operation["security"] = []
            app.openapi_schema = schema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]
    assert PROBLEM_MEDIA_TYPE
    return app
