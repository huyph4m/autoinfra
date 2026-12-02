"""Test-only POC guard for e2e tests that are not about the POC guard (task T32)."""

from __future__ import annotations


class AllowAllPocGuardForTests:
    """No reservation is POC-bound. Production code has no default guard; tests that build the
    run controller or range lifecycle directly pass this one explicitly."""

    def refuses(self, reservation_id: str) -> bool:
        return False
