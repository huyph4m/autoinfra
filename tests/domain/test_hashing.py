"""Acceptance 1: canonical_hash is key-order independent and sensitive to any value change."""

from __future__ import annotations

import copy
import ipaddress
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum, StrEnum
from typing import Any

import pytest

from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    FrozenMap,
    Plane,
    Topology,
    canonical_hash,
    canonical_json,
    derive_key,
    hash_bytes,
    is_content_hash,
)

NESTED: dict[str, Any] = {
    "name": "range-1",
    "count": 3,
    "ratio": 0.25,
    "enabled": True,
    "missing": None,
    "tags": ["b", "a"],
    "nested": {"x": 1, "y": {"deep": [1, {"k": "v"}]}, "z": False},
}


def _reversed_keys(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _reversed_keys(value[k]) for k in reversed(list(value))}
    if isinstance(value, list):
        return [_reversed_keys(v) for v in value]
    return value


def _leaf_paths(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    if isinstance(value, dict):
        return [p for k, v in value.items() for p in _leaf_paths(v, (*path, k))]
    if isinstance(value, list):
        return [p for i, v in enumerate(value) for p in _leaf_paths(v, (*path, i))]
    return [path]


def _set(data: Any, path: tuple[Any, ...], new: Any) -> Any:
    out = copy.deepcopy(data)
    target = out
    for part in path[:-1]:
        target = target[part]
    target[path[-1]] = new
    return out


def _changed(value: Any) -> Any:
    if value is None:
        return 0
    if isinstance(value, bool):
        return not value
    if isinstance(value, int | float):
        return value + 1
    return f"{value}-changed"


def test_key_order_does_not_change_hash() -> None:
    reordered = _reversed_keys(NESTED)
    assert list(reordered) != list(NESTED)
    assert canonical_hash(reordered) == canonical_hash(NESTED)
    assert canonical_json(reordered) == canonical_json(NESTED)


@pytest.mark.parametrize("path", _leaf_paths(NESTED), ids=lambda p: ".".join(map(str, p)))
def test_any_leaf_value_change_changes_hash(path: tuple[Any, ...]) -> None:
    original = copy.deepcopy(NESTED)
    target: Any = original
    for part in path:
        target = target[part]
    assert canonical_hash(_set(NESTED, path, _changed(target))) != canonical_hash(NESTED)


@pytest.mark.parametrize(
    "a,b",
    [
        ({"a": 1}, {"a": 1, "b": None}),  # added key
        ({"a": 1}, {"b": 1}),  # renamed key
        ([1, 2], [2, 1]),  # list order is significant
        ({"a": True}, {"a": 1}),  # bool vs int
        ({"a": "1"}, {"a": 1}),  # str vs int
        ({"a": None}, {"a": "null"}),
    ],
)
def test_structural_differences_change_hash(a: Any, b: Any) -> None:
    assert canonical_hash(a) != canonical_hash(b)


@pytest.mark.parametrize(
    "a,b",
    [
        (1, 1.0),
        (0, -0.0),
        (-3, -3.0),
        ({"scale": 2}, {"scale": 2.0}),
        ([1, 2.0], [1.0, 2]),
        (2**53 - 1, float(2**53 - 1)),
    ],
)
def test_integral_floats_hash_like_ints(a: Any, b: Any) -> None:
    """A TypeScript client serialises 2.0 as 2; hashes must not depend on that."""
    assert canonical_hash(a) == canonical_hash(b)
    assert canonical_hash(1.5) != canonical_hash(1) and canonical_hash(True) != canonical_hash(1)


@pytest.mark.parametrize(
    "value,text",
    [
        (1.5, "1.5"),
        (0.1, "0.1"),
        (-2.5e-10, "-2.5e-10"),
        (1e-7, "1e-7"),
        (1e-6, "0.000001"),
        (0.000001234, "0.000001234"),
        (123456789012.5, "123456789012.5"),
        (2.0**60, "1152921504606847000"),
        (1e21, "1e+21"),
        (1.2345e21, "1.2345e+21"),
        (5e-324, "5e-324"),
        (1.7976931348623157e308, "1.7976931348623157e+308"),
    ],
)
def test_floats_use_ecmascript_number_form(value: float, text: str) -> None:
    """Expected strings are what JavaScript's String(value) / JSON.stringify produce."""
    assert canonical_json(value) == text
    assert canonical_json({"v": value}) == f'{{"v":{text}}}'


class Zone(Enum):
    LAB = "lab_data"


def test_enum_and_string_key_collision_is_rejected() -> None:
    # A plain (non-str) Enum key and its value string are distinct dict keys that would
    # normalise to the same JSON key; one entry must not silently win.
    with pytest.raises(DomainValidationError) as info:
        canonical_hash({Zone.LAB: 1, "lab_data": 2})
    assert info.value.code == "not_canonicalizable"


def test_canonical_json_escapes_like_json_stringify() -> None:
    assert canonical_json({"s": 'a"b\\c\n\u0001é'}) == '{"s":"a\\"b\\\\c\\n\\u0001é"}'


def test_hash_format() -> None:
    digest = canonical_hash(NESTED)
    assert digest.startswith("sha256:") and len(digest) == len("sha256:") + 64
    assert is_content_hash(digest)
    assert not is_content_hash("md5:abc")
    assert hash_bytes(b"") == (
        "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    )


def test_canonical_json_is_compact_sorted_utf8() -> None:
    assert canonical_json({"b": 1, "a": "é"}) == '{"a":"é","b":1}'


def test_sets_are_order_independent() -> None:
    assert canonical_hash({"s": {"x", "y", "z"}}) == canonical_hash({"s": frozenset("zyx")})


def test_datetimes_normalise_to_utc() -> None:
    utc = datetime(2026, 5, 1, 8, 0, tzinfo=UTC)
    plus2 = datetime(2026, 5, 1, 10, 0, tzinfo=timezone(timedelta(hours=2)))
    assert canonical_hash({"t": utc}) == canonical_hash({"t": plus2})
    assert canonical_hash({"t": utc}) != canonical_hash({"t": utc + timedelta(microseconds=1)})


def test_misc_types() -> None:
    assert canonical_json({"p": Plane.LAB_DATA}) == '{"p":"lab_data"}'
    assert canonical_json(ipaddress.ip_network("10.0.0.0/8")) == '"10.0.0.0/8"'
    assert canonical_json(Decimal("1.50")) == '"1.50"'
    assert canonical_json(timedelta(seconds=90)) == "90"


class Color(StrEnum):
    RED = "red"


@pytest.mark.parametrize(
    "bad",
    [
        {"t": datetime(2026, 1, 1)},  # naive datetime is ambiguous
        {"f": float("nan")},
        {"f": float("inf")},
        {1: "int key"},
        {"o": object()},
        {"b": b"bytes"},
    ],
)
def test_ambiguous_or_unsupported_values_are_rejected(bad: Any) -> None:
    with pytest.raises(DomainValidationError):
        canonical_hash(bad)


def test_enum_keys_are_their_values() -> None:
    assert canonical_hash({Color.RED: 1}) == canonical_hash({"red": 1})


class Inner(DomainModel):
    value: int


class Outer(DomainModel):
    name: str
    inner: Inner
    extra: FrozenMap[str, int] = {}  # noqa: RUF012


class WithExcluded(DomainModel):
    hash_exclude = frozenset({"note"})
    value: int
    note: str = ""


def test_models_hash_like_their_field_mapping() -> None:
    model = Outer(name="x", inner=Inner(value=1), extra={"b": 2, "a": 1})
    as_dict = {"name": "x", "inner": {"value": 1}, "extra": {"a": 1, "b": 2}}
    assert canonical_hash(model) == canonical_hash(as_dict) == model.compute_hash()
    assert model.to_canonical_json() == canonical_json(as_dict)
    assert Outer(name="x", inner=Inner(value=2)).compute_hash() != model.compute_hash()


def test_model_construction_order_irrelevant() -> None:
    a = Outer.parse({"name": "x", "inner": {"value": 1}, "extra": {"a": 1, "b": 2}})
    b = Outer.parse({"extra": {"b": 2, "a": 1}, "inner": {"value": 1}, "name": "x"})
    assert a.compute_hash() == b.compute_hash()


def test_hash_exclude_and_explicit_exclude() -> None:
    assert WithExcluded(value=1, note="a").compute_hash() == WithExcluded(value=1).compute_hash()
    assert WithExcluded(value=1).compute_hash() != WithExcluded(value=2).compute_hash()
    assert canonical_hash({"a": 1, "sig": "x"}, exclude=["sig"]) == canonical_hash({"a": 1})


def test_topology_hash_is_layout_independent(topology_data: dict[str, Any]) -> None:
    topo = Topology.parse(topology_data)
    moved = Topology.parse(
        {
            **topology_data,
            "layout": {
                "nodes": {"gen": {"x": 999, "y": 1, "extra": {"pinned": True}}},
                "notes": [{"id": "z", "text": "hi", "x": 0, "y": 0}],
                "view": {"zoom": 1.5},
            },
        }
    )
    assert topo.compute_hash() == moved.compute_hash() == canonical_hash(topo)
    assert topo != moved


def test_derive_key_is_deterministic() -> None:
    k1 = derive_key("plan-step", "sha256:" + "a" * 64, {"b": 1, "a": 2})
    k2 = derive_key("plan-step", "sha256:" + "a" * 64, {"a": 2, "b": 1})
    assert k1 == k2 and k1.startswith("plan-step:") and len(k1) == len("plan-step:") + 32
    assert derive_key("plan-step", "x") != derive_key("plan-step", "y")
    assert derive_key("a", "x") != derive_key("b", "x")
    with pytest.raises(DomainValidationError):
        derive_key("Bad Namespace", "x")
