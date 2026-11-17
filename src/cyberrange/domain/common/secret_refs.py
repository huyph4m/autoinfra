"""Secret references and the guard that keeps secret values out of models.

Models never hold secret *values* - only :class:`SecretRef` pointers resolved at the edge
by a secrets manager. :func:`find_forbidden_content` inspects free-form mappings
(configuration, variables, parameters, audit details) and reports keys that would carry a
credential or a provider command, and values that look like key material.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import StrictBool, StrictFloat, StrictInt, StrictStr, StringConstraints
from pydantic_core import PydanticCustomError

from cyberrange.domain.common.model import DomainModel

SECRET_REF_PATTERN = r"^secret://[a-z0-9][a-z0-9._/-]{0,254}$"
_SECRET_REF_RE = re.compile(SECRET_REF_PATTERN)


class SecretRef(DomainModel):
    """An opaque pointer to a secret, e.g. ``secret://tenant-a/vpn/wg-key``.

    The value behind it is never part of any model, log, YAML file or test.
    """

    ref: Annotated[str, StringConstraints(pattern=SECRET_REF_PATTERN)]

    def __str__(self) -> str:
        return self.ref


def is_secret_ref(value: object) -> bool:
    """True for a :class:`SecretRef` or a ``secret://`` reference string."""
    if isinstance(value, SecretRef):
        return True
    return isinstance(value, str) and bool(_SECRET_REF_RE.match(value))


ConfigScalar = StrictStr | StrictInt | StrictFloat | StrictBool | None
ConfigValue = ConfigScalar | SecretRef | tuple[ConfigScalar, ...]
"""Value allowed in configuration/variables/parameters: scalars, lists of scalars, refs."""

_SECRET_WORDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "token",
        "apikey",
        "credential",
        "credentials",
        "passphrase",
        "psk",
        "privkey",
        "privatekey",
        "secretkey",
        "accesskey",
        "authtoken",
        "bearer",
    }
)
_SECRET_PAIRS = frozenset(
    {("api", "key"), ("private", "key"), ("secret", "key"), ("access", "key"), ("auth", "token")}
)
_COMMAND_WORDS = frozenset(
    {"command", "commands", "cmd", "script", "scripts", "shell", "exec", "userdata", "cloudinit"}
)
_COMMAND_PAIRS = frozenset({("user", "data"), ("cloud", "init"), ("run", "cmd")})

_SECRET_VALUE_RES = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*(PRIVATE KEY|CERTIFICATE|OPENSSH)"),
    re.compile(r"PRIVATE KEY"),
    # WireGuard-style 32-byte base64 key.
    re.compile(r"^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw480]=$"),
)


def _key_words(key: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    return [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if w]


def _matches(words: list[str], singles: frozenset[str], pairs: frozenset[tuple[str, str]]) -> bool:
    if any(w in singles for w in words):
        return True
    if "".join(words) in singles:
        return True
    return any(pair in pairs for pair in itertools.pairwise(words))


def is_secret_key(key: str) -> bool:
    """True if a mapping key names a credential (``password``, ``apiKey``, ``wg_psk`` ...)."""
    return _matches(_key_words(key), _SECRET_WORDS, _SECRET_PAIRS)


def is_command_key(key: str) -> bool:
    """True if a mapping key would carry a provider command or script."""
    return _matches(_key_words(key), _COMMAND_WORDS, _COMMAND_PAIRS)


def looks_like_secret_value(value: object) -> bool:
    """Heuristic: PEM blocks, private keys, WireGuard-style keys."""
    return isinstance(value, str) and any(r.search(value) for r in _SECRET_VALUE_RES)


def find_forbidden_content(data: Any, path: str = "") -> list[tuple[str, str]]:
    """Return ``(code, path)`` for every forbidden key or value, in a stable order.

    Codes: ``secret_requires_ref`` (credential-named key whose value is not a secret
    reference or null), ``secret_value_forbidden`` (value that looks like key material),
    ``provider_command_forbidden`` (command/script-named key).
    """
    problems: list[tuple[str, str]] = []
    if isinstance(data, Mapping):
        for key in sorted(data, key=str):
            value = data[key]
            here = f"{path}.{key}" if path else str(key)
            if isinstance(key, str):
                if is_command_key(key):
                    problems.append(("provider_command_forbidden", here))
                    continue
                if is_secret_key(key) and not (value is None or is_secret_ref(value)):
                    problems.append(("secret_requires_ref", here))
                    continue
            problems.extend(find_forbidden_content(value, here))
    elif isinstance(data, list | tuple):
        for i, item in enumerate(data):
            problems.extend(find_forbidden_content(item, f"{path}[{i}]"))
    elif looks_like_secret_value(data):
        problems.append(("secret_value_forbidden", path))
    return problems


def check_no_secrets(data: Any) -> Any:
    """Pydantic after-validator: reject forbidden content, never echoing the value."""
    problems = find_forbidden_content(data)
    if problems:
        code = problems[0][0]
        raise PydanticCustomError(
            code,
            "forbidden content at {paths}: secrets must be SecretRef references and "
            "provider commands cannot be expressed",
            {"paths": ", ".join(p for _, p in problems)},
        )
    return data
