"""Signed run manifests (plan §9 "signature or checksum"; CLAUDE.md invariant 8).

The run controller signs :meth:`RunManifest.signing_hash` (everything but the signature,
approvals included) through an injected :class:`Signer`. A signer is keyed by a secret
*reference* (``secret://...``); the key material is resolved only inside the signer, never
stored in a model, log or test. :class:`HmacSigner` is the HMAC-SHA256 implementation;
``HmacSigner.for_testing`` derives a deterministic key from the reference itself, so tests
need no key material.

Verification is fail-closed: a missing signature, another algorithm, another key reference
or a mismatching value is a :class:`ManifestIntegrityError`.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from typing import Protocol, runtime_checkable

from cyberrange.domain import ManifestSignature, RunManifest, SecretRef
from cyberrange.runs.errors import ManifestIntegrityError

HMAC_SHA256 = "hmac-sha256"

KeyResolver = Callable[[str], bytes]
"""Resolves a secret reference to key bytes (a site agent / secret manager in production)."""


@runtime_checkable
class Signer(Protocol):
    """Signs and verifies the manifest signing hash under one secret-referenced key."""

    algorithm: str
    key_ref: SecretRef

    def sign(self, digest: str) -> str:
        """Hex signature of ``digest`` (a ``sha256:<hex>`` signing hash)."""
        ...

    def verify(self, digest: str, value: str) -> bool:
        """True if ``value`` is the signature of ``digest``."""
        ...


class HmacSigner:
    """HMAC-SHA256 over the signing hash, keyed through ``resolve_key(key_ref)``."""

    algorithm = HMAC_SHA256

    def __init__(self, key_ref: SecretRef | str, resolve_key: KeyResolver) -> None:
        self.key_ref: SecretRef = (
            key_ref if isinstance(key_ref, SecretRef) else SecretRef(ref=key_ref)
        )
        self._resolve_key = resolve_key

    @classmethod
    def for_testing(cls, key_ref: str = "secret://runs/test/manifest-signing") -> HmacSigner:
        """A signer whose key is derived from the reference text: no key material anywhere."""
        return cls(
            key_ref, lambda ref: hashlib.sha256(b"cyberrange-test-key:" + ref.encode()).digest()
        )

    def _mac(self, digest: str) -> str:
        key = self._resolve_key(self.key_ref.ref)
        return hmac.new(key, digest.encode("utf-8"), hashlib.sha256).hexdigest()

    def sign(self, digest: str) -> str:
        return self._mac(digest)

    def verify(self, digest: str, value: str) -> bool:
        return hmac.compare_digest(self._mac(digest), value)


def sign_manifest(manifest: RunManifest, signer: Signer) -> RunManifest:
    """A copy of ``manifest`` carrying the signature over its current signing hash."""
    signature = ManifestSignature(
        algorithm=signer.algorithm,
        key_ref=signer.key_ref,
        value=signer.sign(manifest.signing_hash()),
    )
    return manifest.with_signature(signature)


def verify_manifest(manifest: RunManifest, signer: Signer) -> None:
    """Raise :class:`ManifestIntegrityError` unless the signature verifies (fail closed)."""
    signature = manifest.signature
    if signature is None:
        raise ManifestIntegrityError(
            "the run manifest is not signed",
            code="manifest_unsigned",
            details={"run_id": manifest.run_id},
        )
    if signature.algorithm != signer.algorithm or signature.key_ref != signer.key_ref:
        raise ManifestIntegrityError(
            "the run manifest was signed with another algorithm or key",
            code="manifest_signature_key_mismatch",
            details={"run_id": manifest.run_id},
        )
    if not signer.verify(manifest.signing_hash(), signature.value):
        raise ManifestIntegrityError(
            "the run manifest signature does not verify: its content changed after signing",
            code="manifest_signature_invalid",
            details={"run_id": manifest.run_id},
        )
