"""SiteRoutedBackend routes new rows by their reservation's site (T30 review nit 3)."""

from __future__ import annotations

import pytest

from cyberrange.adapters.backend import SiteRoutedBackend
from cyberrange.domain import CyberRangeError


class _Store:
    def __init__(self) -> None:
        self.added: list[dict[str, object]] = []

    def add(self, **fields: object) -> object:
        self.added.append(fields)
        return fields


def _routed() -> tuple[SiteRoutedBackend, _Store, _Store]:
    east, mock = _Store(), _Store()
    backend = SiteRoutedBackend(
        {"lab-east": east, "mock-1": mock},  # type: ignore[dict-item]
        site_of_reservation=lambda reservation_id: "lab-east",
    )
    return backend, east, mock


def test_a_row_routes_to_its_reservation_site() -> None:
    backend, east, mock = _routed()
    backend.add(reservation_id="res-1", name="n1")
    assert len(east.added) == 1 and mock.added == []


def test_a_caller_site_never_overrides_the_reservation_site() -> None:
    backend, east, mock = _routed()
    with pytest.raises(CyberRangeError) as caught:
        backend.add(reservation_id="res-1", site="mock-1", name="n1")
    assert caught.value.code == "unroutable_resource"
    assert east.added == [] and mock.added == []


def test_a_matching_explicit_site_is_accepted() -> None:
    backend, east, _ = _routed()
    backend.add(reservation_id="res-1", site="lab-east", name="n1")
    assert len(east.added) == 1
