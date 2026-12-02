"""Pluggable identity for the API (task T16; plan §3, §11).

An :class:`IdentityProvider` turns a request into a :class:`~cyberrange.domain.Principal` or
raises :class:`~cyberrange.domain.UnauthenticatedError` (HTTP 401). Authorization is never
the provider's job: routes pass the principal to the policy engine.

* :class:`DenyAllIdentityProvider` - the default; nothing is authenticated.
* :class:`TestHeaderIdentityProvider` - **NON-PRODUCTION.** It believes whatever headers the
  caller sends (``X-Test-Principal``, ``X-Test-Tenant``, ``X-Test-Roles``,
  ``X-Test-Projects``), so anyone who can reach the port can be anyone. It exists so the API
  can be exercised without an identity system, and the app marks every response served with
  it. Production wiring injects an OIDC/SAML-backed provider through
  ``create_app(identity_provider=...)``.

Both fail closed: a missing header, an unknown role, a malformed name or an empty role list
is a 401 that never echoes the offending value.
"""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from fastapi import Request
from pydantic import ValidationError

from cyberrange.domain import Principal, PrincipalKind, Role, UnauthenticatedError

TEST_PRINCIPAL_HEADER = "X-Test-Principal"
TEST_TENANT_HEADER = "X-Test-Tenant"
TEST_ROLES_HEADER = "X-Test-Roles"
TEST_PROJECTS_HEADER = "X-Test-Projects"
NON_PRODUCTION_HEADER = "X-Cyberrange-Identity"
NON_PRODUCTION_MARKER = "test-headers; NON-PRODUCTION"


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


class DenyAllIdentityProvider:
    """Authenticates nobody (the fail-closed default)."""

    name = "none"
    production_ready = True

    def authenticate(self, request: Request) -> Principal:
        raise _unauthenticated()

    def openapi_security(self) -> dict[str, Any] | None:
        return None


class TestHeaderIdentityProvider:
    """NON-PRODUCTION identity from request headers. See the module docstring."""

    __test__ = False  # not a pytest class

    name = "test_headers"
    production_ready = False

    def authenticate(self, request: Request) -> Principal:
        headers = request.headers
        principal_id = headers.get(TEST_PRINCIPAL_HEADER)
        tenant = headers.get(TEST_TENANT_HEADER)
        roles_text = headers.get(TEST_ROLES_HEADER)
        if not principal_id or not tenant or not roles_text:
            raise _unauthenticated()
        try:
            roles = tuple(Role(r.strip()) for r in roles_text.split(",") if r.strip())
            projects = tuple(
                p.strip() for p in headers.get(TEST_PROJECTS_HEADER, "").split(",") if p.strip()
            )
            return Principal(
                id=principal_id,
                tenant=tenant,
                kind=PrincipalKind.USER,
                roles=roles,
                projects=projects,
            )
        except (ValueError, ValidationError):
            raise _unauthenticated() from None

    def openapi_security(self) -> dict[str, Any] | None:
        return {
            "TestHeaders": {
                "type": "apiKey",
                "in": "header",
                "name": TEST_PRINCIPAL_HEADER,
                "description": (
                    "NON-PRODUCTION test identity: also send X-Test-Tenant, X-Test-Roles "
                    "(comma separated) and optionally X-Test-Projects. These headers are "
                    "trusted as sent; never expose this provider outside a test network."
                ),
            }
        }
