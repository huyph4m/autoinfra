"""Instance API suites run on the header-identity harness of ``tests/api/conftest.py``."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from cyberrange.domain import DEFAULT_EPOCH

from ..conftest import ADMIN, AUTHOR, Api, Env, Who, instantiate

DEFAULT_START = DEFAULT_EPOCH + timedelta(hours=1)


def launch_window(*, start: Any = DEFAULT_START, hours: int = 4, days: int = 0) -> dict[str, str]:
    begin = start + timedelta(days=days)
    return {"start": begin.isoformat(), "end": (begin + timedelta(hours=hours)).isoformat()}


def approved_scenario(
    api: Api,
    who: Who = AUTHOR,
    template: str = "inline-dut",
    title: str = "Lab",
    audience: str | None = None,
    right: str = "use",
) -> dict[str, str]:
    """An approved scenario owned by ``who`` (optionally shared tenant-wide with ``right``)."""
    document = instantiate(api, template, who)
    made = api.post("/scenarios", who, {"title": title, "topology": document})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    assert api.post(f"/scenarios/{sid}/submit", who, {}).status_code == 200
    approved = api.post(f"/scenarios/{sid}/approve", who, {})
    assert approved.status_code == 200, approved.text
    if audience is not None:
        shared = api.put(f"/scenarios/{sid}/sharing", who, {"audience": audience, "right": right})
        assert shared.status_code == 200, shared.text
    return {"id": sid, "revision": approved.json()["latest_approved_revision_id"]}


def launch(
    api: Api,
    scenario: dict[str, str],
    who: Who = AUTHOR,
    *,
    window: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> Any:
    body = {"scenario_id": scenario["id"], "window": window or launch_window(), **extra}
    return api.post("/instances", who, body, headers=headers)


def launched(api: Api, scenario: dict[str, str], who: Who = AUTHOR, **kw: Any) -> dict[str, Any]:
    """Launch and wait for the provisioning job; returns the instance view (active)."""
    response = launch(api, scenario, who, **kw)
    assert response.status_code == 202, response.text
    job = api.wait_job(response.json()["job"]["id"], who)
    assert job["status"] == "succeeded", job
    shown = api.get(f"/instances/{response.json()['instance']['id']}", who)
    assert shown.status_code == 200, shown.text
    return shown.json()


def run_job(api: Api, response: Any, who: Any) -> dict[str, Any]:
    assert response.status_code == 202, response.text
    return api.wait_job(response.json()["job"]["id"], who)


__all__ = [
    "ADMIN",
    "AUTHOR",
    "Api",
    "Env",
    "approved_scenario",
    "launch",
    "launch_window",
    "launched",
    "run_job",
]
