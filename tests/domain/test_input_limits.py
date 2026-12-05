"""T38: input limits for YAML/JSON loaders and free-form string values."""

from __future__ import annotations

import copy
import json
import json.scanner
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from cyberrange.domain import (
    DEFAULT_MAX_DOCUMENT_BYTES,
    MAX_FREEFORM_STRING_LENGTH,
    AuditEvent,
    DomainValidationError,
    FixedClock,
    RunManifest,
    SequentialIdFactory,
    Topology,
    load_json,
    load_yaml,
)

SRC = Path(__file__).resolve().parents[2] / "src" / "cyberrange"


def _alias_bomb(levels: int = 10) -> str:
    lines = ["a0: &a0 [1,1,1,1,1,1,1,1]"]
    for i in range(1, levels):
        lines.append(f"a{i}: &a{i} [" + ",".join([f"*a{i - 1}"] * 8) + "]")
    return "\n".join(lines) + "\n"


# ---- criterion 1: anchors and aliases


def test_alias_bomb_rejected_fast() -> None:
    start = time.perf_counter()
    with pytest.raises(DomainValidationError) as err:
        load_yaml(_alias_bomb(10))
    assert time.perf_counter() - start < 1.0
    assert err.value.code == "yaml_alias_forbidden"


@pytest.mark.parametrize(
    "text",
    ["a: &x 1\nb: 2\n", "a: &x [1]\nb: *x\n", "base: &b {k: 1}\nd:\n  <<: *b\n"],
)
def test_anchors_and_aliases_rejected(text: str) -> None:
    with pytest.raises(DomainValidationError) as err:
        load_yaml(text)
    assert err.value.code == "yaml_alias_forbidden"


def test_plain_yaml_with_ampersand_text_still_loads() -> None:
    assert load_yaml("a: 'x &y *z'\nb: R&D\n") == {"a": "x &y *z", "b": "R&D"}


def test_shipped_yaml_has_no_anchors() -> None:
    files = [*SRC.rglob("*.yaml"), *SRC.rglob("*.yml")]
    assert files
    for path in files:
        load_yaml(path.read_text(encoding="utf-8"), max_bytes=10 * DEFAULT_MAX_DOCUMENT_BYTES)


# ---- criterion 2: byte limit before parsing


def test_yaml_size_limit_before_parsing() -> None:
    assert load_yaml("a: 1\n", max_bytes=5) == {"a": 1}
    with pytest.raises(DomainValidationError) as err:
        load_yaml("a: 1\n", max_bytes=4)
    assert err.value.code == "document_too_large" and "4" in str(err.value)
    # not valid YAML at all: the size error wins, proving nothing was parsed
    with pytest.raises(DomainValidationError) as err2:
        load_yaml("{" * 100, max_bytes=10)
    assert err2.value.code == "document_too_large"


def test_json_size_limit_before_parsing() -> None:
    assert load_json('{"a": 1}', max_bytes=8) == {"a": 1}
    with pytest.raises(DomainValidationError) as err:
        load_json(b'{"a": 1}', max_bytes=7)
    assert err.value.code == "document_too_large"
    with pytest.raises(DomainValidationError) as err2:
        load_json("[" * 100, max_bytes=10)
    assert err2.value.code == "document_too_large"


