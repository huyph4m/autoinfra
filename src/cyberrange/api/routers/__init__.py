"""Router discovery (task T45): a route module is served by existing, never registered.

Every module in this package (and in the legacy ``cyberrange.api.routes`` package, whose
modules T16-T36 wrote) that defines a module-level ``router`` (a FastAPI ``APIRouter``) is
mounted under ``/api/v1`` by :func:`discover_routers`; nothing else needs editing to add a
feature's routes. Modules whose name starts with ``_`` are helpers and are skipped.

Fail closed: a non-helper module with no ``router`` is an error at start-up, so a typo cannot
silently leave a feature unserved. A feature task owns ``routers/<package>.py`` and
``tests/api/<package>/``. Each route must also depend on an authorising dependency
(:func:`cyberrange.api.context.authorizes`) or be an explicitly public one; a test walks every
registered route and fails for any that does neither.
"""

from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType

from fastapi import APIRouter

from cyberrange.domain import InvariantViolationError


class RouterDiscoveryError(InvariantViolationError):
    """A module in a router package does not expose a ``router``."""

    default_code = "router_discovery"


def _packages() -> tuple[ModuleType, ...]:
    from cyberrange.api import routes  # legacy package, discovered like this one

    return (routes, importlib.import_module(__name__))


def discover_routers() -> tuple[APIRouter, ...]:
    """Every router, in a deterministic order (legacy package first, then by module name)."""
    found: list[APIRouter] = []
    for package in _packages():
        for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda i: i.name):
            if info.name.startswith("_"):
                continue
            module = importlib.import_module(f"{package.__name__}.{info.name}")
            router = getattr(module, "router", None)
            if not isinstance(router, APIRouter):
                raise RouterDiscoveryError(
                    f"{module.__name__} has no module-level `router` (name helpers with a "
                    "leading underscore)"
                )
            found.append(router)
    return tuple(found)
