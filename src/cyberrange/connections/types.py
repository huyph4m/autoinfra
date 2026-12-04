"""The registry of connection types (task T46).

Types come from adapter capability manifests (``CapabilityManifest.connection``) and from the
built-in declarations. The registry is extensible: an adapter family registered later (the IaC
engine family of T52) adds its type with :meth:`ConnectionTypeRegistry.register`. Registering
the same type with a different definition is a conflict (a type never changes silently under
saved connections).
"""

from __future__ import annotations

from collections.abc import Iterable

from cyberrange.adapters import BUILTIN_CONNECTION_TYPES, CapabilityManifest, ConnectionRequirement
from cyberrange.domain import ConflictError, DomainValidationError


class ConnectionTypeRegistry:
    def __init__(self, requirements: Iterable[ConnectionRequirement] = ()) -> None:
        self._types: dict[str, ConnectionRequirement] = {}
        for requirement in requirements:
            self.register(requirement)

    @classmethod
    def default(cls) -> ConnectionTypeRegistry:
        return cls(BUILTIN_CONNECTION_TYPES)

    def register(self, requirement: ConnectionRequirement) -> None:
        existing = self._types.get(requirement.connection_type)
        if existing is not None and existing != requirement:
            raise ConflictError(
                "a different definition of this connection type is already registered",
                code="connection_type_conflict",
                details={"connection_type": requirement.connection_type},
            )
        self._types[requirement.connection_type] = requirement

    def register_manifest(self, manifest: CapabilityManifest) -> None:
        """Register the type the manifest declares (a manifest with none is ignored: it needs
        no connection)."""
        if manifest.connection is not None:
            self.register(manifest.connection)

    def get(self, connection_type: str) -> ConnectionRequirement:
        found = self._types.get(connection_type)
        if found is None:
            raise DomainValidationError(
                "unknown connection type",
                code="unknown_connection_type",
                details={"connection_type": connection_type[:60], "known": self.names()},
            )
        return found

    def names(self) -> list[str]:
        return sorted(self._types)

    def all(self) -> tuple[ConnectionRequirement, ...]:
        return tuple(self._types[name] for name in sorted(self._types))
