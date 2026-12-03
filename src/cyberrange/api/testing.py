"""NON-PRODUCTION test identity (task T16; moved here by task T45).

:class:`TestHeaderIdentityProvider` believes whatever headers the caller sends
(``X-Test-Principal``, ``X-Test-Tenant``, ``X-Test-Roles``, ``X-Test-Projects``), so anyone who
can reach the port can be anyone. It exists so the route suites can exercise authorisation for
many roles without a user store, and the app marks every response served with it.

It can **only** be handed to ``create_app(identity_provider=...)`` as a Python argument: no
setting, environment variable or configuration file selects it (``Settings`` has no such
field, and the retired ``CYBERRANGE_IDENTITY`` variable is refused). Production wiring never
imports this module.

It fails closed: a missing header, an unknown role, a malformed name or an empty role list is
a 401 that never echoes the offending value.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from pydantic import ValidationError

from cyberrange.domain import Principal, PrincipalKind, Role, UnauthenticatedError

TEST_PRINCIPAL_HEADER = "X-Test-Principal"
TEST_TENANT_HEADER = "X-Test-Tenant"
TEST_ROLES_HEADER = "X-Test-Roles"
TEST_PROJECTS_HEADER = "X-Test-Projects"
NON_PRODUCTION_HEADER = "X-Cyberrange-Identity"
NON_PRODUCTION_MARKER = "test-headers; NON-PRODUCTION"


class TestHeaderIdentityProvider:
    """NON-PRODUCTION identity from request headers. See the module docstring."""

    __test__ = False  # not a pytest class

    name = "test_headers"
    production_ready = False
    response_marker = (NON_PRODUCTION_HEADER, NON_PRODUCTION_MARKER)

    def authenticate(self, request: Request) -> Principal:
        headers = request.headers
        principal_id = headers.get(TEST_PRINCIPAL_HEADER)
        tenant = headers.get(TEST_TENANT_HEADER)
        roles_text = headers.get(TEST_ROLES_HEADER)
        if not principal_id or not tenant or not roles_text:
            raise UnauthenticatedError("authentication is required", code="unauthenticated")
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
            raise UnauthenticatedError(
                "authentication is required", code="unauthenticated"
            ) from None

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
