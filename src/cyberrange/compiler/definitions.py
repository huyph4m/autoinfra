"""Resolving the node definitions a topology pins, before any side effect (T44).

The compiler re-resolves every pin at compile time, even though the revision was validated
when it was approved: a definition may have been deprecated since (invariant 11). Any
finding of :func:`cyberrange.topology.check_node` - unknown, unapproved, deprecated, digest
mismatch, kind mismatch, a parameter outside the schema, an undeclared port - refuses the
compile with a :class:`CompilationError` before a reservation exists. Nothing is
substituted. The result is plain data (:class:`ResolvedDefinition`) copied into the plan, so
a plan compiled earlier never changes when a newer definition version appears.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cyberrange.compiler.errors import CompilationError
from cyberrange.domain import NodeDefinitionPin, Topology
from cyberrange.topology import DefinitionSource, check_node, effective_parameters

CustomizationLookup = Callable[[NodeDefinitionPin, str], dict[str, Any] | None]


@dataclass(frozen=True)
class ResolvedDefinition:
    """One definition-backed node, resolved: pin, engine and validated parameters."""

    node: str
    pin: NodeDefinitionPin
    engine: str
    entry_point: str
    outputs: tuple[str, ...]
    parameters: dict[str, Any]
    os_customization: dict[str, Any] | None = None


def resolve_definitions(
    topology: Topology,
    source: DefinitionSource | None,
    *,
    revision_id: str,
    customization_lookup: CustomizationLookup | None = None,
) -> dict[str, ResolvedDefinition]:
    """Resolve and check every pinned node of ``topology`` (empty if none pins a definition).

    Raises :class:`CompilationError` listing every finding; its code is the single finding
    code when there is only one distinct code, else ``definition_invalid``. With pins but no
    configured registry the code is ``definition_lookup_unavailable`` (fail closed).
    """
    pinned = [n for n in topology.nodes if n.definition is not None]
    if not pinned:
        return {}
    if source is None:
        raise CompilationError(
            "the topology pins node definitions but no node definition registry is configured",
            code="definition_lookup_unavailable",
            source_revision_id=revision_id,
            details={"nodes": sorted(n.id for n in pinned)},
        )
    resolved: dict[str, ResolvedDefinition] = {}
    findings: list[dict[str, Any]] = []
    for node in pinned:
        result = check_node(node, topology.tenant, source)
        assert result is not None
        for issue in result.issues:
            findings.append(
                {
                    "code": issue.code,
                    "node": issue.node,
                    "field": issue.field,
                    "port": issue.port,
                    "message": issue.message,
                }
            )
        definition = result.definition
        if definition is not None and not result.issues:
            assert node.definition is not None
            os_cust = (
                customization_lookup(node.definition, topology.tenant)
                if customization_lookup is not None
                else None
            )
            if os_cust is not None and os_cust.get("mode") in (None, "none"):
                os_cust = None
            resolved[node.id] = ResolvedDefinition(
                node=node.id,
                pin=node.definition,
                engine=definition.engine.name,
                entry_point=definition.engine.entry_point,
                outputs=tuple(definition.engine.outputs),
                parameters=effective_parameters(definition.parameter_schema, node.config),
                os_customization=os_cust,
            )
    if findings:
        codes = sorted({f["code"] for f in findings})
        raise CompilationError(
            f"{len(findings)} node definition problem(s); nothing was reserved",
            code=codes[0] if len(codes) == 1 else "definition_invalid",
            source_revision_id=revision_id,
            details={"findings": sorted(findings, key=lambda f: (f["node"], f["code"]))},
        )
    return resolved
