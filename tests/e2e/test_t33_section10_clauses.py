"""T33 item 2: the plan section 10 clauses the T18 scenario tests did not assert.

* 10.1  image, configuration and adapter versions are retained and pinned;
* 10.2  source-address validation and bandwidth limits on grants; the emergency control over
        the served API;
* 10.3  a monitor stops the phase and invalidates the result on path, telemetry, target-health
        or time-sync failure; Atomic Red Team and Caldera act only on range-owned endpoints;
* 10.4  the run stops on a boundary crossing, a target-health breach or an evidence-collection
        failure, and keeps its evidence;
* 10.5  overlapping address space, MTU and NAT are checked (in ``test_t33_site_to_site.py``).

Everything runs on the API composition with simulated backends. Monitor faults are injected
into the run controller's simulated range probe (the same hook ``tests/runs`` uses); the
probe is on the composition root (``Services.probe``, overridable through
``build_services(probe=...)``), so ``probe_of`` reads it there and asserts its type.
"""

from __future__ import annotations

import copy
import io
import zipfile
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from cyberrange.access import GrantStatus, RoutePolicyViolation
from cyberrange.domain import DEFAULT_EPOCH
from cyberrange.runs import SimulatedRangeProbe

from .harness import (
    ADMIN,
    AUTHOR,
    OPERATOR,
    TRAINEE,
    TRAINER,
    World,
    approved_revision,
    assert_clean_world,
    held_reservation,
    provision,
    resolve,
    run_to_completion,
    teardown,
    world,
)
from .test_scenario2_access import COHORT, PEER, open_lab

BASELINE = "tcs_ipsBaselineHttp"
BUNDLE = "tcs_bundleIpsEdr"
CALDERA = "tcs_edrAdversary"
RUN_START = DEFAULT_EPOCH + timedelta(days=1)


def probe_of(w: World) -> SimulatedRangeProbe:
    probe = w.services.probe
    assert isinstance(probe, SimulatedRangeProbe)
    return probe


def at(seconds: int) -> Any:
    """A clock instant ``seconds`` into a run that starts at the reservation window."""
    return RUN_START + timedelta(seconds=seconds)


def ready_lab(w: World, template: str = "inline-dut", case: str = BASELINE, **variables: Any):
    revision = approved_revision(w, template, **variables)
    held = held_reservation(w, revision["id"])
    job = provision(w, held["id"])
    assert job["result"]["state"] == "active", job
    plan = resolve(w, held["id"], case)
    assert plan["status"] == "resolved", plan
    w.clock.set(RUN_START)
    return revision, held, job["result"]["range_id"], plan["plan_id"]


# ------------------------------------------------------------------ 10.1 retained versions


