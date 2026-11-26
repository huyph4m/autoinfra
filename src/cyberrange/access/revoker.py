"""Implementation of the workflow ``AccessRevoker`` hook over the access services.

The lifecycle calls ``revoke`` at teardown, before the reservation is released. It revokes
every user grant and tears every site-to-site tunnel down (routes first). If anything is
left behind it *raises*, so the lifecycle stops before releasing addresses behind a live
credential or path (safety invariant 7); retrying after a fix completes the closeout.
"""

from __future__ import annotations

from collections.abc import Sequence

from cyberrange.access.errors import TeardownIncompleteError
from cyberrange.access.service import AccessService
from cyberrange.access.tunnels import SiteToSiteService


class ReservationAccessRevoker:
    def __init__(
        self, access: AccessService, site_to_site: SiteToSiteService | None = None
    ) -> None:
        self._access = access
        self._s2s = site_to_site

    def revoke(self, *, reservation_id: str, correlation_id: str, actor: str) -> Sequence[str]:
        revoked: list[str] = list(
            self._access.revoke_reservation(
                reservation_id, correlation_id=correlation_id, actor=actor
            )
        )
        if self._s2s is not None:
            incomplete = []
            for record in self._s2s.teardown_reservation(reservation_id, actor=actor):
                revoked.append(record.tunnel_id)
                if not record.complete:
                    incomplete.append(record.tunnel_id)
            if incomplete:
                raise TeardownIncompleteError(
                    "a site-to-site tunnel is not fully torn down; addresses must not be released",
                    details={"tunnel_ids": incomplete, "correlation_id": correlation_id},
                )
        return tuple(sorted(revoked))

    def emergency_stop(
        self, reservation_id: str, *, correlation_id: str, actor: str, reason: str
    ) -> None:
        """Quarantine and disconnect users, and suspend (withdraw routes of) every tunnel."""
        self._access.emergency_disconnect(
            reservation_id, correlation_id=correlation_id, actor=actor, reason=reason
        )
        if self._s2s is not None:
            self._s2s.teardown_reservation(reservation_id, actor=actor, reason=reason)
