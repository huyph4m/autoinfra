"""The single shipped catalog is aligned with the real T11 manifests: every shipped test case
resolves against them and runs end to end through the T14 controller to a verified evidence
package, including a multi-requirement bundle (T22 acceptance 1, 3 and 4)."""

from __future__ import annotations

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    EvidenceValidity,
    FixedClock,
    RunState,
    SequentialIdFactory,
)
from cyberrange.runs import catalog as run_catalog
from cyberrange.runs import load_run_catalog
from cyberrange.testcases import (
    ResolutionStatus,
    ResolveRequest,
    default_binding_rules_text,
    default_test_cases_text,
    load_default_catalog,
)

from .conftest import World
from .test_snapshots import CASE as SNAPSHOT_CASE

_SHIPPED = load_default_catalog(clock=FixedClock(DEFAULT_EPOCH), ids=SequentialIdFactory())
ALL_CASES = [r.test_case_id for r in _SHIPPED.latest()]
# A case whose technique needs a pre-stimulus snapshot is run with a T13 checkpoint in
# test_snapshots.py (end to end to a VALID, verified package); every other case runs here.
SNAPSHOT_CASES = [
    r.test_case_id
    for r in _SHIPPED.latest()
    if any(q.snapshot_required for q in r.test_case.requirements)
]
NO_SNAPSHOT_CASES = [c for c in ALL_CASES if c not in SNAPSHOT_CASES]
NO_SNAPSHOT_VARIANTS = [
    (r.test_case_id, v.id)
    for r in _SHIPPED.latest()
    for v in r.test_case.variants
    if r.test_case_id in NO_SNAPSHOT_CASES
]


def test_there_is_exactly_one_shipped_catalog(world: World) -> None:
    """T22 acceptance 3: runs.catalog is a thin loader of the testcases catalog."""
    assert default_test_cases_text() == run_catalog.RUN_TEST_CASES_YAML
    assert default_binding_rules_text() == run_catalog.RUN_BINDING_RULES_YAML
    loaded = load_run_catalog(clock=world.clock, ids=world.ids)
    shipped = load_default_catalog(clock=world.clock, ids=world.ids)
    assert [r.content_hash for r in loaded.latest()] == [r.content_hash for r in shipped.latest()]
    assert loaded.binding_rules == shipped.binding_rules
    assert len(shipped) == len(ALL_CASES) == 17


def test_the_snapshot_cases_are_run_end_to_end_in_the_snapshot_tests() -> None:
    assert SNAPSHOT_CASES == [SNAPSHOT_CASE]


def test_every_shipped_test_case_resolves_against_the_real_t11_manifests(world: World) -> None:
    catalog = load_run_catalog(clock=world.clock, ids=world.ids)
    assert len(catalog) == len(ALL_CASES)
    for revision in catalog.latest():
        resolution = world.resolver.resolve(
            ResolveRequest(
                test_case_id=revision.test_case_id,
                topology_revision=world.topology_for(revision.test_case_id),
                site="lab-1",
            )
        )
        assert resolution.status is ResolutionStatus.RESOLVED, revision.test_case_id
        plan = resolution.plan
        assert not plan.uses_fallback and not plan.uses_override
        assert plan.needs_approval  # every plan needs policy approval


@pytest.mark.parametrize("case", NO_SNAPSHOT_CASES)
def test_every_shipped_test_case_runs_to_a_valid_closed_run(world: World, case: str) -> None:
    record = world.run(case)
    assert record.state is RunState.CLOSED
    assert record.end_condition is None and record.failures == ()
    assert record.result.validity is EvidenceValidity.VALID
    assert record.result.package_verified


@pytest.mark.parametrize(("case", "variant"), NO_SNAPSHOT_VARIANTS)
def test_every_declared_variant_runs_to_a_valid_closed_run(
    world: World, case: str, variant: str
) -> None:
    record = world.controller.request_run(world.request(world.plan(case, variant)))
    record = world.controller.start(world.approve(record.id).id)
    assert record.state is RunState.CLOSED
    assert record.end_condition is None and record.failures == ()
    assert record.result.validity is EvidenceValidity.VALID
    assert record.result.package_verified


def test_the_bundle_drives_three_tools_on_one_timeline_and_correlation(world: World) -> None:
    plan = world.plan("tcs_bundleIpsEdr")
    assert {b.adapter.name for b in plan.bindings} == {"trex", "ostinato", "atomic-red-team"}
    record = world.run("tcs_bundleIpsEdr")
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
    record = world.run("tcs_edrAdversary")
    (engine,) = record.engines
    assert engine.adapter == "caldera" and engine.targets == ("ep",)
    truth = world.package_json(record, "ground_truth.req_adversary.json")
    assert truth["tool"] == "caldera" and truth["partial"] is False


def test_the_secret_engine_control_reference_is_on_every_stimulus_context(world: World) -> None:
    record = world.run("tcs_ipsBaselineHttp")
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
