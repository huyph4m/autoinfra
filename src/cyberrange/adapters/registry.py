"""Adapter registry: only approved, integrity-checked adapter versions can be bound.

``register`` accepts a :class:`CapabilityManifest` (optionally with the adapter instance
that implements it at one site) only if:

* its ``checksum`` equals its content hash (``bad_checksum``);
* it is approved now: status ``approved``, every approval record bound to the content
  hash, from a role in ``MANIFEST_APPROVER_ROLES``, not future-dated and not expired, and
  at least one record from a ``security_approver`` (``manifest_not_approved``);
* a ``signature``, when present, verifies with the configured :class:`ManifestVerifier`;
  with no verifier configured a signed manifest is rejected (fail closed), a verifier that
  raises counts as a failed verification, and with ``require_signature=True`` an unsigned
  manifest is rejected too (``bad_signature``, ``signature_required``);
* no adapter with the same name and version is registered *for the same site*
  (``duplicate_adapter``), and the same name and version registered for another site has
  identical manifest content (``manifest_content_conflict``);
* an adapter instance, if given, carries exactly this manifest and is bound to the given
  site (``adapter_manifest_mismatch``).

**Sites.** Entries are keyed by ``(site, name, version)``. Registering with an adapter
binds it to ``adapter.site``; registering a manifest alone with ``site=None`` records a
site-independent catalogue entry. The same adapter version can therefore be bound once
per site (two ESXi sites both run ``esxi-compute 1.0.0``).

Lookups are deterministic: results are sorted by ``(name, version, site)``. Nothing is
guessed: :meth:`AdapterRegistry.get` without a version succeeds only if exactly one
version matches, without a site only if exactly one site matches, and
:meth:`AdapterRegistry.resolve` checks a run's :class:`AdapterPin` against the manifest
digest. Every decision is audited (``adapter.register``).
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from cyberrange.adapters.contract import Adapter, check_site
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.domain import (
    AdapterFamily,
    AdapterPin,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
    DomainValidationError,
    IdFactory,
    IdPrefix,
    InvariantViolationError,
    ManifestSignature,
    NotFoundError,
    PolicyDeniedError,
)


@runtime_checkable
class ManifestVerifier(Protocol):
    """Checks a manifest signature over the manifest's content hash. Implementations
    resolve ``signature.key_ref`` at the edge; the key never enters a model."""

    def verify(self, digest: str, signature: ManifestSignature) -> bool: ...


@dataclass(frozen=True)
class RegisteredAdapter:
    manifest: CapabilityManifest
    adapter: Adapter | None
    manifest_hash: str
    site: str | None
    """The site the adapter instance is bound to; ``None`` for a catalogue entry."""

    @property
    def name(self) -> str:
        return self.manifest.name

    @property
    def version(self) -> str:
        return self.manifest.version

    def pin(self) -> AdapterPin:
        return self.manifest.pin()

    def require_adapter(self) -> Adapter:
        if self.adapter is None:
            raise NotFoundError(
                f"no adapter instance is bound for {self.name} {self.version}",
                code="adapter_not_bound",
            )
        return self.adapter


def _site(site: str | None) -> str | None:
    """``None`` (no site) or a valid site name; ``""`` and blanks are rejected."""
    return None if site is None else check_site(site)


def _sort_key(entry: RegisteredAdapter) -> tuple[str, str, str]:
    return (entry.name, entry.version, entry.site or "")


class AdapterRegistry:
    def __init__(
        self,
        *,
        clock: Clock,
        ids: IdFactory,
        audit: AuditSink,
        verifier: ManifestVerifier | None = None,
        require_signature: bool = False,
    ) -> None:
        self._clock = clock
        self._ids = ids
        self._audit = audit
        self._verifier = verifier
        self._require_signature = require_signature
        self._entries: dict[tuple[str, str, str], RegisteredAdapter] = {}
        self._lock = threading.Lock()

    # -- registration ---------------------------------------------------------------

    def register(
        self,
        manifest: CapabilityManifest,
        adapter: Adapter | None = None,
        *,
        site: str | None = None,
        actor: str = "adapter-registry",
        correlation_id: str | None = None,
    ) -> RegisteredAdapter:
        """Register an approved, verified manifest (and its adapter at a site)."""
        correlation = correlation_id or self._ids.new_id(IdPrefix.CORRELATION)
        bound_site = site if site is not None or adapter is None else adapter.site
        try:
            bound_site = _site(bound_site)
            entry = self._admit(manifest, adapter, bound_site)
        except (
            PolicyDeniedError,
            ConflictError,
            InvariantViolationError,
            DomainValidationError,
        ) as exc:
            if isinstance(exc, DomainValidationError):
                bound_site = None
            self._emit(manifest, bound_site, actor, correlation, AuditOutcome.DENIED, exc.code)
            raise
        self._emit(manifest, bound_site, actor, correlation, AuditOutcome.SUCCESS, None)
        return entry

    def _verify(self, digest: str, signature: ManifestSignature) -> bool:
        if self._verifier is None:
            return False
        try:
            return self._verifier.verify(digest, signature) is True
        except Exception:  # a broken verifier is a failed verification (fail closed)
            return False

    def _admit(
        self, manifest: CapabilityManifest, adapter: Adapter | None, site: str | None
    ) -> RegisteredAdapter:
        if not isinstance(manifest, CapabilityManifest):
            raise InvariantViolationError(
                "register takes a CapabilityManifest", code="bad_manifest"
            )
        details = {"adapter": manifest.name, "version": manifest.version, "site": site}
        if not manifest.checksum_ok():
            raise PolicyDeniedError(
                "manifest checksum does not match its content", code="bad_checksum", details=details
            )
        problem = manifest.approval_problem(self._clock.now())
        if problem is not None:
            raise PolicyDeniedError(
                f"manifest is not approved: {problem}",
                code="manifest_not_approved",
                details=details,
            )
        digest = manifest.content_hash()
        if manifest.signature is None:
            if self._require_signature:
                raise PolicyDeniedError(
                    "manifest must be signed", code="signature_required", details=details
                )
        elif not self._verify(digest, manifest.signature):
            raise PolicyDeniedError(
                "manifest signature does not verify", code="bad_signature", details=details
            )
        if adapter is not None and (
            not isinstance(adapter, Adapter) or adapter.manifest != manifest or adapter.site != site
        ):
            raise InvariantViolationError(
                "the adapter instance does not carry this manifest at this site",
                code="adapter_manifest_mismatch",
                details=details,
            )
        slot = (site or "", manifest.name, manifest.version)
        with self._lock:
            if slot in self._entries:
                raise ConflictError(
                    "an adapter with this name and version is already registered for this site",
                    code="duplicate_adapter",
                    details=details,
                )
            for (_, name, version), other in self._entries.items():
                same = (name, version) == (manifest.name, manifest.version)
                if same and other.manifest_hash != digest:
                    raise ConflictError(
                        "this name and version is registered elsewhere with other content",
                        code="manifest_content_conflict",
                        details=details,
                    )
            entry = RegisteredAdapter(
                manifest=manifest, adapter=adapter, manifest_hash=digest, site=site
            )
            self._entries[slot] = entry
        return entry

    def _emit(
        self,
        manifest: CapabilityManifest,
        site: str | None,
        actor: str,
        correlation_id: str,
        outcome: AuditOutcome,
        code: str | None,
    ) -> None:
        name = getattr(manifest, "name", "unknown")
        version = getattr(manifest, "version", "unknown")
        self._audit.emit(
            AuditEvent.new(
                clock=self._clock,
                ids=self._ids,
                actor=actor,
                action="adapter.register",
                subject_type="adapter",
                subject_id=f"{name}@{version}",
                tenant=None,
                correlation_id=correlation_id,
                outcome=outcome,
                details={"error_code": code, "site": site},
            )
        )

    # -- lookup ---------------------------------------------------------------------

    def entries(self, *, site: str | None = None) -> tuple[RegisteredAdapter, ...]:
        """Every entry (or one site's bound adapters), sorted by (name, version, site)."""
        site = _site(site)
        with self._lock:
            found = [e for e in self._entries.values() if site is None or e.site == site]
        return tuple(sorted(found, key=_sort_key))

    def get(
        self, name: str, version: str | None = None, *, site: str | None = None
    ) -> RegisteredAdapter:
        """One entry by name. Without a version only if exactly one version matches;
        without a site only if exactly one site matches."""
        found = [
            e
            for e in self.entries(site=site)
            if e.name == name and (version is None or e.version == version)
        ]
        if not found:
            raise NotFoundError(
                f"adapter {name} {version or ''} is not registered".replace("  ", " "),
                code="adapter_not_registered",
            )
        if len({e.version for e in found}) > 1:
            raise ConflictError(
                f"adapter {name} has several registered versions; pin one",
                code="ambiguous_adapter_version",
                details={"versions": sorted({e.version for e in found})},
            )
        if len(found) > 1:
            raise ConflictError(
                f"adapter {name} is registered for several sites; name the site",
                code="ambiguous_adapter_site",
                details={"sites": [e.site for e in found]},
            )
        return found[0]

    def resolve(self, pin: AdapterPin, *, site: str | None = None) -> RegisteredAdapter:
        """The registered adapter matching a run-manifest pin, digest included."""
        entry = self.get(pin.name, pin.version, site=site)
        if entry.manifest.family is not pin.family or entry.manifest_hash != pin.manifest_hash:
            raise ConflictError(
                "the registered manifest does not match the pin",
                code="adapter_pin_mismatch",
                details={"adapter": pin.name, "version": pin.version},
            )
        return entry

    def find(
        self,
        *,
        family: AdapterFamily | None = None,
        provider: str | None = None,
        capability: str | None = None,
        capabilities: Iterable[str] = (),
        operation: str | None = None,
        site: str | None = None,
    ) -> tuple[RegisteredAdapter, ...]:
        """Registered adapters matching every given filter, sorted."""
        wanted = set(capabilities) | ({capability} if capability else set())
        return tuple(
            e
            for e in self.entries(site=site)
            if (family is None or e.manifest.family is family)
            and (provider is None or e.manifest.provider == provider)
            and wanted <= set(e.manifest.capabilities)
            and (operation is None or e.manifest.supports(operation))
        )

    def for_provider(
        self, family: AdapterFamily, provider: str, *, site: str | None = None
    ) -> RegisteredAdapter:
        """The single adapter bound for a family at a site's provider (e.g. compute on
        ``esxi`` at ``lab-1``). Zero or several candidates is an error: nothing is
        substituted."""
        found = self.find(family=family, provider=provider, site=site)
        if not found:
            raise NotFoundError(
                f"no {family.value} adapter is registered for provider {provider}",
                code="adapter_not_registered",
            )
        if len(found) > 1 and len({(e.name, e.version) for e in found}) == 1:
            raise ConflictError(
                f"{found[0].name} {found[0].version} is bound at several sites; name the site",
                code="ambiguous_adapter_site",
                details={"sites": [e.site for e in found]},
            )
        if len(found) > 1:
            raise ConflictError(
                f"several {family.value} adapters are registered for provider {provider}",
                code="ambiguous_adapter_version",
                details={"candidates": [f"{e.name}@{e.version}@{e.site}" for e in found]},
            )
        return found[0]
