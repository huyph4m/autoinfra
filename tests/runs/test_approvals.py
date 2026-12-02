"""Acceptance 2: a run without the required approvals, or whose manifest changed after
approval, cannot start."""

from __future__ import annotations

import pytest

from cyberrange.domain import PolicyDeniedError, RunState
from cyberrange.policy import PolicyEngine, default_bundle_text, load_bundle
from cyberrange.runs import (
    ManifestIntegrityError,
    RunController,
    RunNotApprovedError,
    RunPreconditionError,
    load_run_catalog,
    sign_manifest,
)

from .conftest import AllowAllPocGuardForTests, World, approver


def _draft(world: World, test_case: str = "tcs_ipsBaselineHttp"):
    return world.controller.request_run(world.request(world.plan(test_case)))


def test_a_run_without_approvals_cannot_start(world: World) -> None:
    record = _draft(world)
    assert record.state is RunState.DRAFT
    with pytest.raises(RunNotApprovedError) as err:
        world.controller.start(record.id)
    assert err.value.code == "run_not_approved"
    assert err.value.details["missing_roles"]
    after = world.controller.get(record.id)
    assert after.state is RunState.DRAFT and not after.engines and not after.phases
    assert not world.planted(record.reservation_id)  # nothing was planted or attached
    assert {r.kind for r in world.provider.inventory(record.reservation_id)} == {"vm"}


def test_partial_approvals_do_not_approve_the_run(world: World) -> None:
    record = _draft(world, "tcs_edrDiscovery")  # controlled validation: two roles
    decision = world.controller.approval_decision(record.id)
    assert len(decision.required_approver_roles) >= 2
    first = decision.required_approver_roles[0]
    world.approvals.approve(
        record.approval_request_id,
        approver=approver(first),
        role=first,
        subject_hash=record.manifest.compute_hash(),
    )
    still = world.controller.refresh_approvals(record.id)
    assert still.state is RunState.DRAFT
    assert still.manifest.signature is None
    assert len(still.manifest.approvals) == 1
    with pytest.raises(RunNotApprovedError):
        world.controller.start(record.id)
    approved = world.approve(record.id)
    assert approved.state is RunState.APPROVED


def test_approvals_for_another_manifest_hash_cannot_be_given(world: World) -> None:
    record = _draft(world)
    role = world.controller.approval_decision(record.id).required_approver_roles[0]
    with pytest.raises(PolicyDeniedError) as err:
        world.approvals.approve(
            record.approval_request_id,
            approver=approver(role),
            role=role,
            subject_hash="sha256:" + "1" * 64,
        )
    assert err.value.code == "approval_subject_changed"


def test_the_requester_cannot_approve_their_own_run(world: World) -> None:
    from cyberrange.domain import Principal, Role

    record = _draft(world)
    role = world.controller.approval_decision(record.id).required_approver_roles[0]
    both = Principal(id="trainer-1", tenant="tenant-a", roles=(Role.TRAINER, role))
    with pytest.raises(PolicyDeniedError):
        world.approvals.approve(
            record.approval_request_id,
            approver=both,
            role=role,
            subject_hash=record.manifest.compute_hash(),
        )


def test_an_approved_run_starts_and_the_manifest_carries_the_approvals(world: World) -> None:
    approved = world.approved_run("tcs_ipsBaselineHttp")
    assert approved.state is RunState.APPROVED
    assert approved.approved_manifest_hash == approved.manifest.compute_hash()
    assert approved.manifest.approvals
    closed = world.controller.start(approved.id)
    assert closed.state is RunState.CLOSED


def _tamper(world: World, run_id: str, **changes):
    record = world.controller.get(run_id)
    world.store.update(record.evolve(manifest=record.manifest.evolve(**changes)))


def test_a_manifest_changed_after_approval_cannot_start(world: World) -> None:
    approved = world.approved_run("tcs_ipsBaselineHttp")
    # Changing any pinned field voids the approvals and the signature; the old signature
    # is left in place by whoever tampered with the stored record.
    _tamper(world, approved.id, seed=99, approvals=())
    with pytest.raises(ManifestIntegrityError) as err:
        world.controller.start(approved.id)
    assert err.value.code == "manifest_signature_invalid"
    after = world.controller.get(approved.id)
    assert after.state is RunState.APPROVED and not after.engines  # nothing started


def test_an_unsigned_or_resigned_changed_manifest_cannot_start(world: World) -> None:
    approved = world.approved_run("tcs_ipsBaselineHttp")
    _tamper(world, approved.id, seed=99, approvals=(), signature=None)
    with pytest.raises(ManifestIntegrityError) as unsigned:
        world.controller.start(approved.id)
    assert unsigned.value.code == "manifest_unsigned"

    # Even a manifest re-signed with the genuine key is refused: its content no longer
    # matches the hash the approvals were given for.
    record = world.controller.get(approved.id)
    resigned = sign_manifest(record.manifest, world.signer)
    world.store.update(record.evolve(manifest=resigned))
    with pytest.raises(ManifestIntegrityError) as changed:
        world.controller.start(approved.id)
    assert changed.value.code == "manifest_changed_after_approval"
    assert world.controller.get(approved.id).state is RunState.APPROVED


def test_expired_approvals_block_the_start(world: World) -> None:
    approved = world.approved_run("tcs_ipsBaselineHttp")
    world.clock.advance(2 * 86400)  # approvals live 24h in the default bundle
    with pytest.raises(RunNotApprovedError) as err:
        world.controller.start(approved.id)
    assert err.value.code == "run_approval_invalid"
    assert world.controller.get(approved.id).state is RunState.APPROVED


def test_a_changed_policy_bundle_blocks_the_start(world: World) -> None:
    approved = world.approved_run("tcs_ipsBaselineHttp")
    bundle = load_bundle(
        default_bundle_text().replace('version: "2026.11.0"', 'version: "2026.11.1"')
    )
    other = RunController(
        store=world.store,
        adapters=world.site.adapters,
        catalog=load_run_catalog(clock=world.clock, ids=world.ids),
        policy=PolicyEngine(bundle),
        approvals=world.approvals,
        signer=world.signer,
        artifacts=world.artifacts,
        audit=world.audit,
        probe=world.probe,
        identities=world.identities,
        isolator=world.isolator,
        provider=world.provider,
        clock=world.clock,
        ids=world.ids,
        package_root=world.package_root,
        poc_guard=AllowAllPocGuardForTests(),
    )
    with pytest.raises(RunPreconditionError) as err:
        other.start(approved.id)
    assert err.value.code == "policy_changed"
    assert other.get(approved.id).state is RunState.APPROVED
