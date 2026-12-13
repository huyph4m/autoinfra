#!/usr/bin/env python3
"""Container entrypoint: validate the configuration, then serve (task T58, criterion 2).

``preflight`` checks everything that can be checked **without creating anything**, so a bad
or missing setting stops the container at once with one clear line and leaves no database,
directory or partial state behind. Only when it passes is the API started.

Exit codes: 0 never returned (the server replaces this process), 78 (EX_CONFIG) when the
configuration is invalid.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

from cyberrange.api.secrets import env_secret_resolver
from cyberrange.api.settings import Settings
from cyberrange.domain import CyberRangeError, SecretRef

EXIT_CONFIG = 78


class PreflightError(Exception):
    """The configuration cannot start the platform; ``str(exc)`` is the operator message."""


def _writable_dir(path: Path, label: str) -> None:
    probe = path
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir() or not os.access(probe, os.W_OK | os.X_OK):
        raise PreflightError(f"{label} {path} is not writable (mount a volume there)")


def preflight(environ: Mapping[str, str] | None = None) -> Settings:
    """Return the validated ``Settings`` or raise :class:`PreflightError`. Creates nothing."""
    env = os.environ if environ is None else environ
    try:
        settings = Settings.from_env(env)
    except CyberRangeError as exc:
        raise PreflightError(f"invalid configuration [{exc.code}]: {exc.message}") from None
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
        )
        raise PreflightError(f"invalid configuration: {problems}") from None
    if settings.storage != "sqlite" or settings.data_dir is None:
        raise PreflightError(
            "the container needs durable storage: set CYBERRANGE_STORAGE=sqlite and "
            "CYBERRANGE_DATA_DIR to a mounted volume"
        )
    _writable_dir(settings.data_dir, "CYBERRANGE_DATA_DIR")
    if settings.knowledge_dir is not None:
        _writable_dir(settings.knowledge_dir, "CYBERRANGE_KNOWLEDGE_DIR")
    if settings.inventory_file is not None and not settings.inventory_file.is_file():
        raise PreflightError(f"CYBERRANGE_INVENTORY_FILE {settings.inventory_file} is not a file")
    boot = settings.bootstrap_admin
    fresh = not (settings.data_dir / "users.db").exists()
    if boot is not None and fresh:
        try:
            env_secret_resolver(env)(SecretRef.parse({"ref": boot.password_ref}))
        except CyberRangeError as exc:
            raise PreflightError(f"bootstrap administrator: {exc.message}") from None
    if boot is None and fresh:
        raise PreflightError(
            "no platform administrator exists and none is configured: set "
            "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN, _TENANT and _PASSWORD_REF "
            "(and provide CR_SECRET_<REF>_PASSWORD)"
        )
    return settings


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        preflight()
    except PreflightError as exc:
        print(f"cyberrange: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    command = args or ["cyberrange", "serve", "--host", "0.0.0.0", "--port", "8000"]
    os.execvp(command[0], command)
    return 0  # pragma: no cover - exec replaces the process


if __name__ == "__main__":
    raise SystemExit(main())
