"""T45 acceptance 5: every list route follows one pagination, filter and sort convention.

One contract (`check_contract`) runs against every list route. A route that returns the shared
list envelope but is missing from the tables below fails `test_every_list_route_is_covered`.
"""

from __future__ import annotations

from typing import Any

import pytest

from cyberrange.api.routers import discover_routers
from cyberrange.api.schemas import ListView

from ..conftest import AUDITOR, AUTHOR, OPERATOR, TRAINER, Api, Who, World
from ..poc_world import PocApiWorld, inject_vendor_grant, inject_vendor_member, open_session

ENVELOPE = {"items", "count", "total", "limit", "offset", "next_offset"}


def list_routes() -> set[str]:
    """Every GET route whose response model is the shared list envelope."""
    found = set()
    for router in discover_routers():
        for route in router.routes:
            model = getattr(route, "response_model", None)
            if (
                "GET" in getattr(route, "methods", ())
                and isinstance(model, type)
                and issubclass(model, ListView)
            ):
                found.add(route.path)
    return found


def check_contract(api: Api, who: Who, path: str, *, searchable: bool = True) -> dict[str, Any]:
    growing = path == "/audit"  # append-only, and these very calls extend it
    default = api.get(path, who)
    assert default.status_code == 200, (path, default.text)
    body = default.json()
    assert set(body) >= ENVELOPE, (path, sorted(body))
    assert body["limit"] == 100 and body["offset"] == 0
    assert body["count"] == len(body["items"]) <= body["total"]
    assert body["next_offset"] is None if body["total"] <= 100 else body["next_offset"] == 100
    ids = [str(item) for item in body["items"]]

    # pages of one reproduce the default listing, in order
    walked: list[str] = []
    offset = 0
    while True:
        page = api.get(path, who, params={"limit": 1, "offset": offset}).json()
        assert page["count"] == len(page["items"]) <= 1
        assert page["total"] >= body["total"] if growing else page["total"] == body["total"]
        walked += [str(item) for item in page["items"]]
        if page["next_offset"] is None:
            break
        assert page["next_offset"] == offset + 1
        offset = page["next_offset"]
    if growing:
        assert walked[: len(ids)] == ids, path
    else:
        assert walked == ids, path

    beyond = api.get(path, who, params={"offset": body["total"] + 10_000}).json()
    assert beyond["items"] == [] and beyond["next_offset"] is None
    assert beyond["total"] >= body["total"]

    for bad in ({"limit": 0}, {"limit": -1}, {"offset": -1}, {"limit": "x"}):
        refused = api.get(path, who, params=bad)
        assert refused.status_code == 422 and refused.json()["code"] == "request_invalid", (
            path,
            bad,
        )
    huge = api.get(path, who, params={"limit": 100000})
    assert huge.status_code == 422 and huge.json()["code"] == "limit_too_large"

    unknown = api.get(path, who, params={"bogus": "1"})
    assert unknown.status_code == 422 and unknown.json()["code"] == "unknown_parameter"
    assert "bogus" in unknown.json()["details"]["parameters"]

    bad_sort = api.get(path, who, params={"sort": "no_such_field"})
    assert bad_sort.status_code == 422 and bad_sort.json()["code"] == "invalid_sort"
    allowed = bad_sort.json()["details"]["allowed"]
    assert allowed, path
    for field in allowed:
        for spelled in (field, f"-{field}"):
            ok = api.get(path, who, params={"sort": spelled})
            assert ok.status_code == 200, (path, spelled, ok.text)
            if not growing:
                assert sorted(map(str, ok.json()["items"])) == sorted(ids)  # same set
    assert api.get(path, who, params={"sort": ",".join(allowed[:1] * 4)}).status_code == 422

    found = api.get(path, who, params={"q": "zz-no-such-text-zz"})
    if searchable:
        assert found.status_code == 200 and found.json()["total"] == 0, path
    else:
        assert found.status_code == 422 and found.json()["code"] == "search_unsupported"
    return body


def test_the_contract_detects_a_route_that_ignores_it() -> None:
    """The contract must be able to fail: a fake API that ignores `limit` is rejected."""

    class Resp:
        status_code = 200

        def __init__(self, body: dict[str, Any]) -> None:
            self._body = body
            self.text = str(body)

        def json(self) -> dict[str, Any]:
            return self._body

    class Lazy:
        def get(self, path: str, who: Any, params: dict[str, Any] | None = None) -> Resp:
            return Resp(
                {
                    "items": [1, 2, 3],
                    "count": 3,
                    "total": 3,
                    "limit": 100,
                    "offset": 0,
                    "next_offset": None,
                }
            )

    with pytest.raises(AssertionError):
        check_contract(Lazy(), AUTHOR, "/lazy")  # type: ignore[arg-type]


