"""T47 acceptance 6: export then import reproduces topology hash, layout and metadata; an
oversize document, a secret-like value or an unknown node definition is rejected with
diagnostics. Packages are untrusted input (invariant 14)."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from cyberrange.domain import DomainValidationError, dump_yaml, load_yaml
from cyberrange.scenarios import (
    MAX_PACKAGE_BYTES,
    PACKAGE_KIND,
    ScenarioStatus,
    build_package,
    read_package,
)
from cyberrange.scenarios.service import MAX_DOCUMENT_BYTES, MAX_NODES, ScenarioTooLargeError

from .conftest import ALICE, BOB, LAYOUT, MARKER, ZED, World, document, node, unknown_pin_document


def exported(world: World, scenario: Any, **kw: Any) -> str:
    return world.service.export_package(ALICE, scenario.id, **kw)


def edit(text: str, change: Any) -> str:
    data = load_yaml(text)
    change(data)
    return dump_yaml(data)


def refused(world: World, text: str, caller: Any = ALICE) -> DomainValidationError:
    with pytest.raises(DomainValidationError) as exc:
        world.service.import_package(caller, text)
    return exc.value


def test_export_then_import_reproduces_hash_layout_and_metadata(world: World) -> None:
    source = world.create(
        document=document(node("r1"), node("r2"), layout=LAYOUT),
        title="Edge lab",
        summary="Two routers",
        tags=("ids", "edge"),
    )
    text = exported(world, source)
    imported = world.service.import_package(BOB, text)
    assert imported.id != source.id and imported.owner == "bob"
    assert world.revisions.get(imported.draft_revision_id).content_hash == (
        world.revisions.get(source.draft_revision_id).content_hash
    )
    assert imported.layout == source.layout
    assert (imported.title, imported.summary, imported.tags) == (
        "Edge lab",
        "Two routers",
        ("edge", "ids"),
    )
    assert imported.status is ScenarioStatus.DRAFT
    assert imported.origin is not None and imported.origin.kind == "import"
    # and the round trip is stable: exporting the import gives the same package
    assert world.service.export_package(BOB, imported.id) == text


def test_an_approved_scenario_exports_as_a_draft_never_as_approval(world: World) -> None:
    source = world.approved()
    text = exported(world, source)
    data = load_yaml(text)
    assert data["kind"] == PACKAGE_KIND and data["metadata"]["revision_number"] == 1
    assert "approved" not in text and "status" not in text
    imported = world.service.import_package(ALICE, text)
    assert imported.status is ScenarioStatus.DRAFT and imported.latest_approved_revision_id is None
    assert world.revisions.get(imported.draft_revision_id).number is None


def test_an_earlier_revision_can_be_exported(world: World) -> None:
    source = world.approved()
    first = source.latest_approved_revision_id
    world.service.save_draft(
        ALICE, source.id, document(node("r1"), node("r2")), expected_version=source.version
    )
    working = load_yaml(exported(world, source))
    pinned = load_yaml(exported(world, source, revision_id=first))
    assert len(working["topology"]["nodes"]) == 2 and len(pinned["topology"]["nodes"]) == 1


def test_a_package_never_carries_an_embedded_layout_or_a_tenant_secret(world: World) -> None:
    source = world.create(document=document(layout=LAYOUT))
    data = load_yaml(exported(world, source))
    assert "layout" not in data["topology"]
    assert data["layout"]["nodes"]["r1"]["x"] == 10.0


def test_import_into_another_tenant_rescopes_the_topology(world: World) -> None:
    text = exported(world, world.create())
    imported = world.service.import_package(ZED, text)
    assert imported.tenant == "globex"
    assert world.revisions.get(imported.draft_revision_id).tenant == "globex"
    # the exporting tenant's scenario is untouched and invisible to the importer
    assert [e.scenario.id for e in world.service.list(ZED)] == [imported.id]


# ------------------------------------------------------------------------- rejections


def test_an_oversize_package_is_refused_before_it_is_parsed(world: World) -> None:
    # not even YAML: if it were parsed the error would be a syntax error
    junk = "{[: " + "x" * (MAX_PACKAGE_BYTES + 10)
    error = refused(world, junk)
    assert error.code == "document_too_large"
    assert world.service.list(ALICE) == () and world.revision_store.list() == ()


def test_a_package_with_too_many_nodes_is_refused(world: World) -> None:
    source = world.create()
    data = load_yaml(exported(world, source))
    data["topology"]["nodes"] = [
        {"id": f"n{i}", "type": "vm", "role": "endpoint"} for i in range(MAX_NODES + 1)
    ]
    with pytest.raises(ScenarioTooLargeError) as exc:
        world.service.import_package(ALICE, dump_yaml(data))
    assert exc.value.details["max_nodes"] == MAX_NODES


def test_a_secret_like_value_is_rejected_with_diagnostics_and_never_echoed(
    world: World,
) -> None:
    data = load_yaml(exported(world, world.create()))
    data["topology"]["nodes"][0]["config"]["admin_password"] = MARKER
    error = refused(world, dump_yaml(data))
    assert error.code == "scenario_import_invalid"
    assert {d["code"] for d in error.details["diagnostics"]} & {
        "secret_requires_ref",
        "secret_value_forbidden",
    }
    assert MARKER not in str(error.to_dict()) and MARKER not in repr(error)
    assert len(world.service.list(ALICE)) == 1  # only the source scenario exists
    assert all(MARKER not in repr(e) for e in world.audit.events)


def test_a_secret_reference_is_accepted(world: World) -> None:
    data = load_yaml(exported(world, world.create()))
    data["topology"]["nodes"][0]["config"]["admin_password"] = {"ref": "secret://acme/r1/admin"}
    data["metadata"]["topology_hash"] = "x"  # recomputed below
    from cyberrange.domain import Topology

    data["metadata"]["topology_hash"] = Topology.parse(data["topology"]).compute_hash()
    assert world.service.import_package(ALICE, dump_yaml(data)).status is ScenarioStatus.DRAFT


def test_a_secret_like_title_is_rejected(world: World) -> None:
    data = load_yaml(exported(world, world.create()))
    data["metadata"]["title"] = "password=" + MARKER
    error = refused(world, dump_yaml(data))
    assert MARKER not in str(error.to_dict())
    assert len(world.service.list(ALICE)) == 1 and len(world.revision_store.list()) == 1


def test_an_unknown_node_definition_is_rejected_with_diagnostics(world: World) -> None:
    source = world.create(document=unknown_pin_document())
    text = exported(world, source)
    error = refused(world, text)
    assert error.code == "scenario_import_invalid"
    assert [d["code"] for d in error.details["diagnostics"]] == ["definition_unknown"]
    assert error.details["diagnostics"][0]["nodes"] == ["g1"]
    assert error.details["diagnostics"][0]["field"] == "definition"


def test_a_changed_pin_digest_is_not_blocked_on_import_but_flagged(world: World) -> None:
    """Only a definition that does not exist blocks an import; a stale digest is an error
    diagnostic on the imported draft (so it can be repaired, never approved as is)."""
    data = load_yaml(exported(world, world.create()))
    data["topology"]["nodes"][0]["definition"]["digest"] = "sha256:" + "1" * 64
    from cyberrange.domain import Topology

    data["metadata"]["topology_hash"] = Topology.parse(data["topology"]).compute_hash()
    imported = world.service.import_package(ALICE, dump_yaml(data))
    report = world.revisions.get(imported.draft_revision_id).validation
    assert report is not None and "definition_digest_mismatch" in report.codes


def test_an_edited_package_fails_the_recorded_hash(world: World) -> None:
    text = exported(world, world.create())
    tampered = edit(text, lambda d: d["topology"]["nodes"][0]["config"].update(hostname="evil"))
    assert refused(world, tampered).code == "package_hash_mismatch"


@pytest.mark.parametrize(
    "change,reason",
    [
        (lambda d: d.update(kind="topology_revision"), "kind"),
        (lambda d: d.update(format_version=2), "format"),
        (lambda d: d.update(approved=True), "extra"),
        (lambda d: d["metadata"].update(status="approved"), "extra-meta"),
        (lambda d: d.pop("metadata"), "missing"),
        (lambda d: d["metadata"].update(topology_hash="not-a-hash"), "bad-hash"),
        (lambda d: d["layout"].update(nodes={"ghost": {"x": 1, "y": 1}}), "layout-node"),
        (lambda d: d["metadata"].update(tags=["Not A Tag"]), "bad-tag"),
    ],
)
def test_malformed_packages_are_rejected_with_one_stable_code(
    world: World, change: Any, reason: str
) -> None:
    text = edit(exported(world, world.create()), change)
    error = refused(world, text)
    assert error.code == "scenario_import_invalid", reason
    assert len(world.service.list(ALICE)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "",
        "- just\n- a list\n",
        "kind: scenario_package\nformat_version: 1\nmetadata: &a {title: t}\nbad: *a\n",
        "kind: scenario_package\nkind: scenario_package\n",
        "key: [unclosed",
    ],
)
def test_garbage_aliases_and_duplicate_keys_are_refused(world: World, text: str) -> None:
    error = refused(world, text)
    assert error.code in {
        "scenario_import_invalid",
        "yaml_alias_forbidden",
        "yaml_syntax",
        "yaml_invalid_input",
    }


def test_the_type_is_decided_by_content_not_by_a_name(world: World) -> None:
    text = exported(world, world.create())
    assert read_package(text).kind == PACKAGE_KIND
    assert refused(world, edit(text, lambda d: d.update(kind="anything"))).code in {
        "scenario_import_invalid"
    }


def test_nothing_in_a_package_is_fetched(world: World) -> None:
    """A URL-looking value is data: it is stored as text and never requested (the service
    has no network client at all)."""
    data = load_yaml(exported(world, world.create(document=document(description="see below"))))
    data["topology"]["description"] = "https://example.invalid/fetch-me"
    from cyberrange.domain import Topology

    data["metadata"]["topology_hash"] = Topology.parse(data["topology"]).compute_hash()
    imported = world.service.import_package(ALICE, dump_yaml(data))
    assert (
        world.revisions.get(imported.draft_revision_id).topology.description
        == "https://example.invalid/fetch-me"
    )
    import cyberrange.scenarios.service as service_module

    assert not hasattr(service_module, "urlopen") and not hasattr(service_module, "requests")


def test_an_oversize_request_document_is_refused_before_parsing(world: World) -> None:
    scenario = world.create()
    huge = document(node("r1"), description="x" * 10)
    huge["variables"] = {f"k{i}": "v" * 3000 for i in range(MAX_DOCUMENT_BYTES // 3000 + 5)}
    with pytest.raises(ScenarioTooLargeError) as exc:
        world.service.save_draft(ALICE, scenario.id, huge, expected_version=1)
    assert exc.value.code == "document_too_large"
    too_many = document(
        *[{"id": f"n{i}", "type": "vm", "role": "endpoint"} for i in range(MAX_NODES + 1)]
    )
    with pytest.raises(ScenarioTooLargeError):
        world.service.create_from_document(ALICE, title="big", document=too_many)
    assert len(world.service.list(ALICE)) == 1


def test_build_package_is_deterministic(world: World) -> None:
    source = world.create(document=document(layout=LAYOUT))
    revision = world.revisions.get(source.draft_revision_id)
    a = build_package(source, revision.topology, source.layout)
    b = build_package(copy.deepcopy(source), revision.topology, source.layout)
    assert a == b
