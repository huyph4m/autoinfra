"""Acceptance 6: diagnostics are deterministic and in a stable sorted order."""

from __future__ import annotations

import random

from cyberrange.topology import Diagnostic, Severity, ValidationReport

from .conftest import base_data, drop_link, node, report_for


def _messy() -> dict:
    data = base_data()
    node(data, "web")["component"] = "mystery"
    node(data, "gen")["ports"][0]["address"] = "10.0.2.10/24"
    node(data, "gen")["ports"].append({"id": "p1"})
    node(data, "seg")["ports"].append({"id": "c"})
    data["links"].append({"id": "l-bypass", "type": "l2_segment", "endpoints": ["gen:p1", "seg:c"]})
    drop_link(data, "l-tap")
    data["links"][3]["plane"] = "lab_data"  # l-tel in band
    data["nodes"].append({"id": "vm1", "type": "vm", "role": "endpoint"})
    return data


def test_same_input_same_report() -> None:
    first = report_for(_messy())
    assert len(first.diagnostics) >= 6
    for _ in range(3):
        assert report_for(_messy()) == first
    assert report_for(_messy()).compute_hash() == first.compute_hash()


def test_listing_order_does_not_change_report() -> None:
    expected = report_for(_messy())
    rng = random.Random(7)
    for _ in range(5):
        data = _messy()
        rng.shuffle(data["nodes"])
        rng.shuffle(data["links"])
        for n in data["nodes"]:
            rng.shuffle(n.get("ports", []))
        assert report_for(data) == expected


def test_diagnostics_sorted_errors_first_then_code() -> None:
    report = report_for(_messy())
    keys = [d.sort_key() for d in report.diagnostics]
    assert keys == sorted(keys)
    severities = [d.severity for d in report.diagnostics]
    assert severities == sorted(severities, key=lambda s: s.rank)
    assert report.diagnostics[-1].severity is Severity.WARNING


def test_report_sorts_and_deduplicates_supplied_diagnostics() -> None:
    a = Diagnostic(code="b_code", severity=Severity.ERROR, message="x", nodes=("n2",))
    b = Diagnostic(code="a_code", severity=Severity.WARNING, message="y")
    c = Diagnostic(code="a_code", severity=Severity.ERROR, message="z", nodes=("n1",))
    report = ValidationReport(diagnostics=(b, a, c, a))
    assert report.diagnostics == (c, a, b)
    assert report.for_node("n1") == (c,)
