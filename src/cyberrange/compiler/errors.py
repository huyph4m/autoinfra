"""Errors raised by the topology compiler (plan §3 "reject invalid plans before side
effects; preserve diagnostics and source revision").

Every failure is a :class:`CompilationError` carrying a stable ``code`` and, where it
helps a human or the API, the source revision ID and the diagnostics or per-site reasons
that explain the rejection. The compiler never returns ``None`` to signal failure and
never leaves half-made allocations behind (see :mod:`cyberrange.compiler.compiler`).
"""

from __future__ import annotations

from typing import Any

from cyberrange.domain import CyberRangeError


class CompilationError(CyberRangeError):
    """A topology revision could not be compiled into an execution plan.

    ``code`` is one of (non-exhaustive): ``revision_not_approved``, ``revision_invalid``,
    ``no_suitable_site``, ``unsupported_element``, ``adapter_not_registered``,
    ``allocation_failed``, ``uncovered_element``.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "compilation_failed",
        source_revision_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        merged: dict[str, Any] = dict(details or {})
        if source_revision_id is not None:
            merged.setdefault("source_revision_id", source_revision_id)
        super().__init__(message, code=code, details=merged)
        self.source_revision_id = source_revision_id
