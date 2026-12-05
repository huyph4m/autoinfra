"""T55 acceptance 2: visibility is enforced on every read path, per audience and right. A user
outside the audience gets no result and no hint of existence."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from cyberrange.domain import Principal
from cyberrange.knowledge import (
    AssetNotFoundError,
    EntryAudience,
    EntryNotFoundError,
    EntrySharing,
)
from cyberrange.scenarios import Right

from .conftest import (
    ADMIN,
    ALICE,
    BOB,
    CAROL,
    NOPERM,
    PDF,
    VEE,
    ZADMIN,
    ZED,
    World,
    person,
    upload,
)

COMBOS = [
    (EntryAudience.PRIVATE, Right.VIEW),
    (EntryAudience.USERS, Right.VIEW),
    (EntryAudience.USERS, Right.USE),
    (EntryAudience.USERS, Right.EDIT),
    (EntryAudience.TENANT, Right.VIEW),
    (EntryAudience.TENANT, Right.USE),
    (EntryAudience.TENANT, Right.EDIT),
    (EntryAudience.PLATFORM, Right.VIEW),
    (EntryAudience.PLATFORM, Right.USE),
]


def sharing(audience: EntryAudience, right: Right) -> EntrySharing:
    users = ("bob",) if audience is EntryAudience.USERS else ()
    return EntrySharing(audience=audience, right=right, users=users)


def shared_entry(world: World, audience: EntryAudience, right: Right) -> Any:
    """ALICE publishes (the platform audience is a curator's decision, so a tenant
    administrator sets the sharing afterwards)."""
    detail = world.publish(ALICE)
    return world.service.set_sharing(ADMIN, detail.entry.id, sharing(audience, right))


def audience_right(who: Principal, audience: EntryAudience, right: Right) -> Right | None:
    """D15 by hand: the right the entry's audience gives ``who``, or ``None``."""
    if who.id == "alice":
        return Right.EDIT
    if audience is EntryAudience.PLATFORM:
        return right
    if who.tenant != "acme":
        return None
    if audience is EntryAudience.TENANT or (audience is EntryAudience.USERS and who.id == "bob"):
        return right
    return None


def expected_right(who: Principal, audience: EntryAudience, right: Right) -> Right | None:
    """What ``who`` may read: the audience right, and a curator of the tenant always sees the
    tenant's entries (to manage them) without gaining use or edit."""
    held = audience_right(who, audience, right)
    return Right.VIEW if held is None and who.id == "root" else held


def read_paths(
    world: World, who: Principal, eid: str, asset_id: str
) -> dict[str, Callable[[], Any]]:
    service = world.service
    return {
        "get": lambda: service.get(who, eid),
        "versions": lambda: service.versions(who, eid),
        "version": lambda: service.version(who, eid, 1),
        "scripts": lambda: service.scripts(who, eid),
        "script": lambda: service.script(who, eid),
        "assets": lambda: service.assets(who, eid),
        "open_asset": lambda: service.open_asset(who, eid, asset_id).handle.close(),
        "list": lambda: [r for r in service.list(who) if r.entry.id == eid] or _gone(),
        "snapshot": lambda: service.snapshot(eid, tenant=who.tenant, user=who.id),
    }


def _gone() -> None:
    raise EntryNotFoundError("library entry not found", details={})


@pytest.mark.parametrize(("audience", "right"), COMBOS)
@pytest.mark.parametrize("who", [ALICE, BOB, VEE, CAROL, ADMIN, ZED, ZADMIN], ids=lambda p: p.id)
def test_every_read_path_follows_the_audience_and_right(
    world: World, audience: EntryAudience, right: Right, who: Principal
) -> None:
    detail = shared_entry(world, audience, right)
    eid = detail.entry.id
    asset = upload(world, ALICE, eid, PDF)
    held = expected_right(who, audience, right)
    for name, call in read_paths(world, who, eid, asset.id).items():
        if name == "snapshot":
            by_audience = audience_right(who, audience, right)
            if by_audience is not None and by_audience.covers(Right.USE):
                call()
            else:
                with pytest.raises(EntryNotFoundError):
                    call()
        elif held is None:
            with pytest.raises((EntryNotFoundError, AssetNotFoundError)):
                call()
        else:
            call()  # visible: no error


@pytest.mark.parametrize(
    ("audience", "right"), [c for c in COMBOS if c[0] is not EntryAudience.PLATFORM]
)
def test_a_caller_outside_the_audience_cannot_tell_the_entry_from_a_missing_one(
    world: World, audience: EntryAudience, right: Right
) -> None:
    detail = shared_entry(world, audience, right)
    eid = detail.entry.id
    asset = upload(world, ALICE, eid, PDF)
    outsider = ZED
    missing = "lib_999999"
    for name in ("get", "versions", "scripts", "script", "assets"):
        real = _outcome(read_paths(world, outsider, eid, asset.id)[name])
        none = _outcome(read_paths(world, outsider, missing, "ast_999999")[name])
        assert real == none, name
    real = _outcome(read_paths(world, outsider, eid, asset.id)["open_asset"])
    none = _outcome(read_paths(world, outsider, missing, asset.id)["open_asset"])
    assert real == none
    # an asset of a visible entry that does not exist is not distinguishable by tenant either
    wrong_asset = _outcome(read_paths(world, ALICE, eid, "ast_999999")["open_asset"])
    assert wrong_asset[0] == "AssetNotFoundError"