WORLD_LISTS: tuple[tuple[str, Who, bool], ...] = (
    ("/topologies", AUTHOR, True),
    ("/topologies/{topology}/revisions", AUTHOR, True),
    ("/reservations", TRAINER, True),
    ("/ranges", TRAINER, True),
    ("/runs", TRAINER, True),
    ("/catalog/components", AUTHOR, True),
    ("/catalog/templates", AUTHOR, True),
    ("/testcases", AUTHOR, True),
    ("/audit", AUDITOR, True),
    ("/definitions", AUTHOR, True),
    ("/reservations/{sandbox}/access-grants", TRAINER, True),
)
POC_LISTS: tuple[tuple[str, Who, bool], ...] = (
    ("/poc/charters", TRAINER, True),
    ("/poc/reservations/{reservation}/vendor-members", OPERATOR, True),
    ("/poc/reservations/{reservation}/vendor-access", OPERATOR, True),
)
OWN_SUITE = {
    "/users",
    "/users/{user_id}/sessions",  # tests/api/identity (session identity)
    "/connections",  # tests/api/connections (T46: contract run with data and per-role views)
    "/integrations",  # tests/api/integrations (T50: contract run with data)
    "/vpn/sessions",  # tests/api/vpn (T56: contract run with data)
    "/rbac/roles",
    "/rbac/roles/{role_id}/versions",
    "/rbac/assignments",  # tests/api/rbac (run through check_contract there)
    "/instances",  # tests/api/instances (T53: filters, pagination, tenancy, per-role views)
    "/instances/{instance_id}/executions",
    "/scenarios",
    "/knowledge/entries",  # tests/api/knowledge (T55: contract run with data)
    "/scenarios/{scenario_id}/revisions",  # tests/api/scenarios (check_contract there)
    "/templates",  # tests/api/templates (T51: contract run with data)
    "/settings",  # tests/api/platform_settings (T70: contract run with platform_admin)
    "/virtualization/platforms",  # tests/api/virtualization (T75: contract run with platform_admin)
    "/virtualization/hosts",  # tests/api/virtualization (T76: contract with platform_admin)
    "/virtualization/datastores",  # tests/api/virtualization (T76: contract with platform_admin)
    "/virtualization/vms",  # tests/api/virtualization (T76: contract with platform_admin)
    "/virtualization/events",  # tests/api/virtualization (T76: contract with platform_admin)
}


@pytest.mark.parametrize("template,who,searchable", WORLD_LISTS, ids=[t[0] for t in WORLD_LISTS])
def test_world_lists_follow_the_contract(
    world: World, template: str, who: Who, searchable: bool
) -> None:
    path = template.replace("{topology}", world.ids["topology"]).replace(
        "{sandbox}", world.ids["sandbox_reservation"]
    )
    body = check_contract(world.api, who, path, searchable=searchable)
    if path not in ("/audit", "/catalog/components", "/catalog/templates", "/testcases"):
        assert body["total"] >= 1, f"{path} had no data, so the contract proved little"


@pytest.fixture
def poc(make_env: Any) -> PocApiWorld:
    env = make_env()
    w = open_session(env)
    inject_vendor_member(env, w.reservation_id)
    inject_vendor_grant(env, w)
    return w


@pytest.mark.parametrize("template,who,searchable", POC_LISTS, ids=[t[0] for t in POC_LISTS])
def test_poc_lists_follow_the_contract(
    poc: PocApiWorld, template: str, who: Who, searchable: bool
) -> None:
    path = template.replace("{reservation}", poc.reservation_id)
    body = check_contract(poc.api, who, path, searchable=searchable)
    if not path.endswith("vendor-members"):  # no API route records members yet (T31)
        assert body["total"] >= 1


def test_every_list_route_is_covered() -> None:
    covered = {t.split("?")[0] for t, _, _ in (*WORLD_LISTS, *POC_LISTS)}
    routes = {p.removeprefix("") for p in list_routes()}

    def norm(p: str) -> str:
        import re

        return re.sub(r"\{[a-z_]+\}", "{}", p)

    assert {norm(p) for p in routes} == {norm(p) for p in covered | OWN_SUITE}


def test_filters_narrow_the_total_and_are_exact(world: World) -> None:
    api = world.api
    everything = api.get("/reservations", TRAINER).json()
    states = {i["state"] for i in everything["items"]}
    assert states
    for state in states:
        narrowed = api.get("/reservations", TRAINER, params={"state": state}).json()
        assert narrowed["total"] == sum(1 for i in everything["items"] if i["state"] == state)
        assert all(i["state"] == state for i in narrowed["items"])
    assert api.get("/reservations", TRAINER, params={"state": "no-such"}).json()["total"] == 0
    assert api.get("/ranges", TRAINER, params={"state": "active"}).json()["total"] >= 1
    assert api.get("/topologies", AUTHOR, params={"status": "no-such"}).json()["total"] == 0


def test_lists_are_tenant_scoped_and_search_is_case_insensitive(world: World) -> None:
    from ..conftest import OTHER_ADMIN

    for path in ("/reservations", "/ranges", "/runs", "/topologies"):
        assert world.api.get(path, OTHER_ADMIN).json()["total"] == 0, path
    first = world.api.get("/catalog/components", AUTHOR, params={"limit": 1}).json()["items"][0]
    needle = first["display_name"].upper()
    hits = world.api.get("/catalog/components", AUTHOR, params={"q": needle}).json()
    assert any(i["id"] == first["id"] for i in hits["items"])


def test_the_default_order_is_deterministic(world: World) -> None:
    for path in ("/reservations", "/ranges", "/catalog/components", "/topologies"):
        a = world.api.get(path, AUTHOR if "catalog" in path or "topologies" in path else TRAINER)
        b = world.api.get(path, AUTHOR if "catalog" in path or "topologies" in path else TRAINER)
        assert a.json() == b.json()
    desc = world.api.get("/catalog/components", AUTHOR, params={"sort": "-id"}).json()["items"]
    asc = world.api.get("/catalog/components", AUTHOR, params={"sort": "id"}).json()["items"]
    assert [i["id"] for i in desc] == [i["id"] for i in reversed(asc)]
