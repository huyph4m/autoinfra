"""The designer consumes the real T43/T47/T51 contracts and nothing else (T17 + T54).

Static checks over the frontend sources: every request path in the designer API client exists in
``docs/openapi.json`` with that method, the compatibility rules the canvas applies at drag time
are the server's, and the designer registers ``/designer`` and ``/designer/:scenarioId`` routes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from cyberrange.domain import LinkType, NodeType, Plane, PortType
from cyberrange.topology import compat

ROOT = Path(__file__).resolve().parents[2]
DESIGNER_SRC = ROOT / "frontend" / "src" / "features" / "designer"
CLIENT = DESIGNER_SRC / "api" / "client.ts"
REGISTER = DESIGNER_SRC / "register.ts"
RULES = DESIGNER_SRC / "model" / "compat-rules.json"
OPENAPI = ROOT / "docs" / "openapi.json"
FRONTEND_SRC = ROOT / "frontend" / "src"

REQUEST = re.compile(
    r"request<[^;]*?>\(\s*'(GET|POST|PUT|PATCH|DELETE)',\s*([`'])(.+?)\2",
    re.S,
)


def _client_calls() -> set[tuple[str, str]]:
    calls: set[tuple[str, str]] = set()
    for method, _quote, path in REQUEST.findall(CLIENT.read_text()):
        calls.add((method.lower(), re.sub(r"\$\{[^}]+\}", "{}", path)))
    return calls


def _api_operations() -> set[tuple[str, str]]:
    spec = json.loads(OPENAPI.read_text())
    ops: set[tuple[str, str]] = set()
    for path, methods in spec["paths"].items():
        assert path.startswith("/api/v1")
        generic = re.sub(r"\{[^}]+\}", "{}", path.removeprefix("/api/v1"))
        for method in methods:
            ops.add((method, generic))
    return ops


def test_client_only_calls_documented_endpoints() -> None:
    calls = _client_calls()
    assert len(calls) >= 16, "the request pattern no longer matches the client"
    unknown = calls - _api_operations()
    assert not unknown, f"the designer calls endpoints that are not in docs/openapi.json: {unknown}"


def test_client_covers_the_endpoints_the_spec_needs() -> None:
    needed = {
        ("get", "/definitions/palette"),
        ("get", "/definitions"),
        ("get", "/definitions/{}"),
        ("get", "/templates"),
        ("post", "/templates/{}/preview"),
        ("post", "/templates/{}/scenarios"),
        ("get", "/scenarios"),
        ("post", "/scenarios"),
        ("post", "/scenarios/import"),
        ("get", "/scenarios/{}"),
        ("patch", "/scenarios/{}"),
        ("put", "/scenarios/{}/draft"),
        ("put", "/scenarios/{}/layout"),
        ("get", "/scenarios/{}/diagnostics"),
        ("post", "/scenarios/{}/submit"),
        ("post", "/scenarios/{}/withdraw"),
        ("post", "/scenarios/{}/approve"),
        ("post", "/scenarios/{}/reject"),
        ("get", "/scenarios/{}/revisions"),
        ("get", "/scenarios/{}/diff"),
        ("get", "/scenarios/{}/export"),
        ("post", "/topologies/validate"),
    }
    assert needed <= _client_calls()


def test_designer_registers_shell_and_scenario_deep_link_routes() -> None:
    text = REGISTER.read_text()
    assert "defineFeature(" in text
    assert "path: '/designer'" in text
    assert "path: '/designer/:scenarioId'" in text
    assert "path: '/designer/revision/:revisionId'" in text


def test_frontend_makes_no_external_requests_by_construction() -> None:
    offenders: list[str] = []
    for path in FRONTEND_SRC.rglob("*"):
        if "__tests__" in path.parts or path.name.endswith(".test.ts"):
            continue
        if path.suffix not in {".ts", ".vue", ".css", ".html"}:
            continue
        text = path.read_text()
        for match in re.finditer(r"""(?:https?:)?//[A-Za-z0-9.-]+\.[a-z]{2,}""", text):
            token = match.group(0)
            context = text[max(0, match.start() - 12) : match.start()]
            if (
                "w3.org" in token
                or ".invalid" in token
                or "xmlns" in context
                or "reference" in context
            ):
                continue
            offenders.append(f"{path.relative_to(ROOT)}: {token}")
    assert not offenders, offenders
    index = (ROOT / "frontend" / "index.html").read_text()
    assert "http://" not in index and "https://" not in index


def test_compat_rules_in_sync_with_the_server_tables() -> None:
    rules = json.loads(RULES.read_text())
    assert {k: sorted(v) for k, v in rules["link_port_types"].items()} == {
        lt.value: sorted(p.value for p in ports) for lt, ports in compat.LINK_PORT_TYPES.items()
    }
    assert {k: sorted(v) for k, v in rules["port_planes"].items()} == {
        pt.value: sorted(p.value for p in planes) for pt, planes in compat.PORT_PLANES.items()
    }
    assert sorted(rules["evidence_port_types"]) == sorted(
        p.value for p in compat.EVIDENCE_PORT_TYPES
    )


def test_default_planes_in_sync_with_the_domain() -> None:
    from cyberrange.domain.topology import DEFAULT_LINK_PLANE, DEFAULT_NODE_PLANE

    rules = json.loads(RULES.read_text())
    assert rules["default_link_plane"] == {k.value: v.value for k, v in DEFAULT_LINK_PLANE.items()}
    assert rules["default_node_plane"] == {k.value: v.value for k, v in DEFAULT_NODE_PLANE.items()}


def _listed(name: str) -> list[str]:
    source = (DESIGNER_SRC / "model" / "types.ts").read_text()
    block = re.search(rf"export const {name} = \[(.*?)\] as const", source, re.S)
    assert block, f"{name} is not exported by frontend/src/features/designer/model/types.ts"
    return re.findall(r"'([a-z0-9_]+)'", block.group(1))


def test_frontend_vocabularies_match_the_domain_enums() -> None:
    listed = _listed

    assert sorted(listed("PORT_TYPES")) == sorted(p.value for p in PortType)
    assert sorted(listed("LINK_TYPES")) == sorted(lt.value for lt in LinkType)
    assert sorted(listed("PLANES")) == sorted(p.value for p in Plane)
    roles = sorted(listed("NODE_ROLES"))
    from cyberrange.domain import NodeRole

    assert roles == sorted(r.value for r in NodeRole)


def test_icon_set_covers_every_node_type() -> None:
    icons = (DESIGNER_SRC / "components" / "Icon.vue").read_text()
    missing = [t.value for t in NodeType if f"{t.value}:" not in icons]
    assert not missing, f"no icon for node types: {missing}"


@pytest.mark.parametrize("name", ["compat-rules.json"])
def test_rules_file_is_valid_json(name: str) -> None:
    assert isinstance(json.loads((DESIGNER_SRC / "model" / name).read_text()), dict)


def test_the_frontend_lists_every_monitor_kind_including_evidence_store() -> None:
    """Moved here from tests/runs (T35 drift guard): a kind the run controller can emit that
    the designer does not list would render as unknown on the run monitor."""
    from cyberrange.runs import MonitorKind

    listed = _listed("MONITOR_KINDS")
    assert "evidence_store" in listed
    assert sorted(listed) == sorted(k.value for k in MonitorKind)


def test_the_frontend_lists_every_monitor_behaviour() -> None:
    from cyberrange.runs import Behaviour

    assert sorted(_listed("MONITOR_BEHAVIOURS")) == sorted(b.value for b in Behaviour)
