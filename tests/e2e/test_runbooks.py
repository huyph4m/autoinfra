"""Runbook snippets are exercised (T18 acceptance 5): every ``cyberrange`` command in
``docs/runbooks`` runs in dry-run conditions and exits as the runbook says; every ``curl`` call
names a method and path that exist in ``docs/openapi.json``.

Dry-run conditions: ``scenario run`` and ``compile`` use the simulation clock on the in-repo
mock site, ``health`` and ``reconcile`` are given a fresh empty deployment, ``serve`` has
``uvicorn.run`` replaced, and nothing contacts a network or real infrastructure.
"""

from __future__ import annotations

import io
import json
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api import Services, Settings, build_services
from cyberrange.cli import main
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory

from .harness import BIG_QUOTA, TENANT

ROOT = Path(__file__).resolve().parents[2]
RUNBOOKS = ROOT / "docs" / "runbooks"
OPENAPI = json.loads((ROOT / "docs" / "openapi.json").read_text(encoding="utf-8"))
FENCE = re.compile(r"^```bash\n(.*?)^```", re.S | re.M)
EXPECT = re.compile(r"#\s*expect-exit:\s*(\d+)\s*$")


@dataclass(frozen=True)
class Snippet:
    file: str
    line: str
    expect_exit: int


def runbook_files() -> list[Path]:
    return sorted(RUNBOOKS.glob("*.md"))


def logical_lines(block: str) -> Iterator[str]:
    """Shell lines with backslash continuations joined; comments and blanks dropped."""
    pending = ""
    for raw in block.splitlines():
        line = raw.rstrip()
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        line = (pending + line).strip()
        pending = ""
        if line and not line.startswith("#"):
            yield line


def snippets(prefix: str) -> list[Snippet]:
    out = []
    for path in runbook_files():
        for block in FENCE.findall(path.read_text(encoding="utf-8")):
            for line in logical_lines(block):
                if line.split()[0] == prefix:
                    match = EXPECT.search(line)
                    expected = int(match.group(1)) if match else 0
                    out.append(Snippet(path.name, EXPECT.sub("", line).rstrip(), expected))
    return out


def test_the_runbooks_exist_and_have_commands() -> None:
    names = {p.name for p in runbook_files()}
    assert {
        "README.md",
        "daily-health-check.md",
        "pre-event-readiness.md",
        "emergency-response.md",
        "closeout.md",
        "live-vcenter-smoke.md",
    } <= names
    assert len(snippets("cyberrange")) >= 12 and len(snippets("curl")) >= 20
    covered = {s.line.split()[1] for s in snippets("cyberrange")}
    assert {"validate", "diff", "compile", "scenario", "verify", "health", "reconcile"} <= covered


# ---------------------------------------------------------------------------- CLI snippets


@pytest.fixture
def stand_ins(tmp_path: Path) -> dict[str, str]:
    """Files of the right kind for the placeholders the runbooks use."""
    from cyberrange.catalog import TemplateCatalog

    catalog = TemplateCatalog.load_default()
    topology = tmp_path / "topology.yaml"
    topology.write_text(catalog.instantiate("inline-dut", {}, tenant=TENANT).to_yaml(), "utf-8")
    changed = tmp_path / "topology-new.yaml"
    changed.write_text(
        catalog.instantiate("inline-dut", {"with_endpoint": True}, tenant=TENANT).to_yaml(), "utf-8"
    )
    # a real package from a real (simulated) scenario, for the verify snippets
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["scenario", "run", "--out", str(tmp_path / "package")], stdout=out, stderr=err, environ={}
    )
    assert code == 0, out.getvalue() + err.getvalue()
    body = json.loads(out.getvalue())
    return {
        "TOPOLOGY": str(topology),
        "TOPOLOGY_OLD": str(topology),
        "TOPOLOGY_NEW": str(changed),
        "PACKAGE": body["package_dir"],
        "ARCHIVE": body["package_zip"],
    }


def substitute(line: str, values: dict[str, str], fresh: Path, counter: list[int]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1) or match.group(2)
        if name == "OUT":
            counter[0] += 1
            return str(fresh / f"out-{counter[0]}")
        if name in values:
            return values[name]
        raise AssertionError(f"runbook uses ${name}, which this test has no stand-in for")

    return re.sub(r"\$(?:\{(\w+)\}|(\w+))", replace, line)


@pytest.fixture
def empty_deployment() -> Iterator[Services]:
    services = build_services(
        Settings(job_executor="inline", tenant_quotas={TENANT: BIG_QUOTA}),
        clock=FixedClock(DEFAULT_EPOCH),
        ids=SequentialIdFactory(),
    )
    yield services
    services.close()


class _Borrowed:
    def __init__(self, services: Services) -> None:
        self._services = services

    def __getattr__(self, name: str) -> Any:
        return (lambda: None) if name == "close" else getattr(self._services, name)


CLI_SNIPPETS = snippets("cyberrange")


@pytest.mark.parametrize(
    "snippet", CLI_SNIPPETS, ids=[f"{s.file}:{s.line[:60]}" for s in CLI_SNIPPETS]
)
def test_every_runbook_cli_command_runs_in_dry_run_mode(
    snippet: Snippet,
    stand_ins: dict[str, str],
    empty_deployment: Services,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import uvicorn

    served: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: served.append((a, k)))
    line = substitute(snippet.line, stand_ins, tmp_path / "scratch", [0])
    argv = shlex.split(line)
    assert argv[0] == "cyberrange", line
    out, err = io.StringIO(), io.StringIO()
    code = main(
        argv[1:],
        stdout=out,
        stderr=err,
        environ={},
        services_factory=lambda environ: _Borrowed(empty_deployment),  # type: ignore[arg-type,return-value]
    )
    assert code == snippet.expect_exit, (
        f"{snippet.file}: `{snippet.line}` exited {code}, runbook says {snippet.expect_exit}\n"
        f"{out.getvalue()[-600:]}{err.getvalue()}"
    )
    if argv[1] == "serve":
        assert served and served[0][0] == ("cyberrange.api:create_app",)


