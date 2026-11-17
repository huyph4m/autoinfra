"""Acceptance 5: graph diff between topologies and revisions."""

from __future__ import annotations

from collections.abc import Callable

from cyberrange.domain import Topology
from cyberrange.topology import ChangeKind, EntityKind, RevisionService, diff_topologies

from .conftest import base_data, drop_link, node


def _t(data: dict) -> Topology:
    return Topology.parse(data)


def test_diff_against_itself_is_empty() -> None:
    topo = _t(base_data())
    diff = diff_topologies(topo, topo)
    assert diff.is_empty
    assert diff.render() == "no changes"
    assert diff.old_hash == diff.new_hash


def test_layout_only_change_is_not_a_diff() -> None:
    data = base_data()
    data["layout"] = {"nodes": {"web": {"x": 1, "y": 2}}}
    assert diff_topologies(_t(base_data()), _t(data)).is_empty


def test_reports_node_link_port_and_attribute_changes_precisely() -> None:
    old = base_data()
    new = base_data()
    new["nodes"].append(
        {"id": "db", "type": "database", "role": "database", "ports": [{"id": "e0"}]}
    )
    new["nodes"] = [n for n in new["nodes"] if n["id"] != "collector"]
    drop_link(new, "l-tel")
    node(new, "ips")["ports"] = [p for p in node(new, "ips")["ports"] if p["id"] != "tel"]
    node(new, "ips")["image"]["version"] = "9.2"
    node(new, "web")["ports"].append({"id": "eth1", "type": "management"})
    node(new, "web")["ports"][0]["address"] = "10.0.2.11/24"
    new["links"][2]["bandwidth_mbps"] = 1000
    new["variables"] = {"cohort_size": 4}
    new["expected_flows"][0]["ports"] = [443, 8443]

    diff = diff_topologies(_t(old), _t(new))
    got = {(c.kind, c.entity, c.ref, c.field) for c in diff.changes}
    assert got == {
        (ChangeKind.ADDED, EntityKind.NODE, "db", None),
        (ChangeKind.REMOVED, EntityKind.NODE, "collector", None),
        (ChangeKind.CHANGED, EntityKind.NODE, "ips", "image.version"),
        (ChangeKind.REMOVED, EntityKind.PORT, "ips:tel", None),
        (ChangeKind.ADDED, EntityKind.PORT, "web:eth1", None),
        (ChangeKind.CHANGED, EntityKind.PORT, "web:eth0", "address"),
        (ChangeKind.REMOVED, EntityKind.LINK, "l-tel", None),
        (ChangeKind.CHANGED, EntityKind.LINK, "l-seg-web", "bandwidth_mbps"),
        (ChangeKind.ADDED, EntityKind.VARIABLE, "cohort_size", None),
        (ChangeKind.CHANGED, EntityKind.FLOW, "biz", "ports"),
    }
    (version,) = diff.of(entity=EntityKind.NODE, kind=ChangeKind.CHANGED)
    assert (version.old, version.new) == ("9.1", "9.2")
    (bw,) = diff.of(entity=EntityKind.LINK, kind=ChangeKind.CHANGED)
    assert (bw.old, bw.new) == (None, 1000)
    assert diff.summary() == {"added": 3, "removed": 3, "changed": 4}

    text = diff.render()
    assert text.splitlines()[0] == "10 change(s): 3 added, 3 removed, 4 changed"
    assert "+ node db (database, role database, plane lab_data)" in text
    assert "- node collector (collector, role collector, plane evidence)" in text
    assert '~ node ips: image.version: "9.1" -> "9.2"' in text
    assert "- link l-tel (routed, plane evidence, ips:tel <-> collector:t0)" in text
    assert "~ link l-seg-web: bandwidth_mbps: (unset) -> 1000" in text
    assert "+ port web:eth1 (management)" in text
    assert "+ variable cohort_size = 4" in text
    assert "~ flow biz: ports: [443] -> [443,8443]" in text


def test_topology_level_and_egress_changes() -> None:
    new = base_data()
    new["name"] = "Renamed"
    new["egress"] = {
        "allow": [
            {
                "id": "ntp",
                "destination": "192.0.2.1/32",
                "protocol": "udp",
                "justification": "time",
            }
        ]
    }
    diff = diff_topologies(_t(base_data()), _t(new))
    assert [(c.kind, c.entity, c.ref, c.field) for c in diff.changes] == [
        (ChangeKind.CHANGED, EntityKind.TOPOLOGY, "", "name"),
        (ChangeKind.ADDED, EntityKind.EGRESS_RULE, "ntp", None),
    ]
    assert "+ egress_rule ntp (udp to 192.0.2.1/32)" in diff.render()


def test_diff_is_order_independent_and_reversible() -> None:
    new = base_data()
    node(new, "ips")["image"]["version"] = "9.2"
    shuffled = base_data()
    shuffled["nodes"].reverse()
    forward = diff_topologies(_t(shuffled), _t(new))
    assert forward == diff_topologies(_t(base_data()), _t(new))
    (back,) = diff_topologies(_t(new), _t(base_data())).changes
    assert (back.old, back.new) == ("9.2", "9.1")


def test_service_diffs_revisions(service_factory: Callable[..., RevisionService]) -> None:
    service = service_factory()
    a = service.submit(_t(base_data()), actor="x")
    data = base_data()
    data["description"] = "v2"
    b = service.submit(_t(data), actor="x", topology_id=a.topology_id)
    assert service.diff(a.id, a.id).is_empty
    (change,) = service.diff(a.id, b.id).changes
    assert change.field == "description"
