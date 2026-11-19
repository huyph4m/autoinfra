"""Resolving vCenter credentials from a :class:`SecretRef` at connect time.

Credentials never live in a model, a receipt, a log line or a test. The site inventory
carries only a ``secret://`` reference (``VCenterEndpoint.credentials``); the site agent
resolves it to a username and password from its environment at the moment it connects,
and nothing keeps them afterwards. This module is the only place that reads the
environment for a credential, and :class:`VSphereCredentials` redacts its password in
every ``repr``/``str`` so it cannot leak through an exception or a debug print.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from cyberrange.domain import CyberRangeError, SecretRef

_ENV_PREFIX = "CR_SECRET"
_NON_ALNUM = re.compile(r"[^A-Z0-9]+")


class CredentialResolutionError(CyberRangeError):
    """A credential reference could not be resolved from the environment (fail closed)."""


@dataclass(frozen=True)
class VSphereCredentials:
    """A resolved username/password pair. The password is never shown.

    Instances are short-lived: the client uses them to connect and drops them. ``repr``
    and ``str`` redact the password so it cannot escape through a log line, an exception
    message or a test assertion.
    """

    username: str
    password: str

    def __repr__(self) -> str:
        return f"VSphereCredentials(username={self.username!r}, password='***')"

    __str__ = __repr__


def env_var_names(ref: SecretRef) -> tuple[str, str]:
    """The ``(username, password)`` environment-variable names a reference maps to.

    ``secret://sites/lab-east/vcenter-service-account`` maps to
    ``CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_USERNAME`` and ``…_PASSWORD``. The
    transform is deterministic and loses no distinctions that matter: the path is
    upper-cased and every run of non-alphanumeric characters becomes a single ``_``.
    """
    body = str(ref).removeprefix("secret://")
    slug = _NON_ALNUM.sub("_", body.upper()).strip("_")
    base = f"{_ENV_PREFIX}_{slug}" if slug else _ENV_PREFIX
    return f"{base}_USERNAME", f"{base}_PASSWORD"


def resolve_vcenter_credentials(ref: SecretRef, env: Mapping[str, str]) -> VSphereCredentials:
    """Resolve ``ref`` to credentials from ``env`` (normally ``os.environ``).

    A missing or empty variable is a fail-closed error that names the *variable*, never a
    value: the reference and the expected variable names are safe to surface; the secret
    is not.
    """
    user_var, pass_var = env_var_names(ref)
    missing = [name for name in (user_var, pass_var) if not env.get(name)]
    if missing:
        raise CredentialResolutionError(
            "vCenter credentials are not available in the environment",
            code="credential_unresolved",
            details={"reference": str(ref), "expected_env": sorted(missing)},
        )
    return VSphereCredentials(username=env[user_var], password=env[pass_var])
