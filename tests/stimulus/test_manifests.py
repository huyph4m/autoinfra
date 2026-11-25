"""The four sealed capability manifests (plan §5.2): capabilities, safety limits,
classification, required approvals, egress mode and declared error codes.
"""

from __future__ import annotations

import pytest

from cyberrange.adapters.manifest import EgressMode, InputKind
from cyberrange.domain import AdapterFamily, Role, SafetyClass
from cyberrange.stimulus import (
    STIMULUS_ERROR_CODES,
    atomic_manifest,
    caldera_manifest,
    ostinato_manifest,
    trex_manifest,
)

MANIFESTS = {
    "trex": trex_manifest,
    "ostinato": ostinato_manifest,
    "atomic": atomic_manifest,
    "caldera": caldera_manifest,
}


@pytest.mark.parametrize("name", MANIFESTS)
def test_manifest_is_sealed_and_traffic_attack(name: str) -> None:
    manifest = MANIFESTS[name]()
    assert manifest.checksum_ok()
    assert manifest.family is AdapterFamily.TRAFFIC_ATTACK
    # range-only egress: the stimulus never reaches outside the range (invariant 6)
    assert manifest.policy.egress.mode is EgressMode.RANGE_ONLY


@pytest.mark.parametrize("name", MANIFESTS)
def test_manifest_declares_every_stimulus_error_code(name: str) -> None:
    manifest = MANIFESTS[name]()
    for code in STIMULUS_ERROR_CODES:
        assert manifest.declares_error(code), code


@pytest.mark.parametrize("name", MANIFESTS)
def test_duration_budget_is_always_bounded(name: str) -> None:
    manifest = MANIFESTS[name]()
    assert manifest.policy.safety_limits.max_duration_seconds > 0


def test_traffic_generators_carry_rate_and_volume_budgets() -> None:
    for name in ("trex", "ostinato"):
        limits = MANIFESTS[name]().policy.safety_limits
        assert limits.max_rate_pps is not None and limits.max_rate_pps > 0
        assert limits.max_volume_bytes is not None and limits.max_volume_bytes > 0


def test_trex_profile_and_classification() -> None:
    m = trex_manifest()
    assert m.policy.safety_class is SafetyClass.STANDARD_TRAINING
    assert InputKind.TRAFFIC_PROFILE in m.inputs.accepts
    assert InputKind.PCAP in m.inputs.accepts
    assert m.inputs.supports_seed


def test_ostinato_accepts_crafted_streams() -> None:
    m = ostinato_manifest()
    assert m.inputs.accepts == (InputKind.CRAFTED_STREAM,)


def test_attack_adapters_need_security_and_test_owner_approval() -> None:
    for name in ("atomic", "caldera"):
        m = MANIFESTS[name]()
        assert m.policy.safety_class is SafetyClass.CONTROLLED_VALIDATION
        assert Role.SECURITY_APPROVER in m.policy.required_approvals
        assert Role.TEST_OWNER in m.policy.required_approvals


def test_atomic_and_caldera_accept_attack_inputs() -> None:
    assert InputKind.ATTACK_TECHNIQUE in atomic_manifest().inputs.accepts
    assert InputKind.ADVERSARY_PROFILE in caldera_manifest().inputs.accepts


@pytest.mark.parametrize("name", MANIFESTS)
def test_manifest_requires_a_control_credential_reference(name: str) -> None:
    # only an opaque secret reference name, never a credential value (invariant 8)
    refs = MANIFESTS[name]().policy.secret_references
    assert refs == ("engine_control",)


@pytest.mark.parametrize("name", MANIFESTS)
def test_result_schema_and_ground_truth_artifact(name: str) -> None:
    runtime = MANIFESTS[name]().runtime
    assert runtime.result_schema  # at least one scored field
    assert "ground_truth" in runtime.artifact_types
