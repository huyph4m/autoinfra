"""Request context shared by every route: identity, tenant scoping, authorization, idempotency.

The order a route follows is fixed, and it is what keeps the API from leaking existence:

1. **Authenticate** (``get_principal``) - no identity, 401.
2. **Look up tenant-scoped** (:meth:`Gate.visible`) - a resource of another tenant is a 404
   indistinguishable from one that does not exist (and the probe is audited).
3. **Authorize** (:meth:`Gate.require`) through the T03 policy engine - a refusal is audited
   and becomes a 403; the policy default is deny.
4. **Act** through the domain service, which audits its own state changes.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import Depends, Header, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from cyberrange.api.identity import SessionContext, session_context
from cyberrange.api.services import Services
from cyberrange.api.store import IdempotencyState
from cyberrange.domain import (
    AuditEvent,
    AuditOutcome,
    ConflictError,
    DomainValidationError,
    IdPrefix,
    NotFoundError,
    PocSessionRequiredError,
    Principal,
    canonical_hash,
    derive_key,
    is_entity_id,
)
from cyberrange.inventory import ReservationRecord
from cyberrange.policy import Action, PolicyDecision, ResourceContext, decision_audit_event

IDEMPOTENCY_HEADER = "Idempotency-Key"
_KEY_PATTERN_OK = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:/-")


def authorizes[F: Callable[..., Any]](dependency: F) -> F:
    """Mark a dependency as one that authenticates and/or authorises its route.

    ``tests/api/core/test_authorization_walk.py`` fails for any registered route whose
    dependency tree holds no marked dependency (and is not an explicitly allowed public
    route), so a new route cannot ship without going through one."""
    dependency.__cr_authorizes__ = True  # type: ignore[attr-defined]
    return dependency


def is_authorizing(dependency: Callable[..., Any]) -> bool:
    return getattr(dependency, "__cr_authorizes__", False) is True


def public() -> None:
    """Marks a route that deliberately needs no identity (listed in the walk test)."""


PublicDep = Annotated[None, Depends(public)]


def get_services(request: Request) -> Services:
    services = request.app.state.services
    assert isinstance(services, Services)
    return services


@authorizes
def get_principal(request: Request) -> Principal:
    """Authenticate through the configured provider (401 if it refuses)."""
    provider = request.app.state.identity_provider
    principal = provider.authenticate(request)
    request.state.principal = principal
    return principal


@authorizes
def get_session(request: Request) -> SessionContext:
    """The session of the request (bearer or cookie, CSRF-checked for browser changes). Only
    for self-service routes; everything else goes through :func:`get_principal`."""
    return session_context(request, get_services(request).identity)


SessionDep = Annotated[SessionContext, Depends(get_session)]
ServicesDep = Annotated[Services, Depends(get_services)]
PrincipalDep = Annotated[Principal, Depends(get_principal)]


def not_found(kind: str, resource_id: str) -> NotFoundError:
    """The one 404 for 'missing' and 'belongs to another tenant'."""
    return NotFoundError(f"{kind} not found", code=f"{kind}_not_found", details={})


def entity_id(kind: str, raw: str, prefix: IdPrefix) -> str:
    """A well-formed ID of ``prefix`` or the standard 404 (malformed IDs never reach stores)."""
    if not is_entity_id(raw, prefix.value):
        raise not_found(kind, raw)
    return raw


class Gate:
    """Tenant scoping and authorization for one request."""

    def __init__(self, services: Services, principal: Principal) -> None:
        self.s = services
        self.principal = principal

    def event(
        self,
        action: str,
        subject_type: str,
        subject_id: str,
        outcome: AuditOutcome,
        *,
        correlation_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.s.audit.emit(
            AuditEvent.new(
                clock=self.s.clock,
                ids=self.s.ids,
                actor=self.principal.id,
                action=action,
                subject_type=subject_type,
                subject_id=subject_id,
                tenant=self.principal.tenant,
                correlation_id=correlation_id or self.s.ids.new_id(IdPrefix.CORRELATION),
                outcome=outcome,
                details=details,
            )
        )

    def visible(self, tenant: str, kind: str, resource_id: str) -> None:
        """404 unless the resource belongs to the caller's tenant (cross-tenant is audited)."""
        if tenant != self.principal.tenant:
            self.event(
                "api.cross_tenant_access",
                kind,
                resource_id[:200],
                AuditOutcome.DENIED,
                details={"kind": kind},
            )
            raise not_found(kind, resource_id)

    def _context(
        self,
        resource_type: str,
        resource_id: str,
        reservation: ReservationRecord | None,
        project: str | None,
        site: str | None,
    ) -> ResourceContext:
        # The stored record carries the lifecycle state, so the policy sees it for every
        # route: a released, expired or revoked reservation is never active (fail closed).
        return ResourceContext(
            tenant=self.principal.tenant,
            resource_type=resource_type,
            resource_id=resource_id[:200],
            project=project,
            site=site,
            reservation=None if reservation is None else reservation.reservation,
            reservation_state=None if reservation is None else reservation.state.value,
        )

    def refuse_charter_bound(self, reservation_id: str) -> None:
        """409 ``poc_session_required`` for a reservation bound to a POC charter.

        The run controller and range lifecycle refuse such a reservation themselves; this
        fails the request up front, before any job is queued (task T29)."""
        if self.s.poc_guard.refuses(reservation_id):
            raise PocSessionRequiredError(
                "the reservation is bound to a POC charter: use the /poc routes",
                details={"reservation_id": reservation_id},
            )

    def decide(
        self,
        action: Action,
        *,
        resource_type: str,
        resource_id: str = "-",
        reservation: ReservationRecord | None = None,
        project: str | None = None,
        site: str | None = None,
    ) -> PolicyDecision:
        return self.s.policy.authorize(
            self.principal,
            action,
            self._context(resource_type, resource_id, reservation, project, site),
            at=self.s.clock.now(),
        )

    def allowed(self, action: Action, **kwargs: Any) -> bool:
        """Whether the policy allows ``action`` (no audit, no raise): for filtering lists."""
        return self.decide(action, **kwargs).allowed

    def require(
        self,
        action: Action,
        *,
        resource_type: str,
        resource_id: str = "-",
        reservation: ReservationRecord | None = None,
        project: str | None = None,
        site: str | None = None,
    ) -> PolicyDecision:
        """Authorize or raise ``PolicyDeniedError`` (403), auditing every refusal."""
        decision = self.decide(
            action,
            resource_type=resource_type,
            resource_id=resource_id,
            reservation=reservation,
            project=project,
            site=site,
        )
        if not decision.allowed:
            self.s.audit.emit(
                decision_audit_event(
                    decision,
                    clock=self.s.clock,
                    ids=self.s.ids,
                    actor=self.principal.id,
                    tenant=self.principal.tenant,
                    correlation_id=(
                        reservation.reservation.correlation_id
                        if reservation is not None
                        else self.s.ids.new_id(IdPrefix.CORRELATION)
                    ),
                    subject_type=resource_type,
                    subject_id=resource_id[:200],
                )
            )
        return decision.enforce()


