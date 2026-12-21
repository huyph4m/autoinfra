"""Every route of the API with a valid request, for the authorization and tenancy sweeps."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .conftest import ADMIN, AUTHOR, World, window


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    body: Callable[[World], Any] | None = None
    params: Callable[[World], dict[str, str]] | None = None
    resource: bool = True
    """True when the path names a tenant-owned resource (must be 404 across tenants)."""
    filtered_list: bool = False
    """A list route: it answers 200 with only what the caller may see."""
    view_gated: bool = False
    """A per-instance route: a same-tenant caller who may not view the object gets the
    missing-object 404 (invariant 16), not a 403."""

    def target(self, w: World) -> str:
        ids = {
            "{revision}": w.ids["revision"],
            "{draft}": w.ids["draft"],
            "{topology}": w.ids["topology"],
            "{reservation}": w.ids["reservation"],
            "{sandbox}": w.ids["sandbox_reservation"],
            "{range}": w.ids["range"],
            "{run}": w.ids["run"],
            "{job}": w.ids["job"],
            "{grant}": w.ids["grant"],
            "{component}": w.ids["component"],
        }
        path = self.path
        for key, value in ids.items():
            path = path.replace(key, value)
        if "{integration}" in path:
            path = path.replace("{integration}", _connection_id(w))
        if "{connection}" in path:
            path = path.replace("{connection}", _connection_id(w))
        for key, value in _RBAC_IDS.items():  # objects that never exist: 404s, never data
            path = path.replace(key, value)
        if "{vpn_session}" in path:
            path = path.replace("{vpn_session}", w.ids["grant"])
        if "{definition}" in path:
            path = path.replace("{definition}", _definition_id(w))
        if "{scenario}" in path:
            path = path.replace("{scenario}", _scenario_id(w))
        if "{instance}" in path:
            path = path.replace("{instance}", _instance_id(w))
        if "{entry}" in path:
            path = path.replace("{entry}", _entry_id(w))
        path = path.replace("{asset}", _NO_ASSET).replace("{upload}", _NO_ASSET)
        path = path.replace("{setting_key}", "job_workers")
        path = path.replace("{virtualization_platform}", "vpl_000999")
        path = path.replace("{subnet_id}", "sub_000999")
        path = path.replace("{address_id}", "ipa_000999")
        path = path.replace("{conflict_id}", "ipc_000999")
        path = path.replace("{node}", "dut").replace("{number}", "1")
        return path


_RBAC_IDS = {
    "{rbac_role}": "acme.sample_role",
    "{rbac_assignment}": "rol_000999",
    "{rbac_user}": "usr_000999",
}

_DEFINITION_MANIFEST = {
    "id": "acme-sensor",
    "version": "1.0.0",
    "display_name": "Acme sensor",
    "category": "security",
    "kind": "sensor",
    "ports": [{"id": "mgmt", "type": "management"}],
    "engine": {"name": "simulated", "entry_point": "iac/main.sim.yaml"},
}


def _definition_body(w: World) -> dict[str, Any]:
    return {
        "manifest": _DEFINITION_MANIFEST,
        "files": {"iac/main.sim.yaml": "engine: simulated\n"},
    }


def _definition_id(w: World) -> str:
    """The ID of a registered tenant-a draft (registering is idempotent by package digest)."""
    if "definition" not in w.ids:
        response = w.api.post("/definitions", AUTHOR, _definition_body(w))
        assert response.status_code == 201, response.text
        w.ids["definition"] = response.json()["id"]
    return w.ids["definition"]


def _connection_id(w: World) -> str:
    """The ID of a saved tenant-a connection (created once through the API)."""
    if "connection" not in w.ids:
        response = w.api.post(
            "/connections",
            ADMIN,
            {"name": "table-connection", "connection_type": "simulated"},
        )
        assert response.status_code == 201, response.text
        w.ids["connection"] = response.json()["id"]
    return w.ids["connection"]


def _scenario_id(w: World) -> str:
    """The ID of a blank tenant-a scenario owned by AUTHOR."""
    if "scenario" not in w.ids:
        response = w.api.post("/scenarios", AUTHOR, {"title": "Sweep scenario"})
        assert response.status_code == 201, response.text
        w.ids["scenario"] = response.json()["id"]
    return w.ids["scenario"]


def _instance_id(w: World) -> str:
    """The ID of a launched tenant-a instance owned by AUTHOR (the launch is asynchronous; the
    sweeps only read it or are refused before anything runs)."""
    if "instance" not in w.ids:
        scenario = w.api.post(
            "/scenarios", AUTHOR, {"title": "Instance sweep", "topology": w.document}
        )
        assert scenario.status_code == 201, scenario.text
        sid = scenario.json()["id"]
        assert w.api.post(f"/scenarios/{sid}/submit", AUTHOR, {}).status_code == 200
        assert w.api.post(f"/scenarios/{sid}/approve", AUTHOR, {}).status_code == 200
        launched = w.api.post(
            "/instances", AUTHOR, {"scenario_id": sid, "window": window(w.env, days=5)}
        )
        assert launched.status_code == 202, launched.text
        w.ids["instance"] = launched.json()["instance"]["id"]
    return w.ids["instance"]


_NO_ASSET = "ast_999999"  # never exists: a 404 for a member, a 403 for a caller without rights


def _entry_id(w: World) -> str:
    """The ID of a private tenant-a library entry owned by AUTHOR (published once)."""
    if "entry" not in w.ids:
        scenario = w.api.post(
            "/scenarios", AUTHOR, {"title": "Entry sweep", "topology": w.document}
        )
        assert scenario.status_code == 201, scenario.text
        sid = scenario.json()["id"]
        assert w.api.post(f"/scenarios/{sid}/submit", AUTHOR, {}).status_code == 200
        assert w.api.post(f"/scenarios/{sid}/approve", AUTHOR, {}).status_code == 200
        made = w.api.post(
            "/knowledge/entries",
            AUTHOR,
            {"scenario_id": sid, "title": "Sweep entry", "category": "detection"},
        )
        assert made.status_code == 201, made.text
        w.ids["entry"] = made.json()["id"]
    return w.ids["entry"]


def _doc(w: World) -> dict[str, Any]:
    return {"topology": w.document}


ROUTES: tuple[Route, ...] = (
    # knowledge center
    Route("GET", "/knowledge/entries", resource=False, filtered_list=True),
    Route("GET", "/knowledge/entries/counts", resource=False),
    Route(
        "POST",
        "/knowledge/entries",
        lambda w: {"scenario_id": "scn_999999", "title": "T", "category": "detection"},
        resource=False,
    ),
    Route("GET", "/knowledge/entries/{entry}"),
    Route("DELETE", "/knowledge/entries/{entry}"),
    Route("GET", "/knowledge/entries/{entry}/versions"),
    Route("GET", "/knowledge/entries/{entry}/versions/{number}"),
    Route(
        "PUT",
        "/knowledge/entries/{entry}/draft",
        lambda w: {"title": "T", "category": "detection"},
    ),
    Route("POST", "/knowledge/entries/{entry}/publish", lambda w: {}),
    Route("PUT", "/knowledge/entries/{entry}/related", lambda w: {"related_entry_ids": []}),
    Route("POST", "/knowledge/entries/{entry}/versions", lambda w: {"title": "T", "category": "x"}),
    Route("PUT", "/knowledge/entries/{entry}/sharing", lambda w: {"audience": "tenant"}),
    Route("POST", "/knowledge/entries/{entry}/unpublish", lambda w: {}),
    Route("POST", "/knowledge/entries/{entry}/republish", lambda w: {}),
    Route("PUT", "/knowledge/entries/{entry}/script", lambda w: {"markdown": "# x"}),
    Route("GET", "/knowledge/entries/{entry}/script"),
    Route("GET", "/knowledge/entries/{entry}/script/versions"),
    Route("GET", "/knowledge/entries/{entry}/script/versions/{number}"),
    Route("PUT", "/knowledge/entries/{entry}/video", lambda w: {"url": "https://v.example.org/x"}),
    Route("DELETE", "/knowledge/entries/{entry}/video"),
    Route(
        "POST",
        "/knowledge/entries/{entry}/uploads",
        lambda w: {
            "kind": "attachment",
            "name": "a.pdf",
            "declared_type": "application/pdf",
            "size": 10,
        },
    ),
    Route("PUT", "/knowledge/uploads/{upload}", params=lambda w: {"offset": "0"}),
    Route("POST", "/knowledge/uploads/{upload}/complete", lambda w: {}),
    Route("DELETE", "/knowledge/uploads/{upload}"),
    Route("GET", "/knowledge/entries/{entry}/assets"),
    Route("GET", "/knowledge/entries/{entry}/assets/{asset}"),
    Route("DELETE", "/knowledge/entries/{entry}/assets/{asset}"),
    Route("POST", "/knowledge/entries/{entry}/use", lambda w: {}),
    Route(
        "POST",
        "/knowledge/entries/{entry}/launch",
        lambda w: {"window": window(w.env, days=6)},
    ),
    # scenarios
    Route("GET", "/scenarios", resource=False),
    Route("POST", "/scenarios", lambda w: {"title": "Table scenario"}, resource=False),
    Route("POST", "/scenarios/import", lambda w: {"package": "kind: x\n"}, resource=False),
    Route("GET", "/scenarios/{scenario}"),
    Route("PATCH", "/scenarios/{scenario}", lambda w: {"title": "Renamed"}),
    Route("DELETE", "/scenarios/{scenario}"),
    Route(
        "PUT",
        "/scenarios/{scenario}/draft",
        lambda w: {"topology": w.document, "expected_version": 1},
    ),
    Route("PUT", "/scenarios/{scenario}/layout", lambda w: {"layout": {}}),
    Route("GET", "/scenarios/{scenario}/diagnostics"),
    Route("GET", "/scenarios/{scenario}/revisions"),
    Route("GET", "/scenarios/{scenario}/diff"),
    Route("GET", "/scenarios/{scenario}/export"),
    Route("POST", "/scenarios/{scenario}/submit", lambda w: {}),
    Route("POST", "/scenarios/{scenario}/withdraw"),
    Route("POST", "/scenarios/{scenario}/approve", lambda w: {}),
    Route("POST", "/scenarios/{scenario}/reject", lambda w: {}),
    Route("POST", "/scenarios/{scenario}/duplicate", lambda w: {}),
    Route("POST", "/scenarios/{scenario}/transfer", lambda w: {"new_owner": "someone"}),
    Route("PUT", "/scenarios/{scenario}/sharing", lambda w: {}),
    Route("POST", "/scenarios/{scenario}/archive"),
    Route("POST", "/scenarios/{scenario}/restore"),
    # governance and catalog
    Route("GET", "/policy", resource=False),
    Route("GET", "/audit", resource=False),
    Route("GET", "/catalog/components", resource=False),
    Route("GET", "/catalog/components/{component}", resource=False),
    # scenario templates (T51, T63)
    Route("GET", "/templates", resource=False),
    Route("GET", "/templates/inline-dut", resource=False),
    Route("POST", "/templates/inline-dut/deprecate", lambda w: {}, resource=False),
    Route("POST", "/templates/inline-dut/preview", lambda w: {}, resource=False),
    Route("POST", "/templates/inline-dut/scenarios", lambda w: {}, resource=False),
    Route("GET", "/catalog/templates", resource=False),
    Route("GET", "/catalog/templates/inline-dut", resource=False),
    Route("POST", "/catalog/templates/inline-dut/instantiate", lambda w: {}, resource=False),
    # topologies
    Route("POST", "/topologies/validate", _doc, resource=False),
    Route("POST", "/topologies", _doc, resource=False),
    Route("GET", "/topologies", resource=False),
    Route("GET", "/topologies/{topology}/revisions"),
    Route("POST", "/topologies/{topology}/revisions", _doc),
    Route("GET", "/revisions/{revision}"),
    Route("PUT", "/revisions/{draft}", _doc),
    Route("GET", "/revisions/{revision}/diagnostics"),
    Route("POST", "/revisions/{draft}/approve", lambda w: {}),
    Route("POST", "/revisions/{draft}/reject", lambda w: {}),
    Route("GET", "/revisions/{revision}/diff", params=lambda w: {"against": w.ids["revision"]}),
    # reservations
    Route(
        "POST",
        "/reservations",
        lambda w: {"revision_id": w.ids["revision"], "window": window(w.env, days=3)},
    ),
    Route("GET", "/reservations", resource=False, filtered_list=True),
    Route("GET", "/reservations/{reservation}"),
    Route("GET", "/reservations/{reservation}/plan"),
    Route("POST", "/reservations/{reservation}/approve"),
    Route("POST", "/reservations/{reservation}/reject", lambda w: {"reason": "no"}),
    Route(
        "POST",
        "/reservations/{reservation}/extend",
        lambda w: {"new_end": "2026-01-02T08:00:00Z"},
    ),
    Route("POST", "/reservations/{reservation}/cancel"),
    # ranges and jobs
    Route("POST", "/ranges", lambda w: {"reservation_id": w.ids["reservation"]}),
    Route("GET", "/ranges", resource=False, filtered_list=True),
    Route("GET", "/ranges/{range}"),
    Route("POST", "/ranges/{range}/reset"),
    Route("POST", "/ranges/{range}/teardown", lambda w: {}),
    Route("POST", "/ranges/{range}/reconcile"),
    Route("GET", "/jobs/{job}"),
    # test cases
    Route("GET", "/testcases", resource=False),
    Route("GET", "/testcases/tcs_ipsBaselineHttp", resource=False),
    Route(
        "POST",
        "/testcases/tcs_ipsBaselineHttp/resolve",
        lambda w: {"reservation_id": w.ids["reservation"]},
    ),
    # runs and evidence
    Route(
        "POST",
        "/runs",
        lambda w: {"stimulus_plan_id": w.ids["plan"], "range_id": w.ids["range"]},
    ),
    Route("GET", "/runs", resource=False, filtered_list=True),
    Route("GET", "/runs/{run}"),
    Route(
        "POST",
        "/runs/{run}/approve",
        lambda w: {"role": "template_owner", "manifest_hash": "sha256:" + "0" * 64},
    ),
    Route("POST", "/runs/{run}/start"),
    Route("POST", "/runs/{run}/stop", lambda w: {"reason": "test"}),
    Route("GET", "/runs/{run}/timeline"),
    Route("GET", "/runs/{run}/evidence"),
    Route("GET", "/runs/{run}/scorecard"),
    Route("GET", "/runs/{run}/evidence/export"),
    Route("POST", "/runs/{run}/evidence/recover", lambda w: {"reason": "store restored"}),
    # access
    Route(
        "POST",
        "/reservations/{sandbox}/access-grants",
        lambda w: {"protocol": "wireguard", "targets": ["seg-1"]},
    ),
    Route("GET", "/reservations/{sandbox}/access-grants"),
    Route("GET", "/access-grants/{grant}/config"),
    Route("DELETE", "/access-grants/{grant}"),
    Route(
        "POST",
        "/reservations/{sandbox}/emergency-disconnect",
        lambda w: {"reason": "test"},
    ),
    Route("GET", "/reservations/{sandbox}/quarantine"),
    Route(
        "POST",
        "/reservations/{sandbox}/quarantine/lift",
        lambda w: {"reason": "test"},
    ),
    # node definitions: catalog.view (or a definition permission) to enter; registering,
    # submitting, deprecating and exporting need definition.manage, approving definition.approve
    Route("GET", "/definitions", resource=False),
    Route("GET", "/definitions/palette", resource=False),
    Route("POST", "/definitions", _definition_body, resource=False),
    Route("POST", "/definitions/import", lambda w: {}, resource=False),
    Route("GET", "/definitions/{definition}"),
    Route("GET", "/definitions/{definition}/icon"),
    Route("GET", "/definitions/{definition}/readme"),
    Route("GET", "/definitions/{definition}/export"),
    Route("POST", "/definitions/{definition}/submit"),
    Route("POST", "/definitions/{definition}/approve"),
    Route("POST", "/definitions/{definition}/deprecate", lambda w: {}),
    # connections (T46): use (or manage) to enter; changing needs manage; a use-only caller
    # selects and sees name and type only
    Route("GET", "/connection-types", resource=False),
    Route("GET", "/connections", resource=False, filtered_list=True),
    Route(
        "POST",
        "/connections",
        lambda w: {"name": "swept", "connection_type": "simulated"},
        resource=False,
    ),
    Route("GET", "/connections/{connection}"),
    Route("PATCH", "/connections/{connection}", lambda w: {"description": "x"}),
    Route("DELETE", "/connections/{connection}"),
    Route("POST", "/connections/{connection}/disable"),
    Route("POST", "/connections/{connection}/enable"),
    Route("POST", "/connections/{connection}/test"),
    Route("POST", "/connections/{connection}/rotate"),
    Route("POST", "/connections/{connection}/select"),
    Route("GET", "/connections/{connection}/usage"),
    # integration health (T50): view (or manage) to read; check now and maintenance need manage.
    # An integration of a connection is addressed by the connection's ID.
    Route("GET", "/integrations", resource=False, filtered_list=True),
    Route("GET", "/integrations/{integration}"),
    Route("GET", "/integrations/{integration}/history"),
    Route("POST", "/integrations/{integration}/check"),
    Route("PUT", "/integrations/{integration}/maintenance", lambda w: {"enabled": False}),
    # instances (T53): launch needs reservation.create; everything on an instance is checked
    # against its reservation after the lookup, so a foreign or missing instance is one 404.
    # A same-tenant caller who may not view an instance gets that same 404, never a 403
    # (invariant 16): the per-instance routes are `view_gated`, and the 403 sweep expects 404.
    Route("GET", "/instances", resource=False, filtered_list=True),
    Route(
        "POST",
        "/instances",
        lambda w: {"scenario_id": _scenario_id(w), "window": window(w.env, days=6)},
        resource=False,
    ),
    Route("GET", "/instances/{instance}", view_gated=True),
    Route("GET", "/instances/{instance}/status", view_gated=True),
    Route("GET", "/instances/{instance}/events", view_gated=True),
    Route("GET", "/instances/{instance}/stream", view_gated=True),
    Route("GET", "/instances/{instance}/executions", view_gated=True),
    Route("GET", "/instances/{instance}/access", view_gated=True),
    Route("POST", "/instances/{instance}/access/{grant}/revoke", lambda w: {}, view_gated=True),
    Route("POST", "/instances/{instance}/suspend", view_gated=True),
    Route("POST", "/instances/{instance}/resume", view_gated=True),
    Route("POST", "/instances/{instance}/reset", view_gated=True),
    Route("POST", "/instances/{instance}/nodes/{node}/redeploy", view_gated=True),
    Route(
        "POST",
        "/instances/{instance}/extend",
        lambda w: {"new_end": "2027-01-01T00:00:00Z"},
        view_gated=True,
    ),
    Route("POST", "/instances/{instance}/teardown", lambda w: {}, view_gated=True),
    Route(
        "POST",
        "/instances/{instance}/force-cleanup",
        lambda w: {"reason": "stuck", "confirm": _instance_id(w)},
        view_gated=True,
    ),
    Route("PUT", "/instances/{instance}/sharing", lambda w: {"users": []}, view_gated=True),
    # VPN sessions (T56): vpn.session.view reads, vpn.session.revoke revokes
    Route("GET", "/vpn/sessions", resource=False, filtered_list=True),
    Route("GET", "/vpn/sessions/{vpn_session}"),
    Route("POST", "/vpn/sessions/{vpn_session}/revoke", lambda w: {"reason": "sweep"}),
    # operations dashboard (T59): dashboard.view reads summary and stream
    Route("GET", "/dashboard", resource=False),
    Route("GET", "/dashboard/stream", resource=False),
    # dashboard (T59): dashboard.view reads summary and stream (tenant-scoped)
    Route("GET", "/dashboard", resource=False),
    Route("GET", "/dashboard/stream", resource=False),
    # roles and assignments (T48): role.view reads, role.manage changes custom roles,
    # role.assign assigns. Absent objects stand in for the ids: a foreign or missing object is
    # the same 404. The caller's own /auth/me/effective-permissions is a session route.
    Route("GET", "/rbac/permissions", resource=False),
    Route("GET", "/rbac/roles", resource=False),
    Route(
        "POST",
        "/rbac/roles",
        lambda w: {"id": "acme.sample_role", "permissions": ["catalog.view"]},
        resource=False,
    ),
    Route("GET", "/rbac/roles/{rbac_role}"),
    Route("PUT", "/rbac/roles/{rbac_role}", lambda w: {"description": "x"}, resource=False),
    Route("DELETE", "/rbac/roles/{rbac_role}", resource=False),
    Route("GET", "/rbac/roles/{rbac_role}/versions"),
    Route("GET", "/rbac/assignments", resource=False),
    Route(
        "POST",
        "/rbac/assignments",
        lambda w: {"user_id": "usr_000999", "role": "viewer"},
        resource=False,
    ),
    Route("GET", "/rbac/assignments/{rbac_assignment}"),
    Route("DELETE", "/rbac/assignments/{rbac_assignment}"),
    Route("GET", "/rbac/users/{rbac_user}/effective-permissions"),
    # platform settings (T70): settings.view reads, settings.manage (approver-grade) writes
    Route("GET", "/settings", resource=False),
    Route("GET", "/settings/status", resource=False),
    Route("GET", "/settings/{setting_key}", resource=False),
    Route("PUT", "/settings/{setting_key}", lambda w: {"value": 4}, resource=False),
    Route("DELETE", "/settings/{setting_key}", resource=False),
    # virtualization platforms & monitoring (T75, T76): virtualization.view reads,
    # virtualization.manage writes
    Route("GET", "/virtualization/platform-types", resource=False),
    Route("GET", "/virtualization/platforms", resource=False),
    Route("GET", "/virtualization/platforms/{virtualization_platform}"),
    Route("GET", "/virtualization/summary", resource=False),
    Route("GET", "/virtualization/tree", resource=False),
    Route("GET", "/virtualization/hosts", resource=False),
    Route("GET", "/virtualization/datastores", resource=False),
    Route("GET", "/virtualization/vms", resource=False),
    Route("GET", "/virtualization/utilization", resource=False),
    Route("GET", "/virtualization/issues", resource=False),
    Route("GET", "/virtualization/events", resource=False),
    Route("GET", "/virtualization/stream", resource=False),
    Route(
        "POST",
        "/virtualization/probe",
        lambda w: {"endpoint": "vc.lab.internal", "credential_ref": "secret://vcenter/lab"},
        resource=False,
    ),
    Route(
        "POST",
        "/virtualization/platforms",
        lambda w: {"name": "Lab vCenter", "connection_id": "con_000999"},
        resource=False,
    ),
    Route(
        "PATCH",
        "/virtualization/platforms/{virtualization_platform}",
        lambda w: {"name": "Renamed vCenter"},
        resource=False,
    ),
    Route(
        "POST",
        "/virtualization/platforms/{virtualization_platform}/test",
        lambda w: {},
        resource=False,
    ),
    Route(
        "POST",
        "/virtualization/platforms/{virtualization_platform}/enable",
        lambda w: {},
        resource=False,
    ),
    Route(
        "POST",
        "/virtualization/platforms/{virtualization_platform}/disable",
        lambda w: {},
        resource=False,
    ),
    Route(
        "POST",
        "/virtualization/platforms/{virtualization_platform}/poll",
        lambda w: {},
        resource=False,
    ),
    Route(
        "DELETE",
        "/virtualization/platforms/{virtualization_platform}",
        resource=False,
    ),
    # virtualization networking & core IPAM
    Route("GET", "/virtualization/networks", resource=False),
    Route("GET", "/virtualization/ipam/summary", resource=False),
    Route("GET", "/virtualization/ipam/subnets", resource=False),
    Route(
        "POST",
        "/virtualization/ipam/subnets",
        lambda w: {"name": "Sweep Subnet", "cidr": "10.99.0.0/24"},
        resource=False,
    ),
    Route(
        "PATCH",
        "/virtualization/ipam/subnets/{subnet_id}",
        lambda w: {"description": "updated"},
        resource=False,
    ),
    Route("DELETE", "/virtualization/ipam/subnets/{subnet_id}", resource=False),
    Route(
        "POST",
        "/virtualization/ipam/subnets/{subnet_id}/split",
        lambda w: {"target_prefix": 25},
        resource=False,
    ),
    Route(
        "POST",
        "/virtualization/ipam/calculator",
        lambda w: {"cidr": "10.99.0.0/24", "split_prefix": 25},
        resource=False,
    ),
    Route("GET", "/virtualization/ipam/addresses", resource=False),
    Route(
        "PATCH",
        "/virtualization/ipam/addresses/{address_id}",
        lambda w: {"description": "updated"},
        resource=False,
    ),
    Route("POST", "/virtualization/ipam/scan", lambda w: {}, resource=False),
    Route("GET", "/virtualization/ipam/conflicts", resource=False),
    Route(
        "POST",
        "/virtualization/ipam/conflicts/{conflict_id}/resolve",
        lambda w: {"action": "acknowledge", "note": "checked"},
        resource=False,
    ),
    Route("GET", "/virtualization/ipam/user-ranges", resource=False),
    Route(
        "POST",
        "/virtualization/ipam/user-ranges/auto-assign",
        lambda w: {"user": "sweep-user", "tenant": "tenant-a"},
        resource=False,
    ),
    # instance OS customization reports & custom nodes
    Route("GET", "/instances/{instance}/customizations", view_gated=True),
    Route("GET", "/custom-nodes", resource=False, filtered_list=True),
    Route(
        "POST",
        "/custom-nodes",
        lambda w: {
            "definition_id": "acme-custom-vm",
            "display_name": "Acme Custom VM",
            "category": "compute",
            "kind": "vm",
            "customization_mode": "pre_script",
            "pre_script": {"interpreter": "bash", "script": "echo ready"},
        },
        resource=False,
    ),
    Route(
        "POST",
        "/custom-nodes/validate-script",
        lambda w: {"os_family": "linux", "interpreter": "bash", "script": "echo ok"},
        resource=False,
    ),
    Route(
        "POST",
        "/custom-nodes/ai-plan-preview",
        lambda w: {
            "os_family": "linux",
            "instruction": "Install nginx and allow port 8080",
        },
        resource=False,
    ),
    Route("GET", "/custom-nodes/{definition}"),
    Route(
        "POST",
        "/custom-nodes/{definition}/simulate-run",
        lambda w: {"node_name": "preview-vm"},
    ),
)

PUBLIC_PATHS = frozenset({"/health"})
