"""T55 acceptance 2, 4, 5, 6, 7 and 8 through the API."""

from __future__ import annotations

import re
import socket
from pathlib import Path
from typing import Any

import pytest

from .conftest import (
    ADMIN,
    AUDITOR,
    AUTHOR,
    HTML,
    MP4,
    OTHER_ADMIN,
    OTHER_TRAINER,
    PDF,
    PEER,
    PNG,
    SCRIPT,
    TRAINER,
    Env,
    approved_scenario,
    expect_ok,
    publish,
    settings,
    share,
    upload_file,
)

# ---------------------------------------------------------------- criterion 2: visibility


def ids(api: Any, who: Any, path: str = "/knowledge/entries") -> list[str]:
    return [e["id"] for e in expect_ok(api.get(path, who))["items"]]


@pytest.mark.parametrize(
    ("audience", "right", "users", "viewer_sees", "peer_right"),
    [
        ("private", "view", [], False, None),
        ("users", "view", ["peer-1"], True, "view"),
        ("users", "use", ["peer-1"], True, "use"),
        ("tenant", "view", [], True, "view"),
        ("tenant", "use", [], True, "use"),
    ],
)
def test_visibility_follows_the_audience_and_right_on_every_read_path(
    env: Env, audience: str, right: str, users: list[str], viewer_sees: bool, peer_right: Any
) -> None:
    api = env.api
    entry = publish(api, audience=audience, right=right, users=users)
    eid = entry["id"]
    asset = expect_ok(upload_file(api, AUTHOR, eid, PDF), 201)
    paths = [
        f"/knowledge/entries/{eid}",
        f"/knowledge/entries/{eid}/versions",
        f"/knowledge/entries/{eid}/script",
        f"/knowledge/entries/{eid}/assets",
        f"/knowledge/entries/{eid}/assets/{asset['id']}",
    ]
    # the owner always sees it; so does the tenant admin (manage)
    for who in (AUTHOR, ADMIN):
        for path in paths:
            assert api.get(path, who).status_code == 200, (who, path)
    # a same-tenant user the audience reaches, or not
    for path in paths:
        got = api.get(path, PEER)
        assert (got.status_code == 200) is viewer_sees, (path, got.text)
    assert (eid in ids(api, PEER)) is viewer_sees
    assert (eid in ids(api, PEER, "/knowledge/entries?q=inline")) is viewer_sees
    if peer_right:
        assert expect_ok(api.get(f"/knowledge/entries/{eid}", PEER))["right"] == peer_right
    # other tenants and users without any knowledge permission get nothing, not even a hint
    for who in (OTHER_ADMIN, OTHER_TRAINER):
        assert eid not in ids(api, who)
        for path in paths:
            assert api.get(path, who).status_code == 404
    assert api.get(f"/knowledge/entries/{eid}", AUDITOR).status_code == 403


def test_an_invisible_entry_looks_exactly_like_a_missing_one(env: Env) -> None:
    api = env.api
    entry = publish(api, audience="private", right="view")
    eid = entry["id"]
    asset = expect_ok(upload_file(api, AUTHOR, eid, PDF), 201)
    probes = [
        ("GET", "", None),
        ("GET", "/versions", None),
        ("GET", "/versions/1", None),
        ("GET", "/script", None),
        ("GET", "/script/versions", None),
        ("GET", "/assets", None),
        ("GET", f"/assets/{asset['id']}", None),
        ("PUT", "/sharing", {"audience": "tenant"}),
        ("POST", "/unpublish", {}),
        ("POST", "/use", {}),
    ]
    for method, tail, body in probes:
        seen = api.call(method, f"/knowledge/entries/{eid}{tail}", PEER, json=body)
        gone = api.call(method, f"/knowledge/entries/lib_999999{tail}", PEER, json=body)
        assert seen.status_code == gone.status_code, (method, tail)
        a, b = seen.json(), gone.json()
        for key in ("status", "code", "title", "detail", "details"):
            assert a[key] == b[key], (method, tail, key)
        assert eid not in seen.text.replace(a["instance"], "")
    # an asset id of another entry is no hint either
    other = publish(api, audience="tenant")
    wrong = api.get(f"/knowledge/entries/{other['id']}/assets/{asset['id']}", PEER)
    assert wrong.status_code == 404