def test_image_configuration_and_adapter_versions_are_retained_and_pinned(tmp_path: Path) -> None:
    """Plan 10.1 evidence: the authored graph and revision (image name:version and node
    configuration), the compiled plan (what was cloned from which image, adapter versions and
    capability hashes) and the run manifest (the revision's content hash, adapters, profiles
    and policy bundle) are all retained, and they agree."""
    with world(tmp_path) as w:
        revision, held, range_id, plan_id = ready_lab(w)
        api = w.api
        nodes = revision["topology"]["nodes"]
        imaged = {
            n["id"]: f"{n['image']['name']}:{n['image']['version']}" for n in nodes if n["image"]
        }
        configured = {n["id"]: n["config"] for n in nodes if n["config"]}
        assert imaged and configured  # the sample topology has both

        # the revision is immutable and keeps both
        stored = w.services.revisions.get(revision["id"])
        assert stored.content_hash == revision["content_hash"]
        assert {n.id: n.config for n in stored.topology.nodes if n.config} == {
            k: dict(v) for k, v in configured.items()
        }

        # the compiled plan clones each imaged node from exactly that image version
        plan = w.services.api_store.get_execution_plan(held["id"])
        assert plan is not None and plan.source_revision.content_hash == stored.content_hash
        cloned = {
            s.target: s.request.parameters["template"]
            for s in plan.steps
            if s.operation == "compute.vm.clone" and "template" in s.request.parameters
        }
        for node, image in imaged.items():
            assert cloned.get(node) == image, (node, cloned)
        summary = api.get(f"/reservations/{held['id']}/plan", TRAINER).json()
        assert summary["source_revision"]["content_hash"] == stored.content_hash
        assert summary["adapters"] and all(
            a["version"] and a["manifest_hash"].startswith("sha256:") for a in summary["adapters"]
        )

        # the run pins the revision hash, adapters, profiles and policy in its signed manifest
        run = run_to_completion(w, range_id, plan_id)
        assert run["result"]["validity"] == "valid"
        manifest = w.services.controller.get(run["id"]).manifest
        assert manifest.topology.content_hash == stored.content_hash
        assert manifest.adapters and all(a.version and a.manifest_hash for a in manifest.adapters)
        assert manifest.profiles and all(p.version for p in manifest.profiles)
        assert manifest.policy.version

        # and the exported evidence package carries that manifest
        archive = api.get(f"/runs/{run['id']}/evidence/export", ADMIN)
        assert archive.status_code == 200
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            names = z.namelist()
            assert any(n.endswith("run_manifest.json") for n in names), names
            body = z.read(next(n for n in names if n.endswith("run_manifest.json"))).decode()
        assert stored.content_hash in body and manifest.adapters[0].name in body
        assert teardown(w, range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


# ------------------------------------------------------------- 10.2 source address, bandwidth


def test_every_grant_is_pinned_to_its_own_source_address(tmp_path: Path) -> None:
    """Source-address validation: the gateway's peer entry accepts only the grant's own
    client address (one host address from the pool, unique per identity), for WireGuard and
    OpenVPN, and the control cannot be switched off."""
    with world(tmp_path) as w:
        lab = open_lab(w)
        grants = [lab.issue(s, ttl_seconds=3600) for s in COHORT]
        assert len({g.client_address for g in grants}) == len(grants)
        for grant in grants:
            assert grant.source_address_validation is True
            address = grant.client_address
            assert address.endswith("/32"), address  # exactly one host
            server = w.services.access.render_config(grant.id, actor="trainee-1").server_text
            assert f"AllowedIPs = {address}" in server
            assert f"only {address} is accepted" in server
            # the client's route list is never what the gateway trusts as a source
            assert server.count("AllowedIPs") == 1
        # it cannot be disabled, not even by constructing a grant that says so
        with pytest.raises(ValueError, match="source-address validation cannot be disabled"):
            type(grants[0]).model_validate(
                {**grants[0].model_dump(), "source_address_validation": False}
            )
        # a different identity never receives another's address on a repeat
        again = lab.issue(COHORT[0], ttl_seconds=3600)
        assert again.id == grants[0].id and again.client_address == grants[0].client_address
        assert teardown(w, lab.range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_bandwidth_limits_are_recorded_enforced_in_the_gateway_peer_and_capped(
    tmp_path: Path,
) -> None:
    with world(tmp_path) as w:
        lab = open_lab(w)
        policy_max = 100  # the access policy's cap (Mbit/s)
        default = lab.issue(COHORT[0], ttl_seconds=3600)
        assert 1 <= default.bandwidth_limit_mbps <= policy_max
        server = w.services.access.render_config(default.id, actor="trainee-1").server_text
        assert f"bandwidth limit {default.bandwidth_limit_mbps} Mbit/s" in server
        # the grant API view carries the limit too
        listing = w.api.get(f"/reservations/{lab.reservation_id}/access-grants", OPERATOR).json()
        assert [g["bandwidth_limit_mbps"] for g in listing["items"]] == [
            default.bandwidth_limit_mbps
        ]

        # asking for more than the cap (or nothing) is refused, audited, and issues nothing
        before = len(w.services.access.grants(lab.reservation_id))
        for bad in (policy_max + 1, 10_000, 0, -5):
            with pytest.raises(RoutePolicyViolation):
                lab.issue(COHORT[1], ttl_seconds=3600, bandwidth_mbps=bad)
        assert len(w.services.access.grants(lab.reservation_id)) == before
        violations = [
            r.event
            for r in w.services.audit.query(tenant="tenant-a", action="access.violation")
            if "access.bandwidth_limit" in str(r.event.details)
        ]
        assert len(violations) == 4
        # a lower, valid limit is honoured exactly
        slow = lab.issue(COHORT[1], ttl_seconds=3600, bandwidth_mbps=5)
        assert slow.bandwidth_limit_mbps == 5
        # the same cap holds through the API (the owner requests their own grant)
        refused = w.api.post(
            f"/reservations/{lab.reservation_id}/access-grants",
            TRAINER,
            {"protocol": "wireguard", "targets": ["seg-1"], "bandwidth_mbps": policy_max + 1},
        )
        assert refused.status_code == 403, refused.text
        assert teardown(w, lab.range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_the_emergency_route_disconnects_users_and_quarantines_the_served_lab(
    tmp_path: Path,
) -> None:
    """Plan 10.2: an emergency control that disconnects users and quarantines a lab without
    deleting diagnostic evidence, here through the API route, not the service method."""
    with world(tmp_path) as w:
        lab = open_lab(w)
        access = w.services.access
        grants = [lab.issue(s, ttl_seconds=3600) for s in COHORT[:2]]
        for grant in grants:
            access.start_session(grant.id, peer_address=PEER, mfa_verified=True)
        inventory_before = w.provider_owned()
        audit_before = w.services.audit.count()
        path = f"/reservations/{lab.reservation_id}/emergency-disconnect"

        trainee = w.api.post(path, TRAINEE, {"reason": "drill"})
        assert trainee.status_code == 403 and access.active_grants(lab.reservation_id)
        done = w.api.post(path, OPERATOR, {"reason": "suspected boundary violation"})
        assert done.status_code == 200, done.text
        body = done.json()
        assert set(body["revoked_grants"]) == {g.id for g in grants}
        assert len(body["ended_sessions"]) == 2 and body["quarantined"] is True
        assert access.active_sessions(lab.reservation_id) == ()
        # nothing of the lab or the audit trail was removed
        assert w.provider_owned() == inventory_before
        assert w.services.audit.count() > audit_before
        # no new access while quarantined; a repeat is a harmless no-op
        quarantined = w.api.post(
            f"/reservations/{lab.reservation_id}/access-grants",
            TRAINER,
            {"protocol": "wireguard", "targets": ["seg-1"]},
        )
        assert quarantined.json()["code"] == "reservation_quarantined"
        again = w.api.post(path, OPERATOR, {"reason": "again"})
        assert again.status_code == 200 and again.json()["revoked_grants"] == []
        assert all(access.get_grant(g.id).status is GrantStatus.REVOKED for g in grants)
        assert teardown(w, lab.range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


# ----------------------------------------- 10.3 / 10.4 monitors stop and invalidate the run

# (label, plan 10 clause, injector, monitor kind, behaviour, end condition)
FAULTS = [
    (
        "path",
        "10.3 path validation / 10.4 boundary crossing",
        lambda p: p.path_violation("gen", "203.0.113.9", at(120)),
        "traffic_path",
        "stop_revoke_isolate",
        "stopped",
    ),
    (
        "target health",
        "10.3 / 10.4 target-health breach",
        lambda p: p.target_outage("target", at(120)),
        "target_health",
        "stop_invalidate",
        "invalid",
    ),
    (
        "telemetry",
        "10.3 telemetry / 10.4 evidence-collection failure",
        lambda p: p.outage("ips_alert", at(100)),
        "telemetry_loss",
        "pause_invalidate",
        "invalid",
    ),
    (
        "time sync",
        "10.3 time synchronization",
        lambda p: p.drift("flow", 9.0, at(100)),
        "clock_drift",
        "pause_invalidate",
        "invalid",
    ),
]


@pytest.mark.parametrize(
    ("label", "clause", "inject", "kind", "behaviour", "end"),
    FAULTS,
    ids=[f[0] for f in FAULTS],
)
def test_a_monitor_stops_the_run_invalidates_it_and_keeps_the_evidence(
    tmp_path: Path, label: str, clause: str, inject: Any, kind: str, behaviour: str, end: str
) -> None:
    with world(tmp_path) as w:
        _, held, range_id, plan_id = ready_lab(w)
        inject(probe_of(w))
        run = run_to_completion(w, range_id, plan_id)
        api = w.api

        # the run ended early, closed, and is never reported valid
        assert run["state"] == "closed" and run["end_condition"] == end, (clause, run)
        assert run["result"]["validity"] == "invalid", (clause, run["result"])
        timeline = api.get(f"/runs/{run['id']}/timeline", TRAINER).json()
        (event,) = timeline["monitor_events"]
        assert event["kind"] == kind and event["behaviour"] == behaviour, event
        assert event["phase"] == "stimulus" and not event.get("resolved")
        # a boundary crossing also revokes the runner identity and isolates the source
        record = w.services.controller.get(run["id"])
        if kind == "traffic_path":
            assert timeline["stop"]["source"] == "monitor"
            assert record.identity_revoked and record.isolated_nodes == ("gen",)
        else:
            assert record.isolated_nodes == ()
        # nothing after the failing phase was scored as a result
        card = api.get(f"/runs/{run['id']}/scorecard", TRAINER).json()
        assert card["validity"] == "invalid"
        stimulus = next(p for p in card["scorecard"]["phases"] if p["phase"] == "stimulus")
        assert stimulus["validity"] == "invalid" and stimulus["scored"] is False

        # the evidence is kept, verified, and says it is invalid
        evidence = api.get(f"/runs/{run['id']}/evidence", TRAINER).json()
        assert evidence["verified"] is True and evidence["validity"] == "invalid"
        names = {e["name"] for e in evidence["entries"]}
        assert "run_manifest.json" in names and "scorecard.json" in names, names
        # cleanup ran: the engines are gone, the lab is still the operator's to tear down
        assert w.services.provider.inventory(held["id"], kinds=["engine"]) == ()
        assert teardown(w, range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


# --------------------------------------- 10.3 Atomic Red Team and Caldera: range-owned only


def endpoint_targets(w: World, plan: dict[str, Any], engine: str) -> list[str]:
    return sorted(
        {
            n
            for b in plan["bindings"]
            if b["adapter"]["name"] == engine
            for n in b["destination_nodes"]
        }
    )


def assert_range_owned_and_isolated(w: World, revision: dict[str, Any], targets: list[str]) -> None:
    topology = revision["topology"]
    nodes = {n["id"]: n for n in topology["nodes"]}
    assert targets, "the engine has a target"
    for target in targets:
        node = nodes[target]
        assert node["range_owned"] is True and node["plane"] == "lab_data", node
        assert node["role"] == "endpoint"
    # the approved revision has no external enclave and allows no egress at all
    assert all(n["type"] != "external_enclave" for n in nodes.values())
    assert topology["egress"]["default_action"] == "deny" and topology["egress"]["allow"] == []
    # and the endpoints only link to range, management and evidence segments of the lab
    linked = {
        e["node"]
        for link in topology["links"]
        for e in link["endpoints"]
        if any(x["node"] in targets for x in link["endpoints"])
    }
    assert all(nodes[n]["type"] != "external_enclave" for n in linked)


@pytest.mark.parametrize(
    ("template", "variables", "case", "engine"),
    [
        ("inline-dut", {"with_endpoint": True}, BUNDLE, "atomic-red-team"),
        ("edr", {}, CALDERA, "caldera"),
    ],
    ids=["atomic-red-team", "caldera"],
)
def test_endpoint_engines_run_only_against_range_owned_endpoints(
    tmp_path: Path, template: str, variables: dict[str, Any], case: str, engine: str
) -> None:
    with world(tmp_path) as w:
        revision, held, range_id, plan_id = ready_lab(w, template, case, **variables)
        resolved = resolve(w, held["id"], case)
        targets = endpoint_targets(w, resolved["plan"], engine)
        assert_range_owned_and_isolated(w, revision, targets)
        run = run_to_completion(w, range_id, plan_id)
        assert run["result"]["validity"] == "valid", run["result"]
        # the signed manifest pins exactly those targets (and nothing outside the range)
        manifest = w.services.controller.get(run["id"]).manifest
        nodes = {n["id"]: n for n in revision["topology"]["nodes"]}
        assert set(targets) <= set(manifest.targets)
        assert all(nodes[t]["range_owned"] for t in manifest.targets), manifest.targets
        assert teardown(w, range_id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_an_endpoint_that_is_not_range_owned_is_never_a_target(tmp_path: Path) -> None:
    with world(tmp_path) as w:
        inst = w.api.post(
            "/catalog/templates/inline-dut/instantiate",
            AUTHOR,
            {"variables": {"with_endpoint": True}},
        ).json()["topology"]
        document = copy.deepcopy(inst)
        for node in document["nodes"]:
            if node["id"] == "ep":
                node["range_owned"] = False
        created = w.api.post("/topologies", AUTHOR, {"topology": document, "comment": "e2e"})
        approved = w.api.post(
            f"/revisions/{created.json()['id']}/approve", AUTHOR, {"comment": "ok"}
        )
        assert approved.status_code == 200, approved.text
        held = held_reservation(w, approved.json()["id"])
        assert provision(w, held["id"])["result"]["state"] == "active"
        verdict = w.api.post(
            f"/testcases/{BUNDLE}/resolve", TRAINER, {"reservation_id": held["id"]}
        ).json()
        assert verdict["status"] == "rejected" and verdict["plan"] is None
        assert [r["code"] for r in verdict["rejections"]] == ["target_not_range_owned"]
        ranges = [
            r for r in w.services.workflow_store.list_ranges() if r.reservation_id == held["id"]
        ]
        assert teardown(w, ranges[0].id)["result"]["state"] == "archived"
        assert_clean_world(w)


def test_an_external_enclave_cannot_be_attached_without_an_explicit_egress_and_tunnel(
    tmp_path: Path,
) -> None:
    """No uncontrolled external route: a lab that names an external enclave is refused by
    topology validation unless its egress is explicitly allowed and it has an encrypted
    site-to-site link."""
    with world(tmp_path) as w:
        document = w.api.post(
            "/catalog/templates/edr/instantiate", AUTHOR, {"variables": {}}
        ).json()["topology"]
        document["nodes"].append(
            {
                "id": "ext",
                "type": "external_enclave",
                "role": "external_enclave",
                "plane": "lab_data",
                "label": "partner network",
                "ports": [{"id": "p", "type": "data", "address": "10.77.0.1/24"}],
            }
        )
        report = w.api.post("/topologies/validate", AUTHOR, {"topology": document}).json()
        assert report["ok"] is False
        assert {d["code"] for d in report["diagnostics"]} >= {
            "egress_allowance_missing",
            "external_enclave_unlinked",
        }
        created = w.api.post("/topologies", AUTHOR, {"topology": document, "comment": "e2e"})
        if created.status_code == 201:  # a draft may be stored; it can never be approved
            approved = w.api.post(
                f"/revisions/{created.json()['id']}/approve", AUTHOR, {"comment": "ok"}
            )
            assert approved.status_code != 200, approved.text
        assert_clean_world(w)