def test_the_expected_failure_is_the_only_nonzero_snippet() -> None:
    assert [s.line for s in CLI_SNIPPETS if s.expect_exit != 0] == [
        'cyberrange diff "$TOPOLOGY_OLD" "$TOPOLOGY_NEW" --exit-code'
    ]


# --------------------------------------------------------------------------- curl snippets


def openapi_routes() -> dict[tuple[str, re.Pattern[str]], str]:
    routes = {}
    for path, methods in OPENAPI["paths"].items():
        pattern = re.compile(
            "^" + re.sub(r"\{[^}]+\}", r"[^/]+", path.removeprefix("/api/v1")) + "$"
        )
        for method in methods:
            routes[(method.upper(), pattern)] = path
    return routes


def curl_target(line: str) -> tuple[str, str, str | None]:
    """(method, path under /api/v1 with ``$VAR`` segments kept, JSON body or None)."""
    tokens = shlex.split(line)
    method, url, body = "GET", None, None
    it = iter(range(len(tokens)))
    for i in it:
        token = tokens[i]
        if token in ("-X", "--request"):
            method = tokens[i + 1]
            next(it)
        elif token in ("-d", "--data"):
            body = tokens[i + 1]
            next(it)
        elif token in ("-H", "-o"):
            next(it)
        elif token.startswith("$API") or "$API/" in token:
            url = token
    assert url is not None, f"no $API url in: {line}"
    path = url.split("$API", 1)[1].split("?", 1)[0]
    return method.upper(), path, body


CURL_SNIPPETS = snippets("curl")


@pytest.mark.parametrize(
    "snippet", CURL_SNIPPETS, ids=[f"{s.file}:{s.line[:70]}" for s in CURL_SNIPPETS]
)
def test_every_runbook_api_call_names_a_real_route(snippet: Snippet) -> None:
    method, path, body = curl_target(snippet.line)
    concrete = re.sub(r"\$\{?\w+\}?", "ID", path)
    matches = [p for (m, pat), p in openapi_routes().items() if m == method and pat.match(concrete)]
    assert matches, f"{snippet.file}: {method} {path} is not a route in docs/openapi.json"
    if body is not None:
        json.loads(body)  # the example body is at least well-formed JSON


def test_curl_target_parser_handles_the_shapes_used() -> None:
    assert curl_target('curl -sS "$API/health"') == ("GET", "/health", None)
    assert curl_target(
        'curl -sS -X POST "$API/ranges/$RANGE_ID/teardown" -H "$AUTH" -d \'{"a": 1}\''
    ) == ("POST", "/ranges/$RANGE_ID/teardown", '{"a": 1}')
    assert curl_target('curl -sS "$API/runs/$RUN_ID/evidence/export" -H "$AUTH" -o e.zip')[1] == (
        "/runs/$RUN_ID/evidence/export"
    )
    assert curl_target('curl -sS "$API/poc/reservations/$ID/gate?stage=enforcement"')[1] == (
        "/poc/reservations/$ID/gate"
    )


def test_a_made_up_route_would_be_caught() -> None:
    routes = openapi_routes()
    assert not any(m == "POST" and p.match("/ranges/ID/explode") for (m, p) in routes)
    assert any(m == "POST" and p.match("/ranges/ID/teardown") for (m, p) in routes)


def test_the_emergency_runbook_uses_the_emergency_routes_and_has_no_manual_workaround() -> None:
    """T33: the runbook calls the served disconnect and quarantine routes instead of
    revoking grants one by one, and its 'known gap' paragraph is gone."""
    text = (RUNBOOKS / "emergency-response.md").read_text(encoding="utf-8")
    assert "known gap" not in text.lower()
    assert "revoke the grants one by one" not in text
    calls = {
        (m, re.sub(r"\$\{?\w+\}?", "{id}", p))
        for m, p, _ in (
            curl_target(s.line) for s in snippets("curl") if s.file == "emergency-response.md"
        )
    }
    assert ("POST", "/reservations/{id}/emergency-disconnect") in calls
    assert ("GET", "/reservations/{id}/quarantine") in calls
    assert ("POST", "/reservations/{id}/quarantine/lift") in calls
    assert "no route to lift" not in text.lower()


def test_the_closeout_runbook_documents_evidence_recovery() -> None:
    """T36: the closeout runbook calls the served recovery route (with a reason and an
    Idempotency-Key, and no package path, ID or digest) and says the run stays invalid."""
    text = (RUNBOOKS / "closeout.md").read_text(encoding="utf-8")
    calls = [
        curl_target(s.line)
        for s in snippets("curl")
        if s.file == "closeout.md" and "/evidence/recover" in s.line
    ]
    assert len(calls) == 1
    method, path, body = calls[0]
    assert (method, path) == ("POST", "/runs/$RUN_ID/evidence/recover")
    assert body is not None and set(json.loads(body)) == {"reason"}
    assert "Idempotency-Key" in text and "stays `invalid`" in text
    assert "recovery_conflict" in text and "recovery_package_mismatch" in text
