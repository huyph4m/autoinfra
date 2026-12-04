"""Scenario package: topology, layout and metadata as one reviewable YAML document (T47).

::

    kind: scenario_package
    format_version: 1
    metadata: {title, summary, tags, topology_hash, ...}
    topology: {...}      # the topology content, compact, without layout
    layout: {...}        # canvas positions, sticky notes, viewport

Importing treats the document as untrusted (invariant 14): the size is limited **before**
parsing, YAML anchors and aliases are refused, the type is decided by the ``kind`` field and
never by a file name, unknown keys are refused, and nothing in it is fetched or executed. The
recorded ``topology_hash`` is verified against the parsed topology, so an edited package
cannot pass as the one that was exported. Approval state is never part of a package.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints

from cyberrange.domain import (
    DEFAULT_MAX_DOCUMENT_BYTES,
    CanvasLayout,
    ContentHash,
    DomainModel,
    Topology,
    dump_yaml,
    load_yaml,
)
from cyberrange.scenarios.models import MAX_SUMMARY_LENGTH, MAX_TAGS, Scenario, Tag, Title

PACKAGE_KIND = "scenario_package"
PACKAGE_FORMAT_VERSION = 1
MAX_PACKAGE_BYTES = DEFAULT_MAX_DOCUMENT_BYTES
"""A package is at most 1 MiB of text; larger is refused before it is parsed."""


class PackageMetadata(DomainModel):
    title: Title
    summary: Annotated[str, StringConstraints(max_length=MAX_SUMMARY_LENGTH)] = ""
    tags: tuple[Tag, ...] = Field(default=(), max_length=MAX_TAGS)
    topology_hash: ContentHash
    """Content hash of the topology as exported; verified on import."""
    revision_number: Annotated[int, Field(ge=1)] | None = None
    """Informational: the approved revision number exported (never imported as approval)."""


class PackageDocument(DomainModel):
    kind: Literal["scenario_package"]
    format_version: Literal[1]
    metadata: PackageMetadata
    topology: dict[str, Any]
    layout: dict[str, Any] = Field(default_factory=dict)


def build_package(
    scenario: Scenario,
    topology: Topology,
    layout: CanvasLayout,
    *,
    revision_number: int | None = None,
) -> str:
    """The deterministic YAML package for ``topology`` with the scenario's metadata."""
    document: dict[str, Any] = {
        "kind": PACKAGE_KIND,
        "format_version": PACKAGE_FORMAT_VERSION,
        "metadata": {
            "title": scenario.title,
            "summary": scenario.summary,
            "tags": list(scenario.tags),
            "topology_hash": topology.compute_hash(),
            **({"revision_number": revision_number} if revision_number is not None else {}),
        },
        "topology": topology.without_layout().to_data(exclude_defaults=True),
        "layout": layout.to_data(),
    }
    return dump_yaml(document)


def read_package(text: str) -> PackageDocument:
    """Parse a package. Oversize, aliases, duplicate keys, a wrong ``kind`` or unknown keys
    raise ``DomainValidationError`` (the size is checked before any parsing)."""
    return PackageDocument.parse(load_yaml(text, max_bytes=MAX_PACKAGE_BYTES))
