"""Structured validation diagnostics (plan §4.1, §10.1 step 2).

A :class:`Diagnostic` names a stable machine-readable ``code``, a severity, the nodes,
links, ports and flow it concerns, and a human message. A :class:`ValidationReport` holds
*every* diagnostic for a topology in a stable sorted order, so the same topology always
produces the same report.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import StringConstraints, field_validator

from cyberrange.domain import ContentHash, DomainModel, Name, Text


class Severity(StrEnum):
    """How serious a diagnostic is. Only ``error`` blocks approval."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        return _SEVERITY_ORDER.index(self)


_SEVERITY_ORDER = [Severity.ERROR, Severity.WARNING, Severity.INFO]

DiagnosticCode = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$", max_length=80)]
PortRef = Annotated[str, StringConstraints(min_length=3, max_length=130)]
"""A ``node:port`` reference."""


class Diagnostic(DomainModel):
    """One validation finding."""

    code: DiagnosticCode
    severity: Severity
    message: Text
    nodes: tuple[Name, ...] = ()
    links: tuple[Name, ...] = ()
    ports: tuple[PortRef, ...] = ()
    flow: Name | None = None
    field: Annotated[str, StringConstraints(max_length=200)] | None = None
    """Path of the node field the finding applies to (``config.hostname``, ``definition``),
    so the designer can mark it in the node details panel (T44)."""

    def sort_key(
        self,
    ) -> tuple[int, str, tuple[str, ...], tuple[str, ...], tuple[str, ...], str, str, str]:
        return (
            self.severity.rank,
            self.code,
            self.nodes,
            self.links,
            self.ports,
            self.flow or "",
            self.field or "",
            self.message,
        )

    def render(self) -> str:
        """One line of text: ``error[code] message (nodes: a, b; links: l1)``."""
        refs = []
        if self.flow:
            refs.append(f"flow: {self.flow}")
        if self.nodes:
            refs.append("nodes: " + ", ".join(self.nodes))
        if self.links:
            refs.append("links: " + ", ".join(self.links))
        if self.ports:
            refs.append("ports: " + ", ".join(self.ports))
        if self.field:
            refs.append(f"field: {self.field}")
        suffix = f" ({'; '.join(refs)})" if refs else ""
        return f"{self.severity.value}[{self.code}] {self.message}{suffix}"


def sort_diagnostics(diagnostics: object) -> tuple[Diagnostic, ...]:
    """Deduplicate and order diagnostics: errors first, then by code and references."""
    unique = set(diagnostics)  # type: ignore[call-overload]
    return tuple(sorted(unique, key=Diagnostic.sort_key))


class ValidationReport(DomainModel):
    """Every diagnostic found for one topology, in a stable order."""

    topology_hash: ContentHash | None = None
    """Content hash of the validated topology; ``None`` if it could not even be parsed."""
    diagnostics: tuple[Diagnostic, ...] = ()

    @field_validator("diagnostics")
    @classmethod
    def _ordered(cls, diagnostics: tuple[Diagnostic, ...]) -> tuple[Diagnostic, ...]:
        return sort_diagnostics(diagnostics)

    @property
    def errors(self) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity is Severity.ERROR)

    @property
    def warnings(self) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.severity is Severity.WARNING)

    @property
    def has_errors(self) -> bool:
        return bool(self.errors)

    @property
    def ok(self) -> bool:
        """True when nothing blocks approval (warnings are allowed)."""
        return not self.has_errors

    @property
    def codes(self) -> tuple[str, ...]:
        """Distinct diagnostic codes, sorted."""
        return tuple(sorted({d.code for d in self.diagnostics}))

    def with_code(self, code: str) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if d.code == code)

    def for_node(self, node_id: str) -> tuple[Diagnostic, ...]:
        prefix = f"{node_id}:"
        return tuple(
            d
            for d in self.diagnostics
            if node_id in d.nodes or any(p.startswith(prefix) for p in d.ports)
        )

    def for_link(self, link_id: str) -> tuple[Diagnostic, ...]:
        return tuple(d for d in self.diagnostics if link_id in d.links)

    def render(self) -> str:
        if not self.diagnostics:
            return "no diagnostics"
        return "\n".join(d.render() for d in self.diagnostics)