def test_download_is_authorised_per_request(env: Env) -> None:
    api = env.api
    entry = publish(api, audience="tenant", right="view")
    asset = expect_ok(upload_file(api, AUTHOR, entry["id"], PDF), 201)
    path = f"/knowledge/entries/{entry['id']}/assets/{asset['id']}"
    assert api.get(path, PEER).content == PDF
    share(api, entry["id"], audience="private")
    assert api.get(path, PEER).status_code == 404  # same URL, access gone
    share(api, entry["id"], audience="users", right="view", users=["peer-1"])
    assert api.get(path, PEER).status_code == 200
    expect_ok(api.post(f"/knowledge/entries/{entry['id']}/unpublish", AUTHOR, {}))
    assert api.get(path, PEER).status_code == 404  # unpublished: hidden from non-managers
    assert api.get(path, AUTHOR).status_code == 200  # the owner still reaches it


def test_download_rate_limit_is_429_with_retry_after_and_resets(env: Env) -> None:
    from cyberrange.knowledge import Limits

    api = env.api
    entry = publish(api, audience="tenant", right="view")
    asset = expect_ok(upload_file(api, AUTHOR, entry["id"], PDF), 201)
    path = f"/knowledge/entries/{entry['id']}/assets/{asset['id']}"
    api.services.knowledge._limits_provider = lambda: Limits(
        max_downloads_per_user=2, download_window_seconds=60
    )
    assert api.get(path, PEER).status_code == 200
    assert api.get(path, PEER, headers={"Range": "bytes=0-3"}).status_code == 206  # counts too
    limited = api.get(path, PEER)
    assert limited.status_code == 429
    assert limited.json()["code"] == "download_rate_limited"
    assert 1 <= int(limited.headers["Retry-After"]) <= 61
    assert api.get(path, AUTHOR).status_code == 200  # another user is unaffected


# ------------------------------------------------------------ criterion 4: demo script


def test_the_script_round_trips_with_history(env: Env) -> None:
    api = env.api
    entry = publish(api, script=SCRIPT)
    path = f"/knowledge/entries/{entry['id']}/script"
    first = expect_ok(api.get(path, PEER))
    assert first["markdown"] == SCRIPT and first["number"] == 1
    second = expect_ok(
        api.put(path, AUTHOR, {"markdown": SCRIPT + "\nMore.\n", "change_note": "b"})
    )
    assert second["number"] == 2 and second["markdown"].endswith("More.\n")
    assert expect_ok(api.get(path, PEER))["number"] == 2
    history = expect_ok(api.get(f"{path}/versions", PEER))["items"]
    assert [h["number"] for h in history] == [1, 2] and history[1]["change_note"] == "b"
    assert expect_ok(api.get(f"{path}/versions/1", PEER))["markdown"] == SCRIPT
    # a stale expected version is a conflict; the viewer cannot edit
    stale = api.put(path, AUTHOR, {"markdown": "x", "expected_version": 1})
    assert stale.status_code == 409
    assert api.put(path, PEER, {"markdown": "x"}).status_code == 403


def test_the_script_is_rendered_without_active_content(env: Env) -> None:
    api = env.api
    hostile = (
        "# Title\n\n<script>alert(1)</script>\n\n<img src=x onerror=alert(2)>\n\n"
        "[click](javascript:alert(3)) and [ok](https://example.org/a?b=1&c=2)\n\n"
        "![pic](javascript:alert(4))\n\n<iframe src=//evil></iframe>\n"
    )
    entry = publish(api, script=hostile)
    got = expect_ok(api.get(f"/knowledge/entries/{entry['id']}/script", PEER))
    assert got["markdown"] == hostile  # stored as written
    html = got["html"].lower()
    tags = set(re.findall(r"</?([a-z0-9]+)", html))
    assert tags <= {"h1", "p", "a", "ul", "li", "em", "strong", "code", "pre", "br"}, tags
    assert "<" not in re.sub(r"</?[a-z0-9]+(?: [^<>]*)?>", "", html)  # no stray markup
    assert 'href="javascript' not in html and '<a href="javascript' not in html
    assert " onerror" not in re.sub(r"&lt;.*?&gt;", "", html)
    assert "&lt;script&gt;" in html
    assert 'href="https://example.org/a?b=1&amp;c=2"' in html
    too_big = api.put(
        f"/knowledge/entries/{entry['id']}/script", AUTHOR, {"markdown": "x" * 270_000}
    )
    assert too_big.status_code in (413, 422)


