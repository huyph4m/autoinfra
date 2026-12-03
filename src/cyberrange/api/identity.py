"""Identity of API callers: sessions (tasks T16, T45; plan §3, §11).

An :class:`IdentityProvider` turns a request into a :class:`~cyberrange.domain.Principal` or
raises :class:`~cyberrange.domain.UnauthenticatedError` (HTTP 401). Authorization is never
the provider's job: routes pass the principal to the policy engine.

* :class:`SessionIdentityProvider` - **the production provider.** A request carries a T40
  session token, either as ``Authorization: Bearer <token>`` (CLI and scripts) or in the
  ``cr_session`` cookie (browsers: ``HttpOnly``, ``Secure``, ``SameSite=Strict``). A browser
  session that changes state must also present the ``X-CSRF-Token`` for that session
  (:func:`csrf_token_for`), and a cross-origin ``Origin`` is refused. A bearer token is not an
  ambient credential, so it needs no CSRF token; when an ``Authorization`` header is present
  it is the only credential considered (no fallback to the cookie).
* :class:`DenyAllIdentityProvider` - authenticates nobody.

The roles of the signed-in user come from a :class:`~cyberrange.api.roles.RoleSource`; the
tenant a request acts in is the user's only tenant, or the one named in ``X-Cyberrange-Tenant``
when the user belongs to several (never one they do not belong to). The header-based test
identity lives in :mod:`cyberrange.api.testing` and is not selectable by configuration.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit

from fastapi import Request
from pydantic import ValidationError

from cyberrange.api.roles import RoleSource
from cyberrange.domain import (
    DomainValidationError,
    PolicyDeniedError,
    Principal,
    PrincipalKind,
    UnauthenticatedError,
)
from cyberrange.identity import IdentityService, Session, User

SESSION_COOKIE = "cr_session"
CSRF_HEADER = "X-CSRF-Token"
TENANT_HEADER = "X-Cyberrange-Tenant"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@runtime_checkable
class IdentityProvider(Protocol):
    """Authenticates one request."""

    name: str
    production_ready: bool

    def authenticate(self, request: Request) -> Principal:
        """The authenticated principal, or raise ``UnauthenticatedError``."""
        ...

    def openapi_security(self) -> dict[str, Any] | None:
        """An OpenAPI security scheme (``{name: scheme}``) describing the credentials."""
        ...


def _unauthenticated() -> UnauthenticatedError:
    return UnauthenticatedError("authentication is required", code="unauthenticated")


def csrf_token_for(session_token: str) -> str:
    """The CSRF token of a browser session: a one-way digest of its secret token.

    Only the server (and a holder of the session token) can derive it; script on another
    origin cannot, and the ``HttpOnly`` cookie keeps the session token itself out of script.
    """
    digest = hashlib.sha256(b"cyberrange-csrf-v1:" + session_token.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@dataclass(frozen=True)
class SessionContext:
    """A validated session of one request."""

    user: User
    session: Session
    token: str
    via: Literal["bearer", "cookie"]

    @property
    def csrf_token(self) -> str:
        return csrf_token_for(self.token)


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if header is None:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise _unauthenticated()  # a credential was offered but is not one we accept
    return value.strip()


def _check_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        return
    host = request.headers.get("host", "")
    if origin == "null" or urlsplit(origin).netloc != host:
        raise PolicyDeniedError("cross-origin request refused", code="csrf_origin")


def _check_csrf(request: Request, token: str) -> None:
    _check_origin(request)
    presented = request.headers.get(CSRF_HEADER, "")
    if not presented or not hmac.compare_digest(
        presented.encode("utf-8"), csrf_token_for(token).encode("utf-8")
    ):
        raise PolicyDeniedError("missing or invalid CSRF token", code="csrf_invalid")


def session_context(request: Request, identity: IdentityService) -> SessionContext:
    """Authenticate ``request`` by session (cached per request). 401 if no valid session; 403
    ``csrf_invalid`` / ``csrf_origin`` for a browser session changing state without proof."""
    cached = getattr(request.state, "session_context", None)
    if isinstance(cached, SessionContext):
        return cached
    token = _bearer(request)
    via: Literal["bearer", "cookie"] = "bearer"
    if token is None:
        token = request.cookies.get(SESSION_COOKIE)
        via = "cookie"
    if not token:
        raise _unauthenticated()
    authenticated = identity.validate_session(token)  # raises UnauthenticatedError
    if via == "cookie" and request.method not in SAFE_METHODS:
        _check_csrf(request, token)
    found = SessionContext(authenticated.user, authenticated.session, token, via)
    request.state.session_context = found
    return found


def principal_for(user: User, request: Request, roles: RoleSource) -> Principal:
    """The principal ``user`` acts as in this request (tenant selection, roles, projects)."""
    wanted = request.headers.get(TENANT_HEADER)
    if wanted is None:
        if len(user.tenants) != 1:
            raise DomainValidationError(
                f"the user belongs to several tenants: name one in {TENANT_HEADER}",
                code="tenant_required",
            )
        tenant = user.tenants[0]
    elif user.in_tenant(wanted):
        tenant = wanted
    else:
        raise PolicyDeniedError("not a member of that tenant", code="tenant_not_permitted")
    held = roles.roles_for(user, tenant)
    if not held:
        raise PolicyDeniedError("no role is assigned to this user", code="no_role_assigned")
    try:
        return Principal(
            id=user.id,
            tenant=tenant,
            kind=PrincipalKind.USER,
            roles=held,
            projects=roles.projects_for(user, tenant),
            display_name=user.display_name,
        )
    except (ValidationError, ValueError):
        raise PolicyDeniedError("the user's roles are not valid", code="no_role_assigned") from None


class DenyAllIdentityProvider:
    """Authenticates nobody."""

    name = "none"
    production_ready = True

    def authenticate(self, request: Request) -> Principal:
        raise _unauthenticated()

    def openapi_security(self) -> dict[str, Any] | None:
        return None


class SessionIdentityProvider:
    """Sessions from the T40 identity service (see the module docstring)."""

    name = "session"
    production_ready = True

    def __init__(self, identity: IdentityService, roles: RoleSource) -> None:
        self._identity = identity
        self._roles = roles

    def authenticate(self, request: Request) -> Principal:
        context = session_context(request, self._identity)
        principal = principal_for(context.user, request, self._roles)
        return principal

    def openapi_security(self) -> dict[str, Any] | None:
        return {
            "BearerToken": {
                "type": "http",
                "scheme": "bearer",
                "description": (
                    "A session token from POST /auth/sign-in with delivery=bearer "
                    "(command line and scripts)."
                ),
            },
            "SessionCookie": {
                "type": "apiKey",
                "in": "cookie",
                "name": SESSION_COOKIE,
                "description": (
                    "Browser session: HttpOnly, Secure, SameSite=Strict cookie set by "
                    "POST /auth/sign-in. Requests that change state must also send the "
                    f"{CSRF_HEADER} header (from sign-in or GET /auth/me) and, if the "
                    "browser sends one, a same-origin Origin."
                ),
            },
        }
