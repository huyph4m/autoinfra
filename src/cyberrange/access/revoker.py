"""Implementation of the workflow ``AccessRevoker`` hook over the access services.

The lifecycle calls ``revoke`` at teardown, before the reservation is released. It revokes
every user grant and tears every site-to-site tunnel down (routes first). If anything is
left behind it *raises*, so the lifecycle stops before releasing addresses behind a live
credential or path (safety invariant 7); retrying after a fix completes the closeout.
"""

from __future__ import annotations

from collections.abc import Sequence

from cyberrange.access.errors import CredentialRevocationFailed, TeardownIncompleteError
from cyberrange.access.service import AccessService
from cyberrange.access.tunnel_models import TeardownRecord
from cyberrange.access.tunnels import SiteToSiteService


class ReservationAccessRevoker:
    def __init__(
        self, access: AccessService, site_to_site: SiteToSiteService | None = None
    ) -> None:
        self._access = access
        self._s2s = site_to_site

    def revoke(self, *, reservation_id: str, correlation_id: str, actor: str) -> Sequence[str]:
        """Attempt every grant revocation and every tunnel teardown, even if one fails, then
        raise listing everything that remains."""
        revoked: list[str] = []
        grant_error: CredentialRevocationFailed | None = None
        try:
            revoked += self._access.revoke_reservation(
                reservation_id, correlation_id=correlation_id, actor=actor
            )
        except CredentialRevocationFailed as exc:
            grant_error = exc
        incomplete = self._teardown(reservation_id, actor, "reservation closeout", revoked)
        if grant_error is not None or incomplete:
            raise TeardownIncompleteError(
                "access is not fully revoked; addresses must not be released",
                details={
                    "grant_ids": list(grant_error.details.get("grant_ids", []))
                    if grant_error is not None
                    else [],
                    "tunnel_ids": incomplete,
                    "correlation_id": correlation_id,
                },
            )
        return tuple(sorted(revoked))

    def _teardown(
        self, reservation_id: str, actor: str, reason: str, revoked: list[str]
    ) -> list[str]:
        if self._s2s is None:
            return []
        incomplete = []
        for record in self._s2s.teardown_reservation(reservation_id, actor=actor, reason=reason):
            revoked.append(record.tunnel_id)
            if not record.complete:
                incomplete.append(record.tunnel_id)
        return incomplete

    def emergency_stop(
        self, reservation_id: str, *, correlation_id: str, actor: str, reason: str, tenant: str
    ) -> tuple[TeardownRecord, ...]:
        """Quarantine and disconnect users, then tear every tunnel down. Returns the teardown
        records (kept, including incomplete ones); raises if a path remains."""
        self._access.emergency_disconnect(
            reservation_id,
            correlation_id=correlation_id,
            actor=actor,
            reason=reason,
            tenant=tenant,
        )
        if self._s2s is None:
            return ()
        records = self._s2s.teardown_reservation(reservation_id, actor=actor, reason=reason)
        incomplete = [r.tunnel_id for r in records if not r.complete]
        if incomplete:
            raise TeardownIncompleteError(
                "an emergency stop left a tunnel path in place",
                details={"tunnel_ids": incomplete, "correlation_id": correlation_id},
            )
        return records
