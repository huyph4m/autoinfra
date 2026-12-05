"""The port through which an access grant becomes (and stops being) a gateway peer (T57,
carried from the T56 review).

``AccessService`` issues and revokes grants and their credentials; it knows nothing of a
gateway. A :class:`GrantPeers` implementation (``access_gateway.GatewayGrantPeers``) makes the
gateway hold exactly the peer a grant describes, and removes it again. The service calls
``ensure`` before the grant is stored (a gateway that cannot hold the peer means no grant) and
``remove`` before the credentials are revoked (the peer goes first, then the keys).
"""

from __future__ import annotations

from typing import Protocol

from cyberrange.access.models import AccessGrant


class GrantPeers(Protocol):
    def ensure(self, grant: AccessGrant) -> None:
        """Make the gateway hold the grant's peer, proven by read-back. Raises on failure."""
        ...

    def remove(self, grant: AccessGrant) -> None:
        """Remove the grant's peer if the platform created it; absent is fine. Raises if it
        cannot be removed or is not the platform's."""
        ...


__all__ = ["GrantPeers"]
