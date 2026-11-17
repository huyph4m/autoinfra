"""Review round 1, findings 3-5 and nits: broad prefixes, bare compute, diff, audit."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    ConflictError,
    DomainValidationError,
    InvariantViolationError,
    NotFoundError,
    RecordingAuditSink,
    Topology,
)
from cyberrange.topology import (
    DEFAULT_MIN_PREFIXLEN,
    DIAGNOSTIC_CODES,
    RevisionService,
    RevisionStatus,
    RevisionStore,
    Severity,
    SqliteRevisionStore,
    TopologyValidator,
    diff_topologies,
    validate_topology,
)

from .conftest import APPROVALS, base_data, node, report_for


def _enclave(egress: list[str], routes: list[str]) -> dict[str, Any]:
    data = base_data()
    data["nodes"] += [
        {
            "id": "vendor",
            "type": "external_enclave",
            "role": "external_enclave",
            "ports": [{"id": "t0", "type": "tunnel"}],
        },
        {
            "id": "vpn",
            "type": "access_gateway",
            "role": "access_gateway",
            "ports": [{"id": "t0", "type": "tunnel"}],
        },
    ]
    data["links"].append(
        {
            "id": "l-s2s",
            "type": "encrypted_site_to_site",
            "endpoints": ["vpn:t0", "vendor:t0"],
            "routes": [{"destination": r} for r in routes],
        }
    )
    data["egress"] = {
        "allow": [
            {
                "id": f"r{i}",
                "destination": dest,
                "protocol": "tcp",
                "source_node": "vpn",
                "justification": "vendor",
            }
            for i, dest in enumerate(egress)
        ]
    }
    return data


OK = "198.51.100.0/24"


@pytest.mark.parametrize(
    "egress",
    [
        ["0.0.0.0/0"],
        ["0.0.0.0/1"],
        ["0.0.0.0/1", "128.0.0.0/1"],
        ["::/1"],
        ["::/0"],
        ["10.0.0.0/7"],
        ["2001:db8::/31"],
        # 256 x /8 aggregate to the default route
        [f"{i}.0.0.0/8" for i in range(256)],
    ],
)
def test_broad_egress_allowances_rejected(egress: list[str]) -> None:
    report = report_for(_enclave(egress, [OK]))
    assert report.codes == ("egress_too_broad",), report.render()


def test_borderline_prefixes_accepted() -> None:
    data = _enclave(["10.0.0.0/8", "2001:db8::/32", "12.0.0.0/8"], ["10.0.0.0/8"])
    assert report_for(data).diagnostics == ()


@pytest.mark.parametrize(
    ("routes", "code"),
    [
        (["0.0.0.0/0"], "default_route_forbidden"),
        (["0.0.0.0/1", "128.0.0.0/1"], "default_route_forbidden"),
        (["::/0"], "default_route_forbidden"),
        (["0.0.0.0/1"], "route_too_broad"),
        (["::/1"], "route_too_broad"),
        (["64.0.0.0/7"], "route_too_broad"),
    ],
)
def test_broad_site_to_site_routes_rejected(routes: list[str], code: str) -> None:
    report = report_for(_enclave([OK], routes))
    assert report.codes == (code,), report.render()
    assert report.with_code(code)[0].links == ("l-s2s",)


def test_split_default_across_two_access_links_rejected() -> None:
    data = _enclave([OK], ["0.0.0.0/1"])
    node(data, "vpn")["ports"].append({"id": "a", "type": "access"})
    data["nodes"].append(
        {
            "id": "jh",
            "type": "jump_host",
            "role": "jump_host",
            "ports": [{"id": "a", "type": "access"}],
        }
    )
    data["links"].append(
        {
            "id": "l-acc",
            "type": "routed",
            "plane": "access",
            "endpoints": ["vpn:a", "jh:a"],
            "routes": [{"destination": "128.0.0.0/1"}],
        }
    )
    (diag,) = report_for(data).with_code("default_route_forbidden")
    assert diag.links == ("l-acc", "l-s2s")


def test_minimum_prefix_is_configurable_but_never_below_2() -> None:
    assert dict(DEFAULT_MIN_PREFIXLEN) == {4: 8, 6: 32}
    data = _enclave(["10.0.0.0/8"], [OK])
    strict = {4: 16, 6: 48}
    assert validate_topology(Topology.parse(data), APPROVALS, min_prefixlen=strict).codes == (
        "egress_too_broad",
    )
    assert TopologyValidator(APPROVALS, min_prefixlen=strict).validate_data(data).has_errors
    for bad in ({4: 1, 6: 32}, {4: 8}, {4: 8, 6: 129}, {4: True, 6: 32}):
        with pytest.raises(DomainValidationError) as exc:
            validate_topology(Topology.parse(data), APPROVALS, min_prefixlen=bad)
        assert exc.value.code == "invalid_min_prefixlen"


# ----------------------------------------------------------- bare compute


@pytest.mark.parametrize("node_type", ["vm", "container"])
def test_bare_compute_node_is_an_error(node_type: str) -> None:
    assert DIAGNOSTIC_CODES["image_unspecified"][0] is Severity.ERROR
    data = base_data()
    data["nodes"].append({"id": "box", "type": node_type, "role": "endpoint"})
    report = report_for(data)
    assert report.codes == ("image_unspecified",)
    assert report.has_errors


# ------------------------------------------------------------------- diff


@pytest.mark.parametrize(
    ("path", "value", "field"),
    [
        (("web", "config"), {"workers": 4}, "config.workers"),
        (("web", "placement"), {"labels": {"rack": "r1"}}, "placement.labels.rack"),
        (
            ("web", "provider_binding"),
            {"provider": "mock", "hints": {"folder": "f1"}},
            None,
        ),
    ],
)
def test_map_going_empty_to_non_empty_has_no_phantom_change(
    path: tuple[str, str], value: dict[str, Any], field: str | None
) -> None:
    new = base_data()
    node(new, path[0])[path[1]] = value
    for old_data, new_data in ((base_data(), new), (new, base_data())):
        diff = diff_topologies(Topology.parse(old_data), Topology.parse(new_data))
        fields = [c.field for c in diff.changes]
        assert "(unset) -> (unset)" not in diff.render()
        if field is not None:
            assert fields == [field]
    # hints going from empty to set inside an existing binding
    old = base_data()
    node(old, "web")["provider_binding"] = {"provider": "mock"}
    new = base_data()
    node(new, "web")["provider_binding"] = {"provider": "mock", "hints": {"folder": "f1"}}
    diff = diff_topologies(Topology.parse(old), Topology.parse(new))
    assert [c.field for c in diff.changes] == ["provider_binding.hints.folder"]


# ------------------------------------------------------------ audit / store


def _t(**changes: object) -> Topology:
    data = base_data()
    data.update(changes)
    return Topology.parse(data)


def test_refusals_are_audited(
    service_factory: Callable[..., RevisionService], audit: RecordingAuditSink
) -> None:
    service = service_factory()
    with pytest.raises(NotFoundError):
        service.submit(_t(), actor="a", topology_id="top_404")
    first = service.submit(_t(), actor="a")
    with pytest.raises(ConflictError):
        service.submit(_t(tenant="tenant-b"), actor="a", topology_id=first.topology_id)
    with pytest.raises(ConflictError):
        service.submit(_t(tenant="tenant-b"), actor="a", parent_revision_id=first.id)
    with pytest.raises(ConflictError):
        service.update_draft(first.id, _t(tenant="tenant-b"), actor="a")
    service.approve(first.id, actor="b")
    with pytest.raises(ConflictError):
        service.reject(first.id, actor="b")
    failures = [
        (e.action, e.details["reason"]) for e in audit.events if e.outcome.value == "failure"
    ]
    assert failures == [
        ("topology.submit", "topology_not_found"),
        ("topology.submit", "tenant_mismatch"),
        ("topology.submit", "tenant_mismatch"),
        ("topology.update", "tenant_mismatch"),
        ("topology.reject", "revision_not_draft"),
    ]


def test_store_add_accepts_only_drafts(
    service_factory: Callable[..., RevisionService],
    store_factory: Callable[[], RevisionStore],
) -> None:
    service = service_factory()
    approved = service.approve(service.submit(_t(), actor="a").id, actor="b")
    fresh = approved.evolve(id="rev_999999", topology_id="top_999999")
    with pytest.raises(ConflictError) as exc:
        store_factory().add(fresh)
    assert exc.value.code == "revision_not_draft"
    with pytest.raises(NotFoundError):
        store_factory().get("rev_999999")
    assert fresh.status is RevisionStatus.APPROVED


def test_sqlite_columns_cross_checked_against_document(tmp_path: Path, clock, ids) -> None:  # type: ignore[no-untyped-def]
    path = tmp_path / "rev.db"
    store = SqliteRevisionStore(path)
    service = RevisionService(
        store=store, approvals=APPROVALS, clock=clock, ids=ids, audit=RecordingAuditSink()
    )
    draft = service.submit(_t(), actor="a")
    raw = sqlite3.connect(path)
    raw.execute("UPDATE topology_revisions SET tenant = 'tenant-z' WHERE id = ?", (draft.id,))
    raw.commit()
    raw.close()
    for read in (lambda: store.get(draft.id), lambda: store.list(tenant="tenant-z")):
        with pytest.raises(InvariantViolationError) as exc:
            read()
        assert exc.value.code == "revision_corrupt"
    store.close()
