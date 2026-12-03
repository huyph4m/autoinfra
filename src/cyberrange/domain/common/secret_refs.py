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

from pydantic import StrictBool, StrictStr, StringConstraints
from pydantic_core import PydanticCustomError

from cyberrange.domain.common.model import DomainModel, FloatOnly, SafeInt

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


ConfigScalar = StrictStr | SafeInt | FloatOnly | StrictBool | None
ConfigValue = ConfigScalar | SecretRef | tuple[ConfigScalar, ...]
"""Value allowed in configuration/variables/parameters: scalars, lists of scalars, refs."""

_SECRET_WORDS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "secret",
        "secrets",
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
        "connectionstring",
    }
)
_SECRET_TAIL_WORDS = frozenset({"pass", "pw", "community", "cookie", "dsn", "otp"})
"""Ambiguous credential words: a secret only as the last word or the whole key
(``admin_pass``, ``snmp_community``), not as a prefix (``pass_rate``, ``community_name``)."""

_SECRET_PAIRS = frozenset(
    {
        ("api", "key"),
        ("private", "key"),
        ("private", "keys"),
        ("secret", "key"),
        ("access", "key"),
        ("auth", "token"),
        ("connection", "string"),
        ("conn", "str"),
    }
)
_SECRET_EXACT_KEYS = frozenset({"enable"})
"""Whole keys that name a credential on their own (``enable`` = Cisco enable secret).
A bare ``key``/``keys`` is a generic identifier field and is not treated as a secret;
value-shape checks still catch real key material under it."""

_NON_SECRET_KEY_QUALIFIERS = frozenset(
    {
        "public",
        "idempotency",
        "sort",
        "partition",
        "primary",
        "foreign",
        "cache",
        "lookup",
        "dedup",
        "host",
    }
)
"""A key ending in ``key`` names a secret unless preceded by one of these words."""

_STRING_SAFE_TAILS = frozenset(
    {
        "policy",
        "name",
        "names",
        "mode",
        "type",
        "kind",
        "version",
        "index",
        "enabled",
        "format",
        "algorithm",
    }
)
"""A secret-named key ending in one of these describes the secret and may hold a string
(``password_policy: strong``, ``cookie_name: sid``)."""

_MEASURE_WORDS = frozenset(
    {
        "count",
        "counts",
        "total",
        "num",
        "number",
        "len",
        "length",
        "size",
        "ttl",
        "age",
        "seconds",
        "ms",
        "minutes",
        "hours",
        "days",
        "max",
        "min",
        "limit",
        "version",
        "generation",
        "index",
        "rate",
        "ratio",
        "percent",
        "pct",
        "threshold",
        "timeout",
        "interval",
        "bits",
        "bytes",
        "bucket",
        "port",
        "id",
    }
)
"""A secret-named key that also contains one of these words may hold a number
(``token_count: 3``, ``password_max_age_days: 90``)."""

_COMMAND_WORDS = frozenset(
    {
        "command",
        "commands",
        "cmd",
        "cmds",
        "cmdline",
        "script",
        "scripts",
        "userdata",
        "cloudinit",
        "entrypoint",
        "playbook",
        "playbooks",
        "runcmd",
        "postinstall",
        "preinstall",
        "guestops",
        "invoke",
    }
)
_COMMAND_TAIL_WORDS = frozenset({"exec", "shell", "bash", "zsh", "sh", "powershell", "pwsh"})
"""Command words that carry a command only as the last word or the whole key
(``startup_shell``, ``exec``), not as a prefix (``exec_mode``, ``bash_version``)."""

_COMMAND_PAIRS = frozenset(
    {
        ("user", "data"),
        ("cloud", "init"),
        ("run", "cmd"),
        ("post", "install"),
        ("pre", "install"),
        ("guest", "ops"),
        ("startup", "script"),
        ("cmd", "line"),
        ("command", "line"),
    }
)
_COMMAND_EXACT_KEYS = frozenset({"run", "do", "steps", "hook", "hooks"})
"""Whole keys that would carry commands; as words inside other keys they are harmless
(``run_id``, ``steps_total``)."""

_SECRET_VALUE_RES = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*(PRIVATE KEY|CERTIFICATE|OPENSSH)"),
    re.compile(r"PRIVATE KEY"),
    # WireGuard-style 32-byte base64 key.
    re.compile(r"^[A-Za-z0-9+/]{42}[AEIMQUYcgkosw480]=$"),
    # URL with userinfo carrying a password: scheme://user:password@host
    # (any userinfo before the first / ? # that contains a colon; covers SSO users with @).
    re.compile(r"://[^/\s?#]*:[^/\s?#]*@"),
    # scheme-less SSO login: administrator@vsphere.local:password@vcenter
    re.compile(r"(?<![\w/])[\w.+-]+@[\w-]+(?:\.[\w-]+)*:[^\s/@:]+@[\w-]+"),
    # key=value credential assignments (connection strings, env files, query strings).
    re.compile(
        r"(?i)(?:^|[\s;&?,\"'{(])(?:password|passwd|pwd|pass|secret|token|api[_-]?key|"
        r"access[_-]?key|client[_-]?secret|private[_-]?key)\s*[=:]\s*[^\s;&,\"'})]"
    ),
    # Network-device credential lines (Cisco/Juniper style).
    re.compile(
        r"(?im)^\s*(?:enable\s+(?:secret|password)|username\s+\S+\s+(?:secret|password)"
        r"|snmp-server\s+community)\s+\S"
    ),
    # Well-known token formats.
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\."),  # JWT
)


