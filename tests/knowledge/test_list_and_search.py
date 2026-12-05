"""T55 acceptance 7 (service half): filtered by category, product and tag, tenant- and
permission-scoped, in a stable order; the searchable text covers title, tags, summary and
script. (Free-text ``q`` and pagination are exercised through the API.)"""

from __future__ import annotations

import pytest

from cyberrange.domain import PolicyDeniedError
from cyberrange.knowledge import EntryAudience, EntrySharing, EntryStatus
from cyberrange.scenarios import Right

from .conftest import ADMIN, ALICE, BOB, NOPERM, VEE, ZED, World

TENANT_USE = EntrySharing(audience=EntryAudience.TENANT, right=Right.USE)


@pytest.fixture
def library(world: World) -> dict[str, str]:
    ids = {}
    for key, kwargs in {
        "zeta": {
            "title": "Zeta firewall",
            "category": "network",
            "products": ["acme-fw"],
            "tags": [],
        },
        "alpha": {
            "title": "alpha IPS",
            "category": "detection",
            "products": ["acme-ips", "acme-fw"],
            "tags": ["inline", "ips"],
        },
        "alpha2": {
            "title": "Alpha IPS",
            "category": "detection",
            "products": ["acme-ips"],
            "tags": [],
        },
        "mid": {
            "title": "Middle",
            "category": "network",
            "tags": ["inline"],
            "products": [],
            "summary": "needle",
        },
    }.items():
        ids[key] = world.publish(
            ALICE, sharing=TENANT_USE, script=f"script of {key}", **kwargs
        ).entry.id
    return ids


def titles(rows) -> list[str]:  # type: ignore[no-untyped-def]
    return [r.version.metadata.title for r in rows]


def test_default_order_is_title_case_insensitive_then_id(
    world: World, library: dict[str, str]
) -> None:
    rows = world.service.list(BOB)
    assert titles(rows) == ["alpha IPS", "Alpha IPS", "Middle", "Zeta firewall"]
    assert [r.entry.id for r in rows[:2]] == [library["alpha"], library["alpha2"]]  # tie: by id
    assert [r.entry.id for r in world.service.list(BOB)] == [r.entry.id for r in rows]


def test_filters_narrow_by_category_product_and_tag(world: World, library: dict[str, str]) -> None:
    service = world.service
    assert titles(service.list(BOB, category="network")) == ["Middle", "Zeta firewall"]
    assert titles(service.list(BOB, product="acme-fw")) == ["alpha IPS", "Zeta firewall"]
    assert titles(service.list(BOB, tag="inline")) == ["alpha IPS", "Middle"]
    assert titles(service.list(BOB, category="detection", product="acme-ips", tag="ips")) == [
        "alpha IPS"
    ]
    assert service.list(BOB, category="no-such") == ()
    assert service.list(BOB, product="acme-ips", category="network") == ()


def test_the_searchable_text_covers_title_tags_summary_and_script(
    world: World, library: dict[str, str]
) -> None:
    by_id = {r.entry.id: r.text for r in world.service.list(BOB)}
    assert "alpha IPS" in by_id[library["alpha"]] and "inline ips" in by_id[library["alpha"]]
    assert "needle" in by_id[library["mid"]]  # summary
    assert "script of zeta" in by_id[library["zeta"]]  # script text
    world.service.set_script(ALICE, library["zeta"], "now mentions pivot")
    assert "pivot" in {r.entry.id: r.text for r in world.service.list(BOB)}[library["zeta"]]
    assert (
        "script of zeta"
        not in {r.entry.id: r.text for r in world.service.list(BOB)}[library["zeta"]]
    )


def test_a_new_version_changes_what_the_list_shows(world: World, library: dict[str, str]) -> None:
    world.service.new_version(
        ALICE,
        library["zeta"],
        metadata={"title": "Aardvark firewall", "category": "network"},
    )
    assert titles(world.service.list(BOB))[0] == "Aardvark firewall"


def test_the_list_is_scoped_by_tenant_audience_and_status(
    world: World, library: dict[str, str]
) -> None:
    assert world.service.list(ZED) == ()
    world.service.set_sharing(ALICE, library["zeta"], EntrySharing())  # private
    assert library["zeta"] not in {r.entry.id for r in world.service.list(BOB)}
    assert library["zeta"] in {r.entry.id for r in world.service.list(ALICE)}
    assert library["zeta"] in {r.entry.id for r in world.service.list(ADMIN)}  # curator
    world.service.set_sharing(
        ALICE, library["mid"], EntrySharing(audience=EntryAudience.USERS, users=("bob",))
    )
    assert library["mid"] in {r.entry.id for r in world.service.list(BOB)}
    assert library["mid"] not in {r.entry.id for r in world.service.list(VEE)}

    world.service.unpublish(ALICE, library["alpha"])
    assert library["alpha"] not in {r.entry.id for r in world.service.list(BOB)}
    assert library["alpha"] not in {r.entry.id for r in world.service.list(ALICE)}
    unpublished = world.service.list(ALICE, status=EntryStatus.UNPUBLISHED)
    assert [r.entry.id for r in unpublished] == [library["alpha"]]
    assert world.service.list(BOB, status=EntryStatus.UNPUBLISHED) == ()  # no hint for others


def test_the_list_needs_the_view_permission(world: World, library: dict[str, str]) -> None:
    with pytest.raises(PolicyDeniedError):
        world.service.list(NOPERM)
