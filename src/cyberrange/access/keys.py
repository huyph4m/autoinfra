"""Key provisioning behind a protocol: private keys are never held, only references.

An injected :class:`KeyProvider` (a secrets manager / PKI in production, an obvious fake in
tests) creates key material for one identity and one purpose. It returns the *public* part
and ``secret://`` references to the private part; the private key itself never enters a
model, a rendered config, an audit event or a log (safety invariant 8). Rendered client
configs carry the reference where the key would go; the delivery service substitutes the
value at the last hop.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Protocol, runtime_checkable

from pydantic import StringConstraints

from cyberrange.domain import DomainModel, Name, VpnProtocol

SECRET_REF_TEXT_PATTERN = r"^secret://[a-z0-9][a-z0-9._/-]{0,254}$"
SecretRefText = Annotated[str, StringConstraints(pattern=SECRET_REF_TEXT_PATTERN)]
"""A ``secret://...`` reference as text (the only form private material takes here)."""


PublicKeyText = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9+/=_.:-]{1,400}$")]
"""Single-line key text (base64-style alphabet): it is interpolated into config text, so
newlines and spaces can never inject config lines."""


class KeyMaterial(DomainModel):
    """What a key provider hands back: identifiers, the public key, private *references*."""

    key_id: Name
    private_key_ref: SecretRefText
    public_key: PublicKeyText
    psk_ref: SecretRefText | None = None
    cert_ref: SecretRefText | None = None
    """OpenVPN client certificate reference (the certificate chain is referenced, not held)."""


@runtime_checkable
class KeyProvider(Protocol):
    """Source of per-identity key material. All methods but ``issue`` are idempotent."""

    def issue(
        self,
        *,
        purpose: str,
        owner: str,
        reservation_id: str,
        protocol: VpnProtocol,
        expires_at: datetime,
    ) -> KeyMaterial:
        """Create fresh key material. Never returns material it returned before."""
        ...

    def revoke(self, key_id: str) -> None:
        """Disable the credential: it can no longer authenticate."""
        ...

    def destroy(self, key_id: str) -> None:
        """Remove the key material entirely (after ``revoke``)."""
        ...

    def exists(self, key_id: str) -> bool:
        """True while any usable or revocable material for ``key_id`` is still held."""
        ...