def _key_words(key: str) -> list[str]:
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)
    spaced = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", spaced)
    return [w for w in re.split(r"[^a-z0-9]+", spaced.lower()) if w]


def _matches(words: list[str], singles: frozenset[str], pairs: frozenset[tuple[str, str]]) -> bool:
    if any(w in singles for w in words):
        return True
    if "".join(words) in singles:
        return True
    return any(pair in pairs for pair in itertools.pairwise(words))


def is_secret_key(key: str) -> bool:
    """True if a mapping key names a credential (``password``, ``ssh_key``, ``wg_psk`` ...)."""
    words = _key_words(key)
    if not words:
        return False
    if "".join(words) in _SECRET_EXACT_KEYS or words[-1] in _SECRET_TAIL_WORDS:
        return True
    if _matches(words, _SECRET_WORDS, _SECRET_PAIRS):
        return True
    if (
        len(words) > 1
        and words[-1] in {"key", "keys"}
        and words[-2] not in _NON_SECRET_KEY_QUALIFIERS
    ):
        return True
    return words[-1] == "private"


def is_command_key(key: str) -> bool:
    """True if a mapping key would carry a provider command or script."""
    words = _key_words(key)
    if not words:
        return False
    if "".join(words) in _COMMAND_EXACT_KEYS or words[-1] in _COMMAND_TAIL_WORDS:
        return True
    return _matches(words, _COMMAND_WORDS, _COMMAND_PAIRS)


def looks_like_secret_value(value: object) -> bool:
    """Heuristic: PEM blocks, private keys, WireGuard-style keys, URL userinfo passwords,
    ``password=`` assignments, device credential lines and well-known token formats."""
    if not isinstance(value, str) or _SECRET_REF_RE.match(value):
        return False
    return any(r.search(value) for r in _SECRET_VALUE_RES)


def _harmless_under_secret_key(key: str, value: object) -> bool:
    """Values that cannot carry a secret: absent, references, flags, counts/measures, and
    strings under keys that describe the secret (``password_policy``)."""
    if value is None or isinstance(value, bool) or is_secret_ref(value):
        return True
    if isinstance(value, Mapping) and set(value) == {"ref"} and is_secret_ref(value["ref"]):
        return True  # a SecretRef dumped to plain data
    words = _key_words(key)
    if isinstance(value, int | float):
        return any(w in _MEASURE_WORDS for w in words)
    if isinstance(value, str):
        return bool(words) and words[-1] in _STRING_SAFE_TAILS
    return False


def _harmless_under_command_key(value: object) -> bool:
    """A flag, a number or an empty collection cannot carry a script."""
    if value is None or isinstance(value, bool | int | float):
        return True
    return isinstance(value, Mapping | list | tuple) and len(value) == 0


def find_forbidden_content(data: Any, path: str = "") -> list[tuple[str, str]]:
    """Return ``(code, path)`` for every forbidden key or value, in a stable order.

    Codes: ``secret_requires_ref`` (credential-named key whose value is not a secret
    reference - string or ``{"ref": ...}`` mapping - null, a boolean, a number for
    count/measure keys like ``token_count``, or a string for descriptive keys like
    ``password_policy``), ``secret_value_forbidden`` (value that looks like key material
    or an embedded credential), ``provider_command_forbidden`` (command/script-named key
    whose value is not null, a boolean, a number or an empty collection).
    """
    problems: list[tuple[str, str]] = []
    if isinstance(data, Mapping):
        for key in sorted(data, key=str):
            value = data[key]
            here = f"{path}.{key}" if path else str(key)
            if isinstance(key, str):
                if is_command_key(key) and not _harmless_under_command_key(value):
                    problems.append(("provider_command_forbidden", here))
                    continue
                if is_secret_key(key) and not _harmless_under_secret_key(key, value):
                    problems.append(("secret_requires_ref", here))
                    continue
            problems.extend(find_forbidden_content(value, here))
    elif isinstance(data, list | tuple):
        for i, item in enumerate(data):
            problems.extend(find_forbidden_content(item, f"{path}[{i}]"))
    elif looks_like_secret_value(data):
        problems.append(("secret_value_forbidden", path))
    return problems


MAX_FREEFORM_STRING_LENGTH = 4096
"""Maximum characters in any free-form string value (config, variables, parameters,
audit details, hints)."""


def find_oversized_values(data: Any, path: str = "") -> list[str]:
    """Paths of string values longer than ``MAX_FREEFORM_STRING_LENGTH`` (values not echoed)."""
    found: list[str] = []
    if isinstance(data, Mapping):
        for key in sorted(data, key=str):
            here = f"{path}.{key}" if path else str(key)
            found.extend(find_oversized_values(data[key], here))
    elif isinstance(data, list | tuple):
        for i, item in enumerate(data):
            found.extend(find_oversized_values(item, f"{path}[{i}]"))
    elif isinstance(data, str) and len(data) > MAX_FREEFORM_STRING_LENGTH:
        found.append(path or "<root>")
    return found


def check_no_secrets(data: Any) -> Any:
    """Pydantic after-validator: reject oversized strings and forbidden content, never
    echoing the value."""
    oversized = find_oversized_values(data)
    if oversized:
        raise PydanticCustomError(
            "value_too_long",
            "string value longer than {limit} characters at {paths}",
            {"limit": MAX_FREEFORM_STRING_LENGTH, "paths": ", ".join(oversized)},
        )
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
