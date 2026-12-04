"""Reference to one exact node definition version (kept apart to avoid an import cycle:
``Node`` pins a definition, and a definition reuses ``HealthCheck`` from the topology)."""

from __future__ import annotations

from typing import Annotated

from pydantic import StringConstraints

from cyberrange.domain.common import ContentHash, DomainModel, Name

DefinitionVersion = Annotated[
    str, StringConstraints(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+(-[A-Za-z0-9.]+)?$", max_length=64)
]
"""A semantic version (``1.2.3``, ``1.0.0-rc.1``). Versions of a definition are immutable."""


class NodeDefinitionPin(DomainModel):
    """A reference to one exact version of a node definition, with its content digest.

    ``digest`` has the kernel's content-hash form, ``sha256:<64 lowercase hex>``
    (:data:`~cyberrange.domain.ContentHash`); a malformed digest is rejected.
    """

    id: Name
    version: DefinitionVersion
    digest: ContentHash
