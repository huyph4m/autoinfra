"""Seams the scenario service depends on but does not own (task T47).

* :class:`InstanceLookup` - which instances of a scenario are not archived (T53 supplies the
  real one; :class:`NoInstances` is the stub until then);
* :class:`TemplateSource` - topology templates (the catalog's ``TemplateCatalog`` satisfies it);
* :class:`LibraryLookup` - a library entry's published snapshot (T55);
* :class:`MemberDirectory` - whether a user belongs to a tenant (ownership transfer).

Each is a protocol so the service stays free of the packages that implement them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import CanvasLayout, Principal, Topology


@dataclass(frozen=True)
class InstanceRef:
    """An instance of a scenario, as far as the scenario service needs to know."""

    id: str
    state: str


@runtime_checkable
class InstanceLookup(Protocol):
    def unarchived(self, scenario_id: str, *, tenant: str) -> tuple[InstanceRef, ...]:
        """Instances of the scenario that are not archived (any state but archived)."""
        ...


class NoInstances:
    """The stub until the instance service exists (T53): no scenario has instances."""

    def unarchived(self, scenario_id: str, *, tenant: str) -> tuple[InstanceRef, ...]:
        return ()


@runtime_checkable
class TemplateSource(Protocol):
    def instantiate(
        self,
        template_id: str,
        variables: Mapping[str, Any] | None = None,
        *,
        tenant: str,
        name: str | None = None,
    ) -> Topology:
        """Expand a template into a topology for ``tenant`` (raises if unknown)."""
        ...


@dataclass(frozen=True)
class LibrarySnapshot:
    """A published, immutable snapshot of an approved scenario revision (T55)."""

    entry_id: str
    title: str
    topology: Topology
    summary: str = ""
    tags: tuple[str, ...] = ()
    layout: CanvasLayout = field(default_factory=CanvasLayout)


@runtime_checkable
class LibraryLookup(Protocol):
    def snapshot(self, entry_id: str, *, principal: Principal) -> LibrarySnapshot:
        """The entry's snapshot if ``principal`` may use it (the audience's use right and the
        permission to view the library); otherwise raise ``NotFoundError`` (an entry the caller
        may not use is indistinguishable from none)."""
        ...


@runtime_checkable
class MemberDirectory(Protocol):
    def is_member(self, user_id: str, tenant: str) -> bool:
        """Whether ``user_id`` is an active member of ``tenant`` (unknown: ``False``)."""
        ...
