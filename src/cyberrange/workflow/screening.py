"""Screen caller-supplied strings before any committed state change (task T13).

T05 builds its audit events *after* it commits, so a secret- or command-shaped ``reason``
or a malformed ``actor`` passed straight through would commit a reservation change and then
fail when the event is built - leaving an unaudited change and, for a reason, a secret in
storage (T05 review nits 3/5/R2, safety invariant 8). The workflow and lifecycle services
therefore screen every caller string here, at their own boundary, before they call T05 or
change any state. The offending value is never echoed into the error (it cannot leak).
"""

from __future__ import annotations

from pydantic import TypeAdapter, ValidationError

from cyberrange.domain import DomainValidationError, Name, find_forbidden_content

_NAME = TypeAdapter(Name)


def screen_actor(actor: str) -> str:
    """Return ``actor`` if it is a well-formed principal name, else fail closed."""
    try:
        return _NAME.validate_python(actor, strict=True)
    except ValidationError:
        raise DomainValidationError(
            "actor is not a well-formed principal name", code="invalid_actor"
        ) from None


def screen_reason(reason: str, *, field: str = "reason") -> str:
    """Return ``reason`` if it carries no secret- or command-shaped content, else fail
    closed without echoing the value."""
    findings = find_forbidden_content({field: reason})
    if findings:
        raise DomainValidationError(
            f"{field} contains secret-like or command-like content",
            code=findings[0][0],
        )
    return reason
