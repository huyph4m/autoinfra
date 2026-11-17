"""Human-readable graph diff between two topologies or revisions (plan §4.1, §10.1 step 3).

Entities are compared by ID: nodes, ports (``node:port``), links, expected flows, egress
rules and variables are reported as added or removed; their attributes as changed, one
change per attribute path (``image.version``, ``placement.vcpu``, ...). Canvas layout is
not content and is ignored, matching the content hash: two topologies with the same
content hash always have an empty diff.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from cyberrange.domain import DomainModel, JsonData, Text, Topology, canonical_json


class ChangeKind(StrEnum):
    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


class EntityKind(StrEnum):
    TOPOLOGY = "topology"
    NODE = "node"
    PORT = "port"
    LINK = "link"
    FLOW = "flow"
    EGRESS_RULE = "egress_rule"
    VARIABLE = "variable"


_ENTITY_ORDER = list(EntityKind)
_KIND_SYMBOL = {ChangeKind.ADDED: "+", ChangeKind.REMOVED: "-", ChangeKind.CHANGED: "~"}


class Change(DomainModel):
    """One difference. ``field`` is set for attribute changes only."""

    kind: ChangeKind
    entity: EntityKind
    ref: Text
    """Entity ID (``node:port`` for ports; empty for topology-level attributes)."""
    field: Text | None = None
    old: JsonData = None
    new: JsonData = None

    def sort_key(self) -> tuple[int, str, int, str]:
        return (
            _ENTITY_ORDER.index(self.entity),
            self.ref,
            list(ChangeKind).index(self.kind),
            self.field or "",
        )

    def render(self) -> str:
        symbol = _KIND_SYMBOL[self.kind]
        name = f"{self.entity.value} {self.ref}".rstrip()
        if self.kind is ChangeKind.CHANGED:
            return f"{symbol} {name}: {self.field}: {_show(self.old)} -> {_show(self.new)}"
        summary = _summary(self.entity, self.new if self.kind is ChangeKind.ADDED else self.old)
        return f"{symbol} {name}{summary}"


def _show(value: Any) -> str:
    if value is None:
        return "(unset)"
    return canonical_json(value)


def _summary(entity: EntityKind, value: Any) -> str:
    if not isinstance(value, Mapping):
        return f" = {_show(value)}" if value is not None else ""
    if entity is EntityKind.VARIABLE:
        return f" = {_show(value.get('value'))}"
    if entity is EntityKind.NODE:
        return f" ({value.get('type')}, role {value.get('role')}, plane {value.get('plane')})"
    if entity is EntityKind.LINK:
        ends = " <-> ".join(f"{ep['node']}:{ep['port']}" for ep in value.get("endpoints", ()))
        return f" ({value.get('type')}, plane {value.get('plane')}, {ends})"
    if entity is EntityKind.PORT:
        return f" ({value.get('type')})"
    if entity is EntityKind.FLOW:
        return f" ({value.get('source_role')} -> {value.get('target_role')})"
    if entity is EntityKind.EGRESS_RULE:
        return f" ({value.get('protocol')} to {value.get('destination')})"
    return ""


class TopologyDiff(DomainModel):
    """All changes from ``old_hash`` to ``new_hash``, in a stable order."""

    old_hash: str
    new_hash: str
    changes: tuple[Change, ...] = ()

    @property
    def is_empty(self) -> bool:
        return not self.changes

    def of(
        self, *, entity: EntityKind | None = None, kind: ChangeKind | None = None
    ) -> tuple[Change, ...]:
        return tuple(
            c
            for c in self.changes
            if (entity is None or c.entity is entity) and (kind is None or c.kind is kind)
        )

    def summary(self) -> dict[str, int]:
        counts = {kind.value: 0 for kind in ChangeKind}
        for change in self.changes:
            counts[change.kind.value] += 1
        return counts

    def render(self) -> str:
        """Text form, one line per change, with a header line of counts."""
        if self.is_empty:
            return "no changes"
        counts = self.summary()
        header = (
            f"{len(self.changes)} change(s): {counts['added']} added, "
            f"{counts['removed']} removed, {counts['changed']} changed"
        )
        return "\n".join([header, *(c.render() for c in self.changes)])


def _flatten(value: Any, prefix: str, out: dict[str, Any]) -> None:
    if isinstance(value, Mapping) and value:
        for key in sorted(value):
            _flatten(value[key], f"{prefix}.{key}" if prefix else str(key), out)
    else:
        out[prefix] = value


def _attribute_changes(
    entity: EntityKind, ref: str, old: Mapping[str, Any], new: Mapping[str, Any]
) -> list[Change]:
    flat_old: dict[str, Any] = {}
    flat_new: dict[str, Any] = {}
    _flatten(old, "", flat_old)
    _flatten(new, "", flat_new)
    changes = []
    for path in sorted(set(flat_old) | set(flat_new)):
        before, after = _jsonable(flat_old.get(path)), _jsonable(flat_new.get(path))
        # An empty map is "unset": a map going {} -> {k: v} is reported only as the
        # change of ``path.k``, never as a phantom change of ``path`` itself.
        if canonical_json(before) != canonical_json(after):
            changes.append(
                Change(
                    kind=ChangeKind.CHANGED,
                    entity=entity,
                    ref=ref,
                    field=path,
                    old=before,
                    new=after,
                )
            )
    return changes


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping) and not value:
        return None
    return value


def _compare(
    entity: EntityKind,
    old: Mapping[str, Mapping[str, Any]],
    new: Mapping[str, Mapping[str, Any]],
) -> list[Change]:
    changes: list[Change] = []
    for ref in sorted(set(old) | set(new)):
        if ref not in new:
            changes.append(Change(kind=ChangeKind.REMOVED, entity=entity, ref=ref, old=old[ref]))
        elif ref not in old:
            changes.append(Change(kind=ChangeKind.ADDED, entity=entity, ref=ref, new=new[ref]))
        else:
            changes.extend(_attribute_changes(entity, ref, old[ref], new[ref]))
    return changes


def _by_id(items: Any, *, drop: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    return {
        item["id"]: {k: v for k, v in item.items() if k != "id" and k not in drop} for item in items
    }


def _content(topology: Topology) -> dict[str, Any]:
    data = topology.to_data()
    data.pop("layout", None)
    return data


def diff_topologies(old: Topology, new: Topology) -> TopologyDiff:
    """Differences from ``old`` to ``new`` (layout ignored)."""
    a, b = _content(old), _content(new)
    changes: list[Change] = []

    nodes_a = _by_id(a["nodes"], drop=("ports",))
    nodes_b = _by_id(b["nodes"], drop=("ports",))
    changes += _compare(EntityKind.NODE, nodes_a, nodes_b)
    ports_a = {f"{n['id']}:{p['id']}": p for n in a["nodes"] for p in n["ports"]}
    ports_b = {f"{n['id']}:{p['id']}": p for n in b["nodes"] for p in n["ports"]}
    # Ports of an added or removed node are part of that node's change.
    for ref in list(ports_a):
        if ref.split(":", 1)[0] not in nodes_b:
            ports_a.pop(ref)
    for ref in list(ports_b):
        if ref.split(":", 1)[0] not in nodes_a:
            ports_b.pop(ref)
    strip = lambda ports: {r: {k: v for k, v in p.items() if k != "id"} for r, p in ports.items()}  # noqa: E731
    changes += _compare(EntityKind.PORT, strip(ports_a), strip(ports_b))
    changes += _compare(EntityKind.LINK, _by_id(a["links"]), _by_id(b["links"]))
    changes += _compare(EntityKind.FLOW, _by_id(a["expected_flows"]), _by_id(b["expected_flows"]))
    changes += _compare(
        EntityKind.EGRESS_RULE, _by_id(a["egress"]["allow"]), _by_id(b["egress"]["allow"])
    )
    changes += _compare(
        EntityKind.VARIABLE,
        {k: {"value": v} for k, v in a["variables"].items()},
        {k: {"value": v} for k, v in b["variables"].items()},
    )
    skip = {"nodes", "links", "expected_flows", "variables"}
    top_a = {k: v for k, v in a.items() if k not in skip}
    top_b = {k: v for k, v in b.items() if k not in skip}
    top_a["egress"] = {k: v for k, v in a["egress"].items() if k != "allow"}
    top_b["egress"] = {k: v for k, v in b["egress"].items() if k != "allow"}
    changes += _attribute_changes(EntityKind.TOPOLOGY, "", top_a, top_b)
    return TopologyDiff(
        old_hash=old.compute_hash(),
        new_hash=new.compute_hash(),
        changes=tuple(sorted(changes, key=Change.sort_key)),
    )
