"""AC5: route-matrix validation rejects each of the mandated problems."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.access import (
    AccessPolicy,
    DnsMode,
    DnsPolicy,
    NatDesign,
    RouteEntry,
    RouteMatrix,
    RouteMatrixInvalid,
    validate_route_matrix,
)
from cyberrange.domain import DEFAULT_EPOCH, DomainValidationError, TransportProtocol

from .world import good_matrix, matrix_context

NOW = DEFAULT_EPOCH


def check(matrix: RouteMatrix) -> tuple[str, ...]:
    return validate_route_matrix(matrix, matrix_context(), AccessPolicy(), now=NOW).codes


def entry(**kw: object) -> RouteEntry:
    data: dict[str, object] = {
        "source_prefix": "198.51.100.0/28",
        "destination_prefix": "10.20.5.0/28",
        "protocol": TransportProtocol.TCP,
        "ports": (443,),
        "bandwidth_mbps": 50,
        "rate_limit_pps": 1000,
    }
    data.update(kw)
    return RouteEntry(**data)  # type: ignore[arg-type]


def test_good_matrix_is_accepted() -> None:
    assert check(good_matrix()) == ()


@pytest.mark.parametrize("field", ["source_prefix", "destination_prefix"])
@pytest.mark.parametrize("prefix", ["0.0.0.0/0", "::/0"])
def test_default_route_rejected(field: str, prefix: str) -> None:
    assert "matrix.default_route" in check(good_matrix(entries=(entry(**{field: prefix}),)))


def test_overbroad_prefix_rejected() -> None:
    codes = check(good_matrix(entries=(entry(source_prefix="198.51.100.0/22"),)))
    assert "matrix.overbroad_prefix" in codes
    assert "matrix.overbroad_prefix" in check(
        good_matrix(entries=(entry(source_prefix="10.0.0.0/8"),))
    )


def test_aggregate_of_small_prefixes_is_overbroad() -> None:
    parts = tuple(entry(source_prefix=f"198.51.{n}.0/24") for n in (100, 101))
    assert "matrix.aggregate_overbroad" in check(good_matrix(entries=parts))


def test_unhandled_overlap_rejected_and_nat_handles_it() -> None:
    clash = entry(source_prefix="10.20.9.0/28")
    assert "matrix.overlap_unhandled" in check(good_matrix(entries=(clash,)))
    other_tenant = entry(source_prefix="10.30.9.0/28")
    assert "matrix.overlap_unhandled" in check(good_matrix(entries=(other_tenant,)))
    nat = NatDesign(original="10.20.9.0/28", translated="198.51.100.64/28")
    assert check(good_matrix(entries=(clash,), nat=(nat,))) == ()
    bad_nat = NatDesign(original="10.20.9.0/28", translated="10.20.10.0/28")
    codes = check(good_matrix(entries=(clash,), nat=(bad_nat,)))
    assert {"matrix.nat_invalid", "matrix.overlap_unhandled"} <= set(codes)


def test_destination_must_be_range_space_and_not_other_tenant() -> None:
    assert "matrix.destination_outside_range" in check(
        good_matrix(entries=(entry(destination_prefix="192.0.2.0/28"),))
    )
    assert "matrix.destination_forbidden" in check(
        good_matrix(entries=(entry(destination_prefix="10.30.1.0/28"),))
    )
    assert "matrix.management_prefix" in check(
        good_matrix(entries=(entry(destination_prefix="10.99.0.0/28"),))
    )


def test_missing_expiry_rejected() -> None:
    assert "matrix.expiry_missing" in check(good_matrix(expires_at=None))


def test_expiry_in_past_or_outside_window_rejected() -> None:
    assert "matrix.expiry_in_past" in check(good_matrix(expires_at=NOW - timedelta(minutes=1)))
    late = NOW + timedelta(hours=3, minutes=1)
    assert "matrix.expiry_outside_window" in check(good_matrix(expires_at=late))


def test_missing_stop_authority_rejected() -> None:
    assert "matrix.stop_authority_missing" in check(good_matrix(stop_authority=()))


def test_other_required_content() -> None:
    assert "matrix.protocol_unbounded" in check(
        good_matrix(entries=(entry(protocol=TransportProtocol.ANY, ports=()),))
    )
    assert "matrix.ports_missing" in check(good_matrix(entries=(entry(ports=()),)))
    assert "matrix.bandwidth_missing" in check(good_matrix(entries=(entry(bandwidth_mbps=None),)))
    assert "matrix.rate_limit_missing" in check(good_matrix(entries=(entry(rate_limit_pps=None),)))
    assert check(good_matrix(entries=(entry(bandwidth_mbps=None),), bandwidth_limit_mbps=80)) == ()
    assert "matrix.mtu_invalid" in check(good_matrix(mtu=1000))
    assert "matrix.tenant_mismatch" in check(good_matrix(tenant="tenant-b"))
    assert "matrix.duplicate_entry" in check(good_matrix(entries=(entry(), entry())))


def test_dns_must_be_explicit() -> None:
    with pytest.raises(DomainValidationError):
        DnsPolicy.parse({"mode": "forward"})
    assert DnsPolicy(mode=DnsMode.FORWARD, servers=("10.20.1.53",)).servers


def test_all_findings_reported_together_and_require_raises() -> None:
    bad = good_matrix(
        entries=(entry(source_prefix="0.0.0.0/0"),), expires_at=None, stop_authority=()
    )
    result = validate_route_matrix(bad, matrix_context(), AccessPolicy(), now=NOW)
    assert {
        "matrix.default_route",
        "matrix.expiry_missing",
        "matrix.stop_authority_missing",
    } <= set(result.codes)
    with pytest.raises(RouteMatrixInvalid) as exc:
        result.require()
    assert len(exc.value.details["findings"]) == len(result.findings)


def test_nat_translated_prefix_must_not_be_smaller_than_original() -> None:
    clash = entry(source_prefix="10.20.9.0/24")
    small = NatDesign(original="10.20.9.0/24", translated="198.51.100.64/28")
    codes = check(good_matrix(entries=(clash,), nat=(small,)))
    assert {"matrix.nat_invalid", "matrix.overlap_unhandled"} <= set(codes)
    same = NatDesign(original="10.20.9.0/24", translated="198.51.100.0/24")
    assert check(good_matrix(entries=(clash,), nat=(same,))) == ()
