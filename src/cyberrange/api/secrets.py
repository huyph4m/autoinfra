"""Resolving a ``secret://`` reference from the operator's environment (task T45, D11).

The existing convention: ``secret://sites/lab/vcenter`` maps to
``CR_SECRET_SITES_LAB_VCENTER_PASSWORD`` (and ``…_USERNAME``), see
:func:`cyberrange.providers.esxi.credentials.env_var_names`. Only the platform administrator's
bootstrap password uses this resolver here. A missing or empty variable is a structured error
that names the *reference*, never a value.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

from cyberrange.domain import DomainValidationError, SecretRef
from cyberrange.providers.esxi.credentials import env_var_names


def env_secret_resolver(environ: Mapping[str, str] | None = None) -> Callable[[SecretRef], str]:
    """A resolver reading ``CR_SECRET_<REF>_PASSWORD`` from ``environ`` (default: the process
    environment, read at call time)."""

    def resolve(ref: SecretRef) -> str:
        env = os.environ if environ is None else environ
        _user, password_var = env_var_names(ref)
        value = env.get(password_var, "")
        if not value:
            raise DomainValidationError(
                f"secret reference {ref} could not be resolved: {password_var} is not set",
                code="secret_unresolved",
                details={"ref": str(ref), "variable": password_var},
            )
        return value

    return resolve