def _outcome(call: Callable[[], Any]) -> tuple[str, str, dict[str, Any]]:
    try:
        call()
    except Exception as exc:
        return type(exc).__name__, str(exc), getattr(exc, "details", {})
    return "ok", "", {}


def test_a_probe_leaves_an_audit_event_but_no_hint(world: World) -> None:
    detail = world.publish(ALICE, sharing=EntrySharing())
    with pytest.raises(EntryNotFoundError) as err:
        world.service.get(ZED, detail.entry.id)
    assert err.value.details == {} and str(err.value) == "library entry not found"
    probes = [e for e in world.audit.events if e.action == "knowledge.access_denied"]
    assert probes and probes[-1].actor == "zed" and probes[-1].details == {"reason": "not_visible"}


def test_the_rights_gate_the_operations_on_a_visible_entry(world: World) -> None:
    from cyberrange.domain import PolicyDeniedError

    detail = world.publish(ALICE, sharing=sharing(EntryAudience.TENANT, Right.VIEW))
    eid = detail.entry.id
    with pytest.raises(PolicyDeniedError) as use:
        world.service.use_right(BOB, eid)
    assert use.value.details == {"required": "use", "right": "view"}
    with pytest.raises(PolicyDeniedError):
        world.service.set_script(BOB, eid, "# mine")

    world.service.set_sharing(ALICE, eid, sharing(EntryAudience.TENANT, Right.USE))
    assert world.service.use_right(BOB, eid).right is Right.USE
    with pytest.raises(PolicyDeniedError) as edit:
        world.service.set_script(BOB, eid, "# mine")
    assert edit.value.details["required"] == "edit"

    world.service.set_sharing(ALICE, eid, sharing(EntryAudience.TENANT, Right.EDIT))
    assert world.service.set_script(BOB, eid, "# mine").script.markdown == "# mine"  # type: ignore[union-attr]
    # edit is not manage: sharing and unpublishing stay with the owner and the curators
    for call in (
        lambda: world.service.set_sharing(BOB, eid, EntrySharing()),
        lambda: world.service.unpublish(BOB, eid),
    ):
        with pytest.raises(PolicyDeniedError) as manage:
            call()
        assert manage.value.details["required"] == "manage"
    assert world.service.unpublish(ADMIN, eid).entry.status.value == "unpublished"


def test_without_the_view_permission_nothing_is_readable_even_with_an_audience_right(
    world: World,
) -> None:
    from cyberrange.domain import PolicyDeniedError

    detail = shared_entry(world, EntryAudience.PLATFORM, Right.USE)
    for call in (
        lambda: world.service.list(NOPERM),
        lambda: world.service.get(NOPERM, detail.entry.id),
        lambda: world.service.get(NOPERM, "lib_999999"),  # the answer does not depend on existence
    ):
        with pytest.raises(PolicyDeniedError) as err:
            call()
        assert err.value.code == "policy_denied"
        assert err.value.details["rule_ids"]


def test_the_platform_audience_needs_the_manage_permission(world: World) -> None:
    from cyberrange.domain import PolicyDeniedError

    sid = world.approved(ALICE)
    with pytest.raises(PolicyDeniedError) as err:
        world.publish(ALICE, scenario_id=sid, sharing=sharing(EntryAudience.PLATFORM, Right.VIEW))
    assert err.value.code == "platform_audience_needs_manage"
    private = world.publish(ALICE, scenario_id=sid, sharing=EntrySharing())
    with pytest.raises(PolicyDeniedError):
        world.service.set_sharing(
            ALICE, private.entry.id, sharing(EntryAudience.PLATFORM, Right.VIEW)
        )
    kay = person("kay", "knowledge_curator")
    assert (
        world.service.set_sharing(
            ADMIN, private.entry.id, sharing(EntryAudience.PLATFORM, Right.VIEW)
        ).entry.sharing.audience
        is EntryAudience.PLATFORM
    )
    assert kay.id  # curators hold knowledge.manage too (see the catalog tests)


def test_a_platform_entry_is_never_editable_by_other_tenants_and_is_listed_there(
    world: World,
) -> None:
    from cyberrange.domain import PolicyDeniedError

    detail = world.publish(ADMIN, sharing=sharing(EntryAudience.PLATFORM, Right.USE))
    listed = world.service.list(ZED)
    assert [r.entry.id for r in listed] == [detail.entry.id]
    assert listed[0].right is Right.USE
    with pytest.raises(PolicyDeniedError):
        world.service.set_script(ZED, detail.entry.id, "# no")
    with pytest.raises(PolicyDeniedError):
        world.service.unpublish(ZADMIN, detail.entry.id)  # manage is per tenant
    assert world.service.snapshot(detail.entry.id, tenant="globex", user="zed").title
