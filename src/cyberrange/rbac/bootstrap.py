"""Configured initial assignments, applied at start-up (task T48, decision D17).

Approver-grade built-in roles are never minted through the API, so an operator seeds the
first holders through configuration, at the trust level of ``bootstrap_admin``. Every entry
is applied through :meth:`RbacService.bootstrap_assign` (idempotent, audited with the system
actor). An unknown user, role or tenant raises, so a bad entry stops start-up rather than
being skipped (fail closed).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from cyberrange.domain import DomainValidationError
from cyberrange.identity import User, normalise_login
from cyberrange.rbac.service import RbacService


def apply_bootstrap_assignments(
    service: RbacService,
    entries: Iterable[tuple[str, str, str]],
    find_user: Callable[[str], User | None],
) -> int:
    """Apply ``(login, role, tenant)`` entries; returns how many were new."""
    created = 0
    for login, role, tenant in entries:
        normal = normalise_login(login)
        user = None if normal is None else find_user(normal)
        if user is None:
            raise DomainValidationError(
                "a bootstrap assignment names a user that does not exist",
                code="bootstrap_user_unknown",
                details={"user": login[:80]},
            )
        _, new = service.bootstrap_assign(user=user, role=role, tenant=tenant)
        created += int(new)
    return created