def test_default_limit_is_one_mib_and_counts_bytes() -> None:
    assert DEFAULT_MAX_DOCUMENT_BYTES == 1024 * 1024
    big = "a: " + "x" * DEFAULT_MAX_DOCUMENT_BYTES + "\n"
    with pytest.raises(DomainValidationError):
        load_yaml(big)
    multibyte = '"' + "é" * (DEFAULT_MAX_DOCUMENT_BYTES // 2) + '"'  # 2 bytes each + quotes
    with pytest.raises(DomainValidationError):
        load_json(multibyte)


# ---- criterion 3: free-form value length


LONG = "v" * (MAX_FREEFORM_STRING_LENGTH + 1)
OK = "v" * MAX_FREEFORM_STRING_LENGTH


def _assert_no_echo(exc: Exception) -> None:
    assert "vvvvvvvv" not in str(exc) and "vvvvvvvv" not in repr(exc)


def test_node_config_and_variables_length(topology_data: dict[str, Any]) -> None:
    good = copy.deepcopy(topology_data)
    good["nodes"][0]["config"] = {"banner": OK}
    good["variables"] = {"motd": OK}
    Topology.parse(good)
    for where in ("config", "variables"):
        bad = copy.deepcopy(topology_data)
        if where == "config":
            bad["nodes"][0]["config"] = {"banner": LONG}
        else:
            bad["variables"] = {"motd": LONG}
        with pytest.raises(DomainValidationError) as err:
            Topology.parse(bad)
        _assert_no_echo(err.value)
        assert "value_too_long" in str(err.value.details) or "longer" in str(err.value)


def test_run_parameters_length(
    clock: FixedClock, ids: SequentialIdFactory, make_manifest: Callable[..., RunManifest]
) -> None:
    make_manifest(parameters={"note": OK})
    with pytest.raises(DomainValidationError) as err:
        make_manifest(parameters={"note": LONG})
    _assert_no_echo(err.value)


def test_audit_details_length(clock: FixedClock, ids: SequentialIdFactory) -> None:
    def make(details: dict[str, Any]) -> AuditEvent:
        return AuditEvent.new(
            clock=clock,
            ids=ids,
            actor="svc",
            action="run.start",
            subject_type="run",
            subject_id="run_000001",
            tenant="tenant-a",
            correlation_id="cor_000001",
            details=details,
        )

    make({"note": OK})
    with pytest.raises(DomainValidationError) as err:
        make({"nested": {"items": [LONG]}})
    _assert_no_echo(err.value)


# ---- criterion 4: no direct loading outside the kernel loaders

# Call sites that parse their own trusted/internal data, not user-supplied documents.
# All entries parse data the platform itself produced.
ALLOW_LIST = {
    "domain/common/serialization.py": "the kernel loaders",
    "api/store.py": "reads its own sqlite rows",
    "api/routes/evidence.py": "reads a scorecard the platform wrote",
    "runs/controller.py": "round-trips platform-produced canonical JSON",
}
_DIRECT = re.compile(r"\byaml\.(?:safe_)?load(?:_all)?\s*\(|\bjson\.loads?\s*\(")


def test_no_direct_loading_outside_kernel_loaders() -> None:
    offenders: set[str] = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if _DIRECT.search(path.read_text(encoding="utf-8")):
            offenders.add(rel)
    assert offenders == set(ALLOW_LIST), (
        f"direct yaml/json loading in {sorted(offenders - set(ALLOW_LIST))}; "
        f"stale allow-list entries {sorted(set(ALLOW_LIST) - offenders)}"
    )


# ---- structured errors for hostile-but-small documents


def test_deep_nesting_is_structured(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(DomainValidationError) as err:
        load_json("[" * 100_000)
    assert err.value.code in {"document_too_deep", "json_syntax"}
    balanced_cfg = '{"a":' * 2000 + "1" + "}" * 2000
    balanced_topology = (
        '{"name":"t","tenant":"a","nodes":[{"id":"n1","type":"vm","role":"endpoint","config":'
        + balanced_cfg
        + '}],"links":[]}'
    )
    with pytest.raises(DomainValidationError) as err_balanced:
        Topology.from_json(balanced_topology)
    assert err_balanced.value.code in {"document_too_deep", "validation_error"}

    def _py_loads(s: str | bytes, **kw: Any) -> Any:
        dec = json.JSONDecoder(**kw)
        dec.scan_once = json.scanner.py_make_scanner(dec)  # type: ignore[attr-defined]
        text = s.decode("utf-8") if isinstance(s, bytes) else s
        return dec.decode(text)

    monkeypatch.setattr(json, "loads", _py_loads)
    with pytest.raises(DomainValidationError) as err_rec:
        load_json("[" * 5000 + "]" * 5000)
    assert err_rec.value.code == "document_too_deep"
    with pytest.raises(DomainValidationError) as err2:
        load_yaml("[" * 5000 + "]" * 5000)
    assert err2.value.code in {"document_too_deep", "yaml_syntax"}
    with pytest.raises(DomainValidationError) as err3:
        load_yaml("- " * 3000 + "x")
    assert err3.value.code in {"document_too_deep", "yaml_syntax"}


def test_huge_json_integer_is_structured() -> None:
    with pytest.raises(DomainValidationError) as err:
        load_json("1" * 5001)
    assert err.value.code == "document_invalid"


def test_load_yaml_rejects_bytes() -> None:
    with pytest.raises(DomainValidationError) as err:
        load_yaml(b"a: 1")  # type: ignore[arg-type]
    assert err.value.code == "yaml_invalid_input"
