"""Acceptance 3: the manifest signature verifies, any field change breaks it, and two runs
from the same plan and seed produce identical manifests apart from run ID and timestamps."""

from __future__ import annotations

import pytest

from cyberrange.domain import ManifestSignature, RunLimits, SecretRef
from cyberrange.runs import (
    HmacSigner,
    ManifestIntegrityError,
    build_manifest,
    sign_manifest,
    verify_manifest,
)

from .conftest import World


def _manifest(world: World, key: str = "k1", seed: int = 7):
    plan = world.plan("tcs_runBundleIpsEdr")
    return world.controller.request_run(world.request(plan, key, seed=seed)).manifest


def test_manifest_pins_what_determines_the_run(world: World) -> None:
    plan = world.plan("tcs_runBundleIpsEdr")
    record = world.controller.request_run(world.request(plan))
    m = record.manifest
    assert m.stimulus_plan_hash == plan.compute_hash()
    assert m.topology == plan.topology_revision
    assert m.test_case.id == plan.test_case.test_case_id
    assert m.test_case.content_hash == plan.test_case.content_hash
    assert {a.name for a in m.adapters} == {"trex", "ostinato", "atomic-red-team"}
    assert all(a.manifest_hash.startswith("sha256:") for a in m.adapters)
    assert {p.name for p in m.profiles} == {"astf-http", "tcp-syn-variation", "endpoint-baseline"}
    assert m.seed == 7
    assert m.limits == plan.limits
    assert m.policy == world.policy.ref
    assert m.correlation_id == record.correlation_id
    assert m.targets == ("ep", "sink")
    assert m.schedule.phases[0].phase.value == "health_check"
    assert m.signature is None and m.approvals == ()  # a Draft manifest is unsigned


def test_signature_verifies_and_is_keyed_by_a_secret_reference(world: World) -> None:
    record = world.approved_run("tcs_runIpsBaseline")
    manifest = record.manifest
    verify_manifest(manifest, world.signer)
    assert manifest.signature is not None
    assert manifest.signature.key_ref == SecretRef(ref="secret://runs/test/manifest-signing")
    assert manifest.signature.algorithm == "hmac-sha256"
    assert {a.subject_hash for a in manifest.approvals} == {manifest.compute_hash()}


@pytest.mark.parametrize(
    "change",
    [
        {"seed": 8},
        {"tenant": "tenant-b"},
        {"reservation_id": "res_000009"},
        {"correlation_id": "cor_999999"},
        {"limits": RunLimits(max_duration_seconds=1)},
        {"targets": ("sink",)},
        {"test_case_variant": "other"},
        {"parameters": {"enforcement_mode": "enforcement"}},
        {"stimulus_plan_hash": "sha256:" + "0" * 64},
    ],
)
def test_any_field_change_breaks_the_signature(world: World, change: dict) -> None:
    signed = world.approved_run("tcs_runIpsBaseline").manifest
    # Approvals bind to the content hash, so a changed manifest cannot keep them; the
    # signature is carried over unchanged and must no longer verify.
    tampered = signed.evolve(approvals=(), **change)
    assert tampered.signature == signed.signature
    with pytest.raises(ManifestIntegrityError) as err:
        verify_manifest(tampered, world.signer)
    assert err.value.code == "manifest_signature_invalid"


def test_dropping_or_adding_an_approval_breaks_the_signature(world: World) -> None:
    signed = world.approved_run("tcs_runIpsBaseline").manifest
    assert len(signed.approvals) >= 1
    with pytest.raises(ManifestIntegrityError):
        verify_manifest(signed.evolve(approvals=signed.approvals[1:]), world.signer)


def test_unsigned_other_key_and_forged_value_are_refused(world: World) -> None:
    manifest = _manifest(world)
    with pytest.raises(ManifestIntegrityError) as unsigned:
        verify_manifest(manifest, world.signer)
    assert unsigned.value.code == "manifest_unsigned"
    signed = sign_manifest(manifest, world.signer)
    other = HmacSigner.for_testing("secret://runs/test/another-key")
    with pytest.raises(ManifestIntegrityError) as wrong_key:
        verify_manifest(signed, other)
    assert wrong_key.value.code == "manifest_signature_key_mismatch"
    forged = signed.with_signature(
        ManifestSignature(algorithm="hmac-sha256", key_ref=world.signer.key_ref, value="ab" * 32)
    )
    with pytest.raises(ManifestIntegrityError):
        verify_manifest(forged, world.signer)
    # a key with the same reference but different material also fails
    rekeyed = HmacSigner(world.signer.key_ref, lambda ref: b"another key material")
    with pytest.raises(ManifestIntegrityError):
        verify_manifest(signed, rekeyed)


def test_same_plan_and_seed_give_identical_manifests_apart_from_ids_and_timestamps(
    world: World,
) -> None:
    first = _manifest(world, "k1")
    world.clock.advance(3600)
    second_request = world.request(world.plan("tcs_runBundleIpsEdr"), "k2")
    second = world.controller.request_run(second_request).manifest
    assert first.run_id != second.run_id
    assert first.correlation_id != second.correlation_id
    assert first.created_at != second.created_at

    def normalised(m):
        return m.evolve(
            run_id="run_000000",
            correlation_id="cor_000000",
            created_at=first.created_at,
            schedule=m.schedule.evolve(window=first.schedule.window),
        )

    assert normalised(first) == normalised(second)
    assert normalised(first).compute_hash() == normalised(second).compute_hash()


def test_a_different_seed_changes_the_manifest(world: World) -> None:
    assert _manifest(world, "k1", 7).compute_hash() != _manifest(world, "k2", 8).compute_hash()


def test_build_manifest_is_deterministic_for_one_request(world: World) -> None:
    plan = world.plan("tcs_runIpsBaseline")
    request = world.request(plan)
    ref = world.controller.request_run(request).manifest.test_case
    kwargs = dict(
        run_id="run_000100",
        correlation_id="cor_000100",
        policy=world.policy.ref,
        test_case_ref=ref,
        now=world.clock.now(),
    )
    assert build_manifest(request, **kwargs) == build_manifest(request, **kwargs)
