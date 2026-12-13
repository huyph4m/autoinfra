"""T58: the knowledge download limit is a 429 problem with Retry-After."""

from __future__ import annotations

from cyberrange.api.errors import domain_problem, status_for
from cyberrange.knowledge.errors import DownloadRateLimitedError


def test_download_rate_limited_maps_to_429_with_retry_after() -> None:
    exc = DownloadRateLimitedError("slow down", details={"retry_after_seconds": 17})
    assert status_for(exc) == 429
    response = domain_problem(exc, "/api/v1/x")
    assert response.status_code == 429
    assert response.headers["retry-after"] == "17"
    assert b"download_rate_limited" in response.body and b"Too many requests" in response.body