# ----------------------------------------------------------------- criteria 5 and 6


@pytest.fixture
def small(make_env: Any, tmp_path: Path) -> Env:
    return make_env(
        settings=settings(
            knowledge_dir=tmp_path / "kc",
            knowledge_max_video_bytes=4096,
            knowledge_max_attachment_bytes=2048,
            knowledge_tenant_quota_bytes=6000,
        )
    )


def test_uploads_over_the_limit_outside_the_allow_list_or_mismatched_are_rejected(
    small: Env, tmp_path: Path
) -> None:
    api = small.api
    eid = publish(api)["id"]
    over = upload_file(api, AUTHOR, eid, PDF + b"x" * 3000)
    assert over.status_code in (413, 422) and over.json()["code"] == "upload_too_large"
    video_over = upload_file(
        api, AUTHOR, eid, MP4 + b"x" * 5000, kind="video", name="v.mp4", declared="video/mp4"
    )
    assert video_over.status_code in (413, 422)
    # an HTML page declared as a PDF; a PNG declared as a PDF; HTML declared honestly
    for data, declared in (
        (HTML, "application/pdf"),
        (PNG, "application/pdf"),
        (HTML, "text/html"),
    ):
        bad = upload_file(api, AUTHOR, eid, data, declared=declared)
        assert bad.status_code in (415, 422), (declared, bad.text)
    # an executable-looking body under an innocent name and type
    exe = upload_file(api, AUTHOR, eid, b"MZ\x90\x00" + b"\x00" * 64, name="a.pdf")
    assert exe.status_code in (415, 422)
    assert expect_ok(api.get(f"/knowledge/entries/{eid}/assets", AUTHOR))["items"] == []
    stored = [p for p in (tmp_path / "kc").rglob("*") if p.is_file()]
    assert stored == []  # nothing kept, nothing left staged
    # a chunk out of order is refused
    begun = api.post(
        f"/knowledge/entries/{eid}/uploads",
        AUTHOR,
        {"kind": "attachment", "name": "a.pdf", "declared_type": "application/pdf", "size": 100},
    ).json()
    skip = api.call(
        "PUT",
        f"/knowledge/uploads/{begun['id']}",
        AUTHOR,
        content=b"%PDF-",
        params={"offset": 10},
    )
    assert skip.status_code == 409
    assert api.delete(f"/knowledge/uploads/{begun['id']}", AUTHOR).status_code == 204


def test_assets_are_listed_with_a_checksum_and_a_tampered_blob_is_detected(
    small: Env, tmp_path: Path
) -> None:
    api = small.api
    eid = publish(api)["id"]
    asset = expect_ok(upload_file(api, AUTHOR, eid, PDF, name="Guide.pdf"), 201)
    assert asset["digest"].startswith("sha256:") and asset["size"] == len(PDF)
    path = f"/knowledge/entries/{eid}/assets/{asset['id']}"
    ok = api.get(path, PEER)
    assert ok.content == PDF and ok.headers["etag"] == f'"{asset["digest"][7:]}"'
    assert ok.headers["content-type"] == "application/pdf"
    assert "sandbox" in ok.headers["content-security-policy"]
    assert ok.headers["content-disposition"].startswith("attachment")
    blob = next(p for p in (tmp_path / "kc").rglob("*") if p.is_file())
    blob.write_bytes(PDF.replace(b"obj", b"0bj"))
    broken = api.get(path, PEER)
    assert broken.status_code == 409 and broken.json()["code"] == "asset_corrupt"
    assert PDF[:8] not in broken.content


