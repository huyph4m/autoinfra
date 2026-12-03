"""Roles as data (decision D10): ``RoleRef`` and ``Permission`` identifier types.

A role is referenced by an identifier, not by a closed enum, so deployments can define
custom roles (composed of catalog permissions, see ``cyberrange.policy``) without a code
change. The built-in identifiers remain available: every :class:`~cyberrange.domain.enums.Role`
value (plan §8.1 and the §11 approver roles) and the platform roles of
:class:`PlatformRole`. A reference to a built-in role is normalised to the enum member
(a ``str`` subclass), so existing comparisons with ``Role.X`` keep working; any other valid
identifier stays a plain ``str``.

This module only defines the *shape*. Whether a role exists, and what it may do, is decided
by ``cyberrange.policy``; an unknown but well-formed identifier is never granted anything
by the domain.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, StringConstraints

from cyberrange.domain.audit import ACTION_PATTERN
from cyberrange.domain.enums import Role

ROLE_REF_PATTERN = r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*$"
ROLE_REF_MAX_LENGTH = 64
PERMISSION_PATTERN = ACTION_PATTERN
PERMISSION_MAX_LENGTH = 120


class PlatformRole(StrEnum):
    """Built-in platform-level roles added by revision 2 (decision D10)."""

    PLATFORM_ADMIN = "platform_admin"
    SCENARIO_AUTHOR = "scenario_author"
    KNOWLEDGE_CURATOR = "knowledge_curator"
    VIEWER = "viewer"


BUILTIN_ROLES: frozenset[str] = frozenset({str(r) for r in Role} | {str(r) for r in PlatformRole})
"""Every built-in role identifier (range roles, §11 approvers, platform roles)."""

_BUILTIN_BY_VALUE: dict[str, StrEnum] = {
    **{r.value: r for r in Role},
    **{r.value: r for r in PlatformRole},
}


def _normalise_role(value: str) -> str:
    return _BUILTIN_BY_VALUE.get(value, value)


RoleRef = Annotated[
    str,
    StringConstraints(pattern=ROLE_REF_PATTERN, max_length=ROLE_REF_MAX_LENGTH),
    AfterValidator(_normalise_role),
]
"""A role identifier: lowercase, starting with a letter, ``[a-z0-9_]`` words optionally
joined by dots (``trainee``, ``platform_admin``, ``acme.soc_lead``), at most 64 characters."""

Permission = Annotated[
    str, StringConstraints(pattern=PERMISSION_PATTERN, max_length=PERMISSION_MAX_LENGTH)
]
"""A permission identifier with the dotted shape of audit action names
(``<area>.<verb>``, e.g. ``definition.approve``). The catalog lives in ``cyberrange.policy``."""


def is_builtin_role(role: str) -> bool:
    """True if ``role`` is one of the built-in role identifiers."""
    return role in BUILTIN_ROLES
