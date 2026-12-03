"""Image / component / licence approval lookup injected into validation (plan §4.1).

The topology package does not own the catalog; ``cyberrange.catalog`` (T09) implements
:class:`ApprovalLookup`. Anything a lookup does not positively approve is an error.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Protocol, runtime_checkable

from cyberrange.domain import ImageRef, Node


class ApprovalState(StrEnum):
    """Answer of an :class:`ApprovalLookup`. Only ``approved`` passes validation."""

    APPROVED = "approved"
    UNAPPROVED = "unapproved"
    """Known to the catalog but not approved (pending, rejected, expired, revoked)."""
    UNKNOWN = "unknown"
    """Not in the catalog at all."""


@runtime_checkable
class ApprovalLookup(Protocol):
    """Answers whether catalog content used by a topology is approved."""

    def component_state(self, component: str) -> ApprovalState:
        """Approval of a catalog component (``Node.component``)."""
        ...

    def image_state(self, image: ImageRef) -> ApprovalState:
        """Approval of an image/firmware at exactly this version (and checksum, if any)."""
        ...

    def licence_state(self, node: Node) -> ApprovalState:
        """Licence approval for what the node runs.

        ``approved`` when no licence is needed or an approved one covers the node's
        component/image version; ``unapproved`` when one is needed but not approved;
        ``unknown`` when the lookup cannot tell.
        """
        ...


ApprovalSource = ApprovalLookup | Callable[..., ApprovalLookup]
"""An approval lookup, or a factory called as ``factory(tenant=<tenant>)`` that builds the
lookup for one tenant (so tenant-private definitions are approved only for their tenant)."""


def approvals_for(source: ApprovalSource, tenant: str) -> ApprovalLookup:
    """The lookup to use for ``tenant``."""
    if isinstance(source, ApprovalLookup):
        return source
    return source(tenant=tenant)


class StaticApprovalLookup:
    """An explicit allow-list lookup for tests, fixtures and small deployments.

    Components and ``(image name, version)`` pairs listed as approved are approved; those
    listed as ``known_*`` are known but unapproved; everything else is unknown. A
    component (or, for a node without one, an image name) in ``licence_required`` needs a
    matching entry in ``licences_approved``.
    """

    def __init__(
        self,
        *,
        components: Iterable[str] = (),
        images: Iterable[tuple[str, str]] = (),
        known_components: Iterable[str] = (),
        known_images: Iterable[tuple[str, str]] = (),
        licence_required: Iterable[str] = (),
        licences_approved: Iterable[str] = (),
    ) -> None:
        self._components = frozenset(components)
        self._images = frozenset(images)
        self._known_components = frozenset(known_components)
        self._known_images = frozenset(known_images)
        self._licence_required = frozenset(licence_required)
        self._licences_approved = frozenset(licences_approved)

    def component_state(self, component: str) -> ApprovalState:
        if component in self._components:
            return ApprovalState.APPROVED
        if component in self._known_components:
            return ApprovalState.UNAPPROVED
        return ApprovalState.UNKNOWN

    def image_state(self, image: ImageRef) -> ApprovalState:
        key = (image.name, image.version)
        if key in self._images:
            return ApprovalState.APPROVED
        if key in self._known_images:
            return ApprovalState.UNAPPROVED
        return ApprovalState.UNKNOWN

    def licence_state(self, node: Node) -> ApprovalState:
        keys = [k for k in (node.component, node.image.name if node.image else None) if k]
        needed = [k for k in keys if k in self._licence_required]
        if all(k in self._licences_approved for k in needed):
            return ApprovalState.APPROVED
        return ApprovalState.UNAPPROVED