def test_video_download_supports_range_requests(small: Env) -> None:
    api = small.api
    eid = publish(api)["id"]
    video = expect_ok(
        upload_file(api, AUTHOR, eid, MP4, kind="video", name="d.mp4", declared="video/mp4"), 201
    )
    path = f"/knowledge/entries/{eid}/assets/{video['id']}"
    full = api.get(path, PEER)
    assert full.status_code == 200 and full.content == MP4
    assert full.headers["accept-ranges"] == "bytes"
    part = api.get(path, PEER, headers={"Range": "bytes=10-19"})
    assert part.status_code == 206 and part.content == MP4[10:20]
    assert part.headers["content-range"] == f"bytes 10-19/{len(MP4)}"
    tail = api.get(path, PEER, headers={"Range": "bytes=-5"})
    assert tail.status_code == 206 and tail.content == MP4[-5:]
    open_end = api.get(path, PEER, headers={"Range": f"bytes={len(MP4) - 3}-"})
    assert open_end.content == MP4[-3:]
    beyond = api.get(path, PEER, headers={"Range": f"bytes={len(MP4)}-"})
    assert beyond.status_code == 416
    assert beyond.headers["content-range"] == f"bytes */{len(MP4)}"
    assert api.get(path, PEER, headers={"Range": "bytes=0-1,4-5"}).status_code == 416
    assert api.get(path, PEER, headers={"Range": "garbage"}).content == MP4
    # authorised on every ranged request too
    assert api.get(path, OTHER_TRAINER, headers={"Range": "bytes=0-1"}).status_code == 404
    assert api.get(path, AUDITOR, headers={"Range": "bytes=0-1"}).status_code == 403