@authorizes
def gate(services: ServicesDep, principal: PrincipalDep) -> Gate:
    return Gate(services, principal)


GateDep = Annotated[Gate, Depends(gate)]


def idempotency_key_header(
    key: Annotated[
        str | None,
        Header(
            alias=IDEMPOTENCY_HEADER,
            description=(
                "Optional. Repeating a mutating request with the same key (same caller, same "
                "route, same body) returns the original response and creates nothing new; "
                "the same key with a different body is a 409."
            ),
        ),
    ] = None,
) -> str | None:
    if key is None:
        return None
    if not (1 <= len(key) <= 200) or not key[0].isalnum() or set(key) - _KEY_PATTERN_OK:
        raise DomainValidationError(
            "Idempotency-Key must be 1-200 characters of letters, digits and _.:/-",
            code="invalid_idempotency_key",
        )
    return key


IdempotencyKeyDep = Annotated[str | None, Depends(idempotency_key_header)]


def domain_key(principal: Principal, scope: str, key: str | None) -> str | None:
    """The tenant-private key handed to a domain service (principal and route namespaced)."""
    return None if key is None else derive_key("api", principal.id, scope, key)


def run_idempotent(
    services: Services,
    principal: Principal,
    request: Request,
    key: str | None,
    payload: Any,
    status_code: int,
    work: Callable[[], BaseModel | dict[str, Any]],
    *,
    location: Callable[[dict[str, Any]], str | None] | None = None,
    redact: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> JSONResponse:
    """Run ``work`` once per ``Idempotency-Key`` and answer ``status_code`` with its body.

    ``redact`` maps the body to what is **stored and replayed** (the first response is
    unredacted): a one-time secret such as an invitation token must not sit in the record.

    Without a key it simply runs. With one, the first execution is recorded atomically:
    a repeat with the same body replays the stored response (``Idempotent-Replayed: true``),
    a different body is ``idempotency_conflict``, and a concurrent repeat of a request still
    running is ``idempotency_in_progress`` (both 409). A failed execution is not recorded, so
    the caller can retry.
    """

    def respond(body: dict[str, Any], replayed: bool) -> JSONResponse:
        headers: dict[str, str] = {}
        if location is not None and (where := location(body)) is not None:
            headers["Location"] = where
        if key is not None:
            headers["Idempotent-Replayed"] = "true" if replayed else "false"
        return JSONResponse(body, status_code=status_code, headers=headers)

    if key is None:
        return respond(_encode(work()), False)

    scope = f"{request.method} {request.url.path}"
    fingerprint = canonical_hash({"scope": scope, "payload": _encode(payload)})
    state, record = services.api_store.begin_idempotent(
        principal.tenant, principal.id, scope, key, fingerprint
    )
    if state is IdempotencyState.REPLAY:
        assert record is not None
        replay_status = record.status_code
        headers = {"Idempotent-Replayed": "true"}
        if location is not None and (where := location(record.body)) is not None:
            headers["Location"] = where
        return JSONResponse(record.body, status_code=replay_status, headers=headers)
    if state is IdempotencyState.CONFLICT:
        raise ConflictError(
            "the Idempotency-Key was already used for a different request",
            code="idempotency_conflict",
        )
    if state is IdempotencyState.IN_PROGRESS:
        raise ConflictError(
            "a request with this Idempotency-Key is still being processed",
            code="idempotency_in_progress",
        )
    try:
        body = _encode(work())
    except BaseException:
        services.api_store.abandon_idempotent(principal.tenant, principal.id, scope, key)
        raise
    services.api_store.complete_idempotent(
        principal.tenant,
        principal.id,
        scope,
        key,
        status_code,
        body if redact is None else redact(body),
    )
    return respond(body, False)


def _encode(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return jsonable_encoder(value)
