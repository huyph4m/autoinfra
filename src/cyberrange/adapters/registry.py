"""Adapter registry: only approved, integrity-checked adapter versions can be bound.

``register`` accepts a :class:`CapabilityManifest` (optionally with the adapter instance
that implements it at this site) only if:

* its ``checksum`` equals its content hash (``bad_checksum``);
* it is approved now: status ``approved`` and every approval record bound to the content
  hash, not future-dated and not expired (``manifest_not_approved``);
* a ``signature``, when present, verifies with the configured :class:`ManifestVerifier`;
  with no verifier configured a signed manifest is rejected (fail closed), and with
  ``require_signature=True`` an unsigned one is too (``bad_signature``,
  ``signature_required``);
* no adapter with the same name and version is registered (``duplicate_adapter``);
* an adapter instance, if given, carries exactly this manifest and matches its
  family/provider (``adapter_manifest_mismatch``).

Lookups are deterministic: results are sorted by ``(name, version)``. There is no
"latest": :meth:`AdapterRegistry.get` without a version succeeds only if exactly one
version is registered, and :meth:`AdapterRegistry.resolve` checks a run's
:class:`AdapterPin` against the manifest digest. Every decision is audited.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from cyberrange.adapters.contract import Adapter
from cyberrange.adapters.manifest import CapabilityManifest
from cyberrange.domain import (
    AdapterFamily,
    AdapterPin,
    AuditEvent,
    AuditOutcome,
    AuditSink,
    Clock,
    ConflictError,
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
        self._entries: dict[tuple[str, str], RegisteredAdapter] = {}
        self._lock = threading.Lock()

    # -- registration ---------------------------------------------------------------

    def register(
        self,
        manifest: CapabilityManifest,
        adapter: Adapter | None = None,
        *,
        actor: str = "adapter-registry",
        correlation_id: str | None = None,
    ) -> RegisteredAdapter:
        """Register an approved, verified manifest (and its adapter). Raises on rejection."""
        correlation = correlation_id or self._ids.new_id(IdPrefix.CORRELATION)
        try:
            entry = self._admit(manifest, adapter)
        except (PolicyDeniedError, ConflictError, InvariantViolationError) as exc:
            self._emit(manifest, actor, correlation, AuditOutcome.DENIED, exc.code)
            raise
        self._emit(manifest, actor, correlation, AuditOutcome.SUCCESS, None)
        return entry

    def _admit(self, manifest: CapabilityManifest, adapter: Adapter | None) -> RegisteredAdapter:
        if not isinstance(manifest, CapabilityManifest):
            raise InvariantViolationError(
                "register takes a CapabilityManifest", code="bad_manifest"
            )
        details = {"adapter": manifest.name, "version": manifest.version}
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
        elif self._verifier is None or not self._verifier.verify(digest, manifest.signature):
            raise PolicyDeniedError(
                "manifest signature does not verify", code="bad_signature", details=details
            )
        if adapter is not None and (
            not isinstance(adapter, Adapter) or adapter.manifest != manifest
        ):
            raise InvariantViolationError(
                "the adapter instance does not carry this manifest",
                code="adapter_manifest_mismatch",
                details=details,
            )
        slot = (manifest.name, manifest.version)
        with self._lock:
            if slot in self._entries:
                raise ConflictError(
                    "an adapter with this name and version is already registered",
                    code="duplicate_adapter",
                    details=details,
                )
            entry = RegisteredAdapter(manifest=manifest, adapter=adapter, manifest_hash=digest)
            self._entries[slot] = entry
        return entry

    def _emit(
        self,
        manifest: CapabilityManifest,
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
                details={"error_code": code},
            )
        )

    # -- lookup ---------------------------------------------------------------------

    def entries(self) -> tuple[RegisteredAdapter, ...]:
        with self._lock:
            return tuple(self._entries[k] for k in sorted(self._entries))

    def get(self, name: str, version: str | None = None) -> RegisteredAdapter:
        """Exact ``name@version``; without a version, only if exactly one is registered."""
        if version is not None:
            with self._lock:
                entry = self._entries.get((name, version))
            if entry is None:
                raise NotFoundError(
                    f"adapter {name} {version} is not registered",
                    code="adapter_not_registered",
                )
            return entry
        versions = [e for e in self.entries() if e.name == name]
        if not versions:
            raise NotFoundError(f"adapter {name} is not registered", code="adapter_not_registered")
        if len(versions) > 1:
            raise ConflictError(
                f"adapter {name} has several registered versions; pin one",
                code="ambiguous_adapter_version",
                details={"versions": [e.version for e in versions]},
            )
        return versions[0]

    def resolve(self, pin: AdapterPin) -> RegisteredAdapter:
        """The registered adapter matching a run-manifest pin, digest included."""
        entry = self.get(pin.name, pin.version)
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
    ) -> tuple[RegisteredAdapter, ...]:
        """Registered adapters matching every given filter, sorted by (name, version)."""
        wanted = set(capabilities) | ({capability} if capability else set())
        return tuple(
            e
            for e in self.entries()
            if (family is None or e.manifest.family is family)
            and (provider is None or e.manifest.provider == provider)
            and wanted <= set(e.manifest.capabilities)
            and (operation is None or e.manifest.supports(operation))
        )

    def for_provider(self, family: AdapterFamily, provider: str) -> RegisteredAdapter:
        """The single adapter bound for a family at a site's provider (e.g. compute on
        ``esxi``). Zero or several candidates is an error: nothing is substituted."""
        found = self.find(family=family, provider=provider)
        if not found:
            raise NotFoundError(
                f"no {family.value} adapter is registered for provider {provider}",
                code="adapter_not_registered",
            )
        if len(found) > 1:
            raise ConflictError(
                f"several {family.value} adapters are registered for provider {provider}",
                code="ambiguous_adapter_version",
                details={"candidates": [f"{e.name}@{e.version}" for e in found]},
            )
        return found[0]