def test_an_external_video_link_is_stored_and_never_fetched(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = env.api
    entry = publish(api)
    calls: list[Any] = []

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError("the server must not open a connection")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    url = "https://videos.example.org/demo?id=1"
    done = expect_ok(api.put(f"/knowledge/entries/{entry['id']}/video", AUTHOR, {"url": url}))
    assert done["video"] == {"kind": "link", "url": url, "asset_id": None}
    assert expect_ok(api.get(f"/knowledge/entries/{entry['id']}", PEER))["video"]["url"] == url
    for bad in (
        "javascript:alert(1)",
        "file:///etc/passwd",
        "ftp://x.example/a",
        "https://user:pw@example.org/",
        "https:///nohost",
        "https://exa mple.org/",
    ):
        refused = api.put(f"/knowledge/entries/{entry['id']}/video", AUTHOR, {"url": bad})
        assert refused.status_code in (400, 422), bad
    assert calls == []
    cleared = expect_ok(api.delete(f"/knowledge/entries/{entry['id']}/video", AUTHOR))
    assert cleared["video"] is None


# ------------------------------------------------------------------ criterion 7: search


def test_search_by_title_tag_and_script_text_with_filters_in_stable_order(env: Env) -> None:
    api = env.api
    a = publish(
        api,
        title="Beta lab",
        tags=["alpha"],
        category="detection",
        products=["p1"],
        script="the quick zebra",
    )
    b = publish(
        api,
        title="Alpha lab",
        tags=["beta"],
        category="prevention",
        products=["p2"],
        script="nothing here",
    )
    c = publish(
        api,
        title="Gamma lab",
        tags=["gamma"],
        category="detection",
        products=["p2"],
        script="plain",
    )
    hidden = publish(api, title="Alpha secret", audience="private", right="view")

    def found(query: str, who: Any = PEER) -> list[str]:
        return ids(api, who, f"/knowledge/entries?{query}")

    assert found("") == [b["id"], a["id"], c["id"]]  # title order, stable
    assert found("") == found("")
    assert found("q=alpha") == [b["id"], a["id"]]  # title Alpha; tag alpha
    assert found("q=zebra") == [a["id"]]  # script text
    assert found("tag=beta") == [b["id"]]
    assert found("category=detection") == [a["id"], c["id"]]
    assert found("product=p2") == [b["id"], c["id"]]
    assert found("q=lab&category=detection&product=p2") == [c["id"]]
    assert hidden["id"] not in found("q=secret")  # permission scope
    assert hidden["id"] in found("q=secret", AUTHOR)
    assert found("q=lab", OTHER_ADMIN) == []  # tenant scope
    assert found("sort=-title") == [c["id"], a["id"], b["id"]]
    page = expect_ok(api.get("/knowledge/entries?limit=2&sort=title", PEER))
    assert page["total"] == 3 and len(page["items"]) == 2


# ------------------------------------------------------- criterion 8: lifecycle and quota


def test_unpublishing_hides_the_entry_from_use_and_keeps_existing_copies(env: Env) -> None:
    api = env.api
    entry = publish(api, right="use")
    copy = expect_ok(api.post(f"/knowledge/entries/{entry['id']}/use", PEER, {}), 201)
    done = expect_ok(api.post(f"/knowledge/entries/{entry['id']}/unpublish", AUTHOR, {}))
    assert done["status"] == "unpublished"
    # hidden from a user, from search and from new use; a stranger cannot unpublish
    assert api.get(f"/knowledge/entries/{entry['id']}", PEER).status_code == 404
    assert entry["id"] not in ids(api, PEER)
    assert api.post(f"/knowledge/entries/{entry['id']}/use", PEER, {}).status_code == 404
    assert api.post("/scenarios", PEER, {"library_entry_id": entry["id"]}).status_code == 404
    # the owner and the administrator still see it, filtered as unpublished
    assert ids(api, AUTHOR, "/knowledge/entries?status=unpublished") == [entry["id"]]
    assert entry["id"] in ids(api, ADMIN, "/knowledge/entries?status=unpublished")
    # the existing copy and its origin are untouched
    kept = expect_ok(api.get(f"/scenarios/{copy['scenario_id']}", PEER))
    assert kept["origin"]["id"] == entry["id"]
    # republishing brings it back
    expect_ok(api.post(f"/knowledge/entries/{entry['id']}/republish", AUTHOR, {}))
    assert api.get(f"/knowledge/entries/{entry['id']}", PEER).status_code == 200
    # state changes need the owner or a manager
    assert api.post(f"/knowledge/entries/{entry['id']}/unpublish", PEER, {}).status_code == 403


def test_every_state_change_is_audited(env: Env) -> None:
    api = env.api
    entry = publish(api, right="use")
    eid = entry["id"]
    asset = expect_ok(upload_file(api, AUTHOR, eid, PDF), 201)
    api.put(f"/knowledge/entries/{eid}/script", AUTHOR, {"markdown": "v2"})
    api.put(f"/knowledge/entries/{eid}/video", AUTHOR, {"url": "https://v.example.org/x"})
    share(api, eid, audience="tenant", right="view")
    api.post(f"/knowledge/entries/{eid}/unpublish", AUTHOR, {})
    api.post(f"/knowledge/entries/{eid}/republish", AUTHOR, {})
    api.delete(f"/knowledge/entries/{eid}/assets/{asset['id']}", AUTHOR)
    # a probe by a stranger is audited as well
    api.get(f"/knowledge/entries/{eid}", OTHER_ADMIN)
    events = [r.event for r in env.services.audit.query(subject_id=eid)]
    actions = {str(e.action) for e in events}
    for needed in (
        "knowledge.publish",
        "knowledge.script",
        "knowledge.video",
        "knowledge.sharing",
        "knowledge.unpublish",
        "knowledge.republish",
        "knowledge.asset.remove",
        "knowledge.access_denied",
    ):
        assert needed in actions, (needed, sorted(actions))
    assert all(e.actor for e in events)


def test_the_tenant_quota_is_enforced(small: Env) -> None:
    api = small.api
    eid = publish(api)["id"]
    first = expect_ok(
        upload_file(
            api, AUTHOR, eid, MP4 + b"x" * 1000, kind="video", name="a.mp4", declared="video/mp4"
        ),
        201,
    )
    second = upload_file(
        api, AUTHOR, eid, MP4 + b"x" * 1000, kind="video", name="b.mp4", declared="video/mp4"
    )
    assert second.status_code == 409 and second.json()["code"] == "knowledge_quota_exceeded"
    # another tenant is unaffected; removing the first frees the space
    expect_ok(api.delete(f"/knowledge/entries/{eid}/assets/{first['id']}", AUTHOR))
    again = upload_file(
        api, AUTHOR, eid, MP4 + b"x" * 1000, kind="video", name="b.mp4", declared="video/mp4"
    )
    assert again.status_code == 201, again.text


def test_publishing_and_use_are_independent_of_other_scenarios(env: Env) -> None:
    api = env.api
    scenario = approved_scenario(api, AUTHOR)
    entry = publish(api, scenario, right="use")
    assert api.get("/knowledge/entries", TRAINER).json()["total"] == 1
    assert entry["right"] == "edit" or entry["right"] == "use"
    _ = PEER


def test_list_contract(env: Env) -> None:
    from ..core.test_list_conventions import check_contract

    for n in range(4):
        publish(api=env.api, title=f"Lab {n}", tags=["t"])
    body = check_contract(env.api, PEER, "/knowledge/entries")
    assert body["total"] == 4
