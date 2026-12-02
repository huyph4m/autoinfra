"""A registry built from the real T11 stimulus manifests, for development and tests.

There are no stand-in manifests: this module takes the four sealed manifests the T11
adapters ship (``trex``, ``ostinato``, ``atomic-red-team``, ``caldera``), approves them as a
stand-in security approver (test/dev only) and registers them as site-independent catalogue
entries. The resolver always resolves against whatever manifests are in the registry, never
against names here.
"""

from __future__ import annotations

from cyberrange.adapters import AdapterRegistry, CapabilityManifest
from cyberrange.domain import (
    ApprovalRecord,
    AuditSink,
    Clock,
    IdFactory,
    IdPrefix,
    NullAuditSink,
    Role,
)
from cyberrange.stimulus import atomic_manifest, caldera_manifest, ostinato_manifest, trex_manifest


def stimulus_manifests() -> tuple[CapabilityManifest, ...]:
    """The four real, sealed-but-unapproved T11 manifests, sorted by name."""
    manifests = (trex_manifest(), ostinato_manifest(), atomic_manifest(), caldera_manifest())
    return tuple(sorted(manifests, key=lambda m: m.name))


def approve(manifest: CapabilityManifest, *, clock: Clock, ids: IdFactory) -> CapabilityManifest:
    """Approve ``manifest`` as a stand-in security approver (test/dev only)."""
    record = ApprovalRecord(
        approval_id=ids.new_id(IdPrefix.APPROVAL),
        approver="stimulus-security-approver",
        approver_role=Role.SECURITY_APPROVER,
        decided_at=clock.now(),
        subject_hash=manifest.content_hash(),
    )
    return manifest.approved_by(record)


def build_stimulus_registry(
    *,
    clock: Clock,
    ids: IdFactory,
    audit: AuditSink | None = None,
    site: str | None = None,
    include: tuple[str, ...] | None = None,
) -> AdapterRegistry:
    """A registry with the real stimulus manifests approved and registered.

    ``include`` limits registration to those adapter names (for tests that remove an
    adapter); ``None`` registers all four. ``site=None`` registers site-independent
    catalogue entries (no adapter instance), which is what the resolver looks up by default.
    """
    registry = AdapterRegistry(clock=clock, ids=ids, audit=audit or NullAuditSink())
    for manifest in stimulus_manifests():
        if include is not None and manifest.name not in include:
            continue
        registry.register(approve(manifest, clock=clock, ids=ids), site=site)
    return registry
