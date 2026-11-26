"""The run catalog is aligned with the real T11 manifests: every shipped test case
resolves against them and runs end to end, including a multi-requirement bundle."""

from __future__ import annotations

import pytest

from cyberrange.domain import EvidenceValidity, RunState
from cyberrange.runs import load_run_catalog
from cyberrange.testcases import ResolutionStatus, ResolveRequest

from .conftest import World

NO_SNAPSHOT_CASES = [
    "tcs_runIpsBaseline",
    "tcs_runIpsMalformedHeader",
    "tcs_runEdrDiscovery",
    "tcs_runEdrAdversary",
    "tcs_runBundleIpsEdr",
]


def test_every_run_test_case_resolves_against_the_real_t11_manifests(world: World) -> None:
    catalog = load_run_catalog(clock=world.clock, ids=world.ids)
    assert len(catalog) == 6
    for revision in catalog.latest():
        resolution = world.resolver.resolve(
            ResolveRequest(
                test_case_id=revision.test_case_id, topology_revision=world.topology, site="lab-1"
            )
        )
        assert resolution.status is ResolutionStatus.RESOLVED, revision.test_case_id
        plan = resolution.plan
        assert not plan.uses_fallback and not plan.uses_override
        assert plan.needs_approval  # every plan needs policy approval


@pytest.mark.parametrize("case", NO_SNAPSHOT_CASES)
def test_every_run_test_case_runs_to_a_valid_closed_run(world: World, case: str) -> None:
    record = world.run(case)
    assert record.state is RunState.CLOSED
    assert record.end_condition is None and record.failures == ()
    assert record.result.validity is EvidenceValidity.VALID
    assert record.result.package_verified


def test_the_bundle_drives_three_tools_on_one_timeline_and_correlation(world: World) -> None:
    plan = world.plan("tcs_runBundleIpsEdr")
    assert {b.adapter.name for b in plan.bindings} == {"trex", "ostinato", "atomic-red-team"}
    record = world.run("tcs_runBundleIpsEdr")
    assert {e.adapter for e in record.engines} == {"trex", "ostinato", "atomic-red-team"}
    # every engine started inside the stimulus phase, on the same correlation ID
    starts = world.receipts(record, "stimulus.run.start")
    assert len(starts) == 3
    assert {r.correlation_id for r in starts} == {record.correlation_id}
    assert len({r.started_at for r in starts}) == 1  # one synchronized start
    # each engine's ground truth is in the package; the scorecard scores their stimuli
    card = world.package_json(record, "scorecard.json")
    stimulus = next(p for p in card["phases"] if p["phase"] == "stimulus")
    detection = stimulus["detection"]
    assert detection["true_positives"] == 3 and detection["false_negatives"] == 0
    assert detection["true_negatives"] == 1  # the benign TRex baseline
    assert stimulus["throughput"]["packets_sent"] > 0


def test_caldera_runs_with_its_agents_as_range_owned_targets(world: World) -> None:
    record = world.run("tcs_runEdrAdversary")
    (engine,) = record.engines
    assert engine.adapter == "caldera" and engine.targets == ("ep",)
    truth = world.package_json(record, "ground_truth.req_adversary.json")
    assert truth["tool"] == "caldera" and truth["partial"] is False


def test_the_secret_engine_control_reference_is_on_every_stimulus_context(world: World) -> None:
    record = world.run("tcs_runIpsBaseline")
    assert world.identities.revoked  # cleanup revoked the runner identity
    # every call carried the opaque reference: T11 refuses a context without it, so a
    # succeeded receipt for each operation proves it was present
    ops = {r.operation for r in world.receipts(record)}
    assert {
        "stimulus.engine.attach",
        "stimulus.profile.configure",
        "stimulus.run.start",
        "stimulus.results.export",
        "stimulus.engine.detach",
    } <= ops
    assert all(r.status.value == "succeeded" for r in world.receipts(record))
    assert world.identities.revoked[record.identity] == "run closed"
