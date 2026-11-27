"""Catalog routes are the contract the T17 designer consumes: palette and gallery verbatim."""

from __future__ import annotations

import pytest

from cyberrange.catalog import TemplateCatalog

from .conftest import AUTHOR, TRAINEE, TRAINER, Api, Env


def test_the_palette_is_the_catalogs_palette_verbatim(env: Env) -> None:
    served = env.api.get("/catalog/components", AUTHOR).json()
    assert served["items"] == [dict(e) for e in env.services.components.palette()]
    assert served["count"] == len(served["items"]) > 5
    entry = served["items"][0]
    assert {
        "id",
        "display_name",
        "category",
        "icon",
        "node_type",
        "role",
        "selectable",
        "port_types",
        "default_ports",
        "config_schema",
        "images",
        "licence_required",
    } <= set(entry)
    one = env.api.get(f"/catalog/components/{entry['id']}", AUTHOR)
    assert one.status_code == 200 and one.json() == entry


def test_the_gallery_is_the_catalogs_gallery_verbatim(env: Env) -> None:
    served = env.api.get("/catalog/templates", TRAINER).json()
    assert served["items"] == [dict(e) for e in env.services.templates.gallery()]
    entry = served["items"][0]
    assert {"id", "display_name", "category", "description", "safety_class", "variables"} <= set(
        entry
    )
    assert env.api.get(f"/catalog/templates/{entry['id']}", TRAINER).json() == entry


def test_catalog_reads_need_the_catalog_role(api: Api) -> None:
    assert api.get("/catalog/components", TRAINEE).status_code == 403
    assert api.get("/catalog/templates", None).status_code == 401
    assert api.get("/catalog/components/nope", AUTHOR).status_code == 404


@pytest.mark.parametrize("template", [t.id for t in TemplateCatalog.load_default().templates()])
def test_every_template_expands_validates_and_is_approvable_over_http(
    api: Api, template: str
) -> None:
    expanded = api.post(f"/catalog/templates/{template}/instantiate", AUTHOR, {"variables": {}})
    assert expanded.status_code == 200, expanded.text
    body = expanded.json()
    assert body["validation"]["ok"] is True and body["topology"]["tenant"] == "tenant-a"
    created = api.post("/topologies", AUTHOR, {"topology": body["topology"]})
    assert created.status_code == 201 and created.json()["validation"]["ok"] is True
    approved = api.post(f"/revisions/{created.json()['id']}/approve", AUTHOR, {})
    assert approved.status_code == 200 and approved.json()["number"] == 1


def test_instantiation_takes_the_callers_tenant_and_a_name(api: Api) -> None:
    named = api.post(
        "/catalog/templates/inline-dut/instantiate", AUTHOR, {"variables": {}, "name": "mine"}
    ).json()
    assert named["topology"]["name"] == "mine" and named["topology"]["tenant"] == "tenant-a"
    assert (
        api.post(
            "/catalog/templates/inline-dut/instantiate", TRAINEE, {"variables": {}}
        ).status_code
        == 403
    )
    assert (
        api.post("/catalog/templates/nope/instantiate", AUTHOR, {"variables": {}}).status_code
        == 404
    )
