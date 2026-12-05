"""Review T55 round 1: abandoned uploads do not pin quota, and the library hook needs view."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from cyberrange.knowledge import (
    EntryNotFoundError,
    KnowledgeQuotaError,
    Limits,
    UploadRejectedError,
)

from .conftest import ALICE, BOB, NOPERM, PDF, World, build, person


@pytest.fixture(params=["memory", "sqlite"])
def tight(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[World]:
    built = build(
        tmp_path,
        request.param,
        limits=Limits(tenant_quota_bytes=3000, upload_ttl_seconds=3600, max_uploads_per_tenant=3),
    )
    yield built
    close = getattr(built.store, "close", None)
    if close:
        close()


def declare(w: World, eid: str, size: int = 2000, who=ALICE):  # type: ignore[no-untyped-def]
    return w.service.begin_upload(
        who, eid, kind="attachment", name="a.pdf", declared_type="application/pdf", size=size
    )


def staged(w: World) -> list[Path]:
    return list((w.root / "kc" / "staging").iterdir())


def test_an_expired_upload_frees_quota_and_its_staged_bytes(tight: World) -> None:
    w = tight
    eid = w.publish(ALICE).entry.id
    first = declare(w, eid)
    w.service.append_chunk(ALICE, first.id, 0, PDF)
    assert len(staged(w)) == 1
    with pytest.raises(KnowledgeQuotaError):  # still pinned inside the ttl
        declare(w, eid)
    w.clock.advance(3599)
    with pytest.raises(KnowledgeQuotaError):
        declare(w, eid)
    w.clock.advance(1)  # created_at + ttl <= now
    second = declare(w, eid)  # the abandoned one is reaped first
    assert second.id != first.id
    assert [u.id for u in w.store.uploads_for("acme")] == [second.id]
    assert [p.name for p in staged(w)] == [second.id]
    assert "knowledge.upload.expire" in w.actions()
    expired = [e for e in w.audit.events if e.action == "knowledge.upload.expire"]
    assert expired[0].details["asset_id"] == first.id


def test_an_expired_upload_cannot_be_continued_completed_or_aborted(tight: World) -> None:
    w = tight
    eid = w.publish(ALICE).entry.id
    up = declare(w, eid, size=len(PDF))
    w.clock.advance(3600)
    with pytest.raises(EntryNotFoundError):
        w.service.append_chunk(ALICE, up.id, 0, PDF)
    assert staged(w) == [] and w.store.uploads_for("acme") == ()
    with pytest.raises(EntryNotFoundError):
        w.service.complete_upload(ALICE, up.id)
    with pytest.raises(EntryNotFoundError):
        w.service.abort_upload(ALICE, up.id)
    assert w.service.assets(ALICE, eid) == ()


def test_a_live_upload_is_not_reaped(tight: World) -> None:
    w = tight
    eid = w.publish(ALICE).entry.id
    up = declare(w, eid, size=len(PDF))
    w.clock.advance(1800)
    w.service.append_chunk(ALICE, up.id, 0, PDF)
    assert w.service.complete_upload(ALICE, up.id).size == len(PDF)


def test_in_flight_uploads_are_capped_per_tenant(tight: World) -> None:
    w = tight
    eid = w.publish(ALICE).entry.id
    for _ in range(3):
        declare(w, eid, size=100)
    with pytest.raises(UploadRejectedError) as capped:
        declare(w, eid, size=100)
    assert capped.value.code == "too_many_uploads"
    w.clock.advance(3600)
    declare(w, eid, size=100)  # the expired ones made room


# ------------------------------------------------- the library hook needs knowledge.view


def test_nobody_copies_an_entry_they_cannot_list(world: World) -> None:
    detail = world.publish(ALICE)
    eid = detail.entry.id
    # a custom role holding topology.edit but no knowledge.view resolves to a principal that
    # the permission catalog gives no knowledge permission: modelled by an unknown role
    custom = person("bob", "acme.editor_without_view")
    assert world.service.snapshot(eid, tenant="acme", user="bob").topology  # audience alone: ok
    with pytest.raises(EntryNotFoundError) as refused:
        world.service.snapshot(eid, tenant="acme", user="bob", principal=custom)
    with pytest.raises(EntryNotFoundError) as missing:
        world.service.snapshot("lib_999999", tenant="acme", user="bob", principal=custom)
    assert refused.value.code == missing.value.code and refused.value.details == {}
    # with the view permission the same call works
    assert world.service.snapshot(eid, tenant="acme", user="bob", principal=BOB).topology
    # use_right (POST /use and /launch) refuses first with the permission error
    for who in (custom, NOPERM):
        with pytest.raises(Exception) as denied:
            world.service.use_right(who, eid)
        assert getattr(denied.value, "code", "") == "policy_denied"
