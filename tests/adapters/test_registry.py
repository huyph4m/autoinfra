"""AC5: the registry rejects unapproved manifests, bad checksums and duplicate
name+version; lookups are deterministic."""

from __future__ import annotations

from datetime import timedelta

import pytest

from cyberrange.adapters import AdapterRegistry, CapabilityManifest
from cyberrange.adapters.mock import mock_manifest
from cyberrange.adapters.testing import Env, approve
from cyberrange.domain import (
    AdapterFamily,
    ApprovalRecord,
    ApprovalStatus,
    AuditOutcome,
    ConflictError,
    FixedClock,
    InvariantViolationError,
    ManifestSignature,
    NotFoundError,
    PolicyDeniedError,
    RecordingAuditSink,
    Role,
    SecretRef,
    SequentialIdFactory,
)


class Verifier:
    def __init__(self, good: str) -> None:
        self.good = good

    def verify(self, digest: str, signature: ManifestSignature) -> bool:
        return signature.value == self.good


def _registry(env: Env, **kwargs) -> AdapterRegistry:  # type: ignore[no-untyped-def]
    return AdapterRegistry(clock=env.clock, ids=env.ids, audit=env.audit, **kwargs)


def _approved(env: Env, family: AdapterFamily = AdapterFamily.COMPUTE, **changes):  # type: ignore[no-untyped-def]
    manifest = mock_manifest(family)
    if changes:
        manifest = manifest.evolve(**changes).sealed()
    return approve(manifest, env.clock, env.ids)


def test_registers_approved_manifest_and_audits(env: Env) -> None:
    registry = _registry(env)
    entry = registry.register(env.site.compute.manifest, env.site.compute)
    assert entry.require_adapter() is env.site.compute
    assert entry.pin().manifest_hash == env.site.compute.manifest.content_hash()
    (event,) = env.audit.find(action="adapter.register")
    assert event.outcome is AuditOutcome.SUCCESS and event.tenant is None


def test_rejects_unapproved(env: Env) -> None:
    registry = _registry(env)
    pending = mock_manifest(AdapterFamily.COMPUTE)
    with pytest.raises(PolicyDeniedError) as exc:
        registry.register(pending)
    assert exc.value.code == "manifest_not_approved"
    rejected = pending.evolve(approval={"status": ApprovalStatus.REJECTED, "records": []})
    with pytest.raises(PolicyDeniedError):
        registry.register(rejected)
    # Approved status but no record bound to it.
    hollow = pending.evolve(approval={"status": ApprovalStatus.APPROVED, "records": []})
    with pytest.raises(PolicyDeniedError, match="no approval record"):
        registry.register(hollow)
    assert registry.entries() == ()
    assert [e.outcome for e in env.audit.find(action="adapter.register")] == [
        AuditOutcome.DENIED
    ] * 3


def test_approval_bound_to_content(env: Env) -> None:
    registry = _registry(env)
    approved = _approved(env)
    # Change a capability after approval and re-seal: the approval no longer applies.
    tampered = approved.evolve(capabilities=(*approved.capabilities, "gpu")).sealed()
    with pytest.raises(PolicyDeniedError, match="different manifest content"):
        registry.register(tampered)


def test_expired_or_future_approval(env: Env) -> None:
    registry = _registry(env)
    manifest = mock_manifest(AdapterFamily.COMPUTE)

    def record(**kw):  # type: ignore[no-untyped-def]
        return ApprovalRecord(
            approval_id="apr_1",
            approver="sec",
            approver_role=Role.SECURITY_APPROVER,
            subject_hash=manifest.content_hash(),
            **kw,
        )

    expired = manifest.approved_by(
        record(
            decided_at=env.clock.now() - timedelta(days=2),
            expires_at=env.clock.now() - timedelta(days=1),
        )
    )
    with pytest.raises(PolicyDeniedError, match="expired"):
        registry.register(expired)
    future = manifest.approved_by(record(decided_at=env.clock.now() + timedelta(days=1)))
    with pytest.raises(PolicyDeniedError, match="future"):
        registry.register(future)


def test_rejects_bad_checksum(env: Env) -> None:
    registry = _registry(env)
    approved = _approved(env)
    with pytest.raises(PolicyDeniedError) as exc:
        registry.register(approved.evolve(checksum="sha256:" + "0" * 64))
    assert exc.value.code == "bad_checksum"
    with pytest.raises(PolicyDeniedError):
        registry.register(approved.evolve(checksum=None))
    # Content changed without re-sealing.
    with pytest.raises(PolicyDeniedError, match="checksum"):
        registry.register(approved.evolve(description="changed"))


def test_rejects_duplicate_name_and_version(env: Env) -> None:
    registry = _registry(env)
    approved = _approved(env)
    registry.register(approved)
    with pytest.raises(ConflictError) as exc:
        registry.register(approved)
    assert exc.value.code == "duplicate_adapter"
    variant = _approved(env, description="same name and version, other content")
    with pytest.raises(ConflictError):
        registry.register(variant)
    registry.register(_approved(env, version="1.1.0"))
    assert [e.version for e in registry.entries()] == ["1.0.0", "1.1.0"]


def test_signature_verification(env: Env) -> None:
    sig = ManifestSignature(
        algorithm="ed25519", key_ref=SecretRef(ref="secret://platform/signing"), value="ab" * 16
    )
    signed = _approved(env).evolve(signature=sig)
    with pytest.raises(PolicyDeniedError, match="signature"):
        _registry(env).register(signed)  # no verifier configured: fail closed
    with pytest.raises(PolicyDeniedError, match="signature"):
        _registry(env, verifier=Verifier("cd" * 16)).register(signed)
    assert _registry(env, verifier=Verifier("ab" * 16)).register(signed)
    with pytest.raises(PolicyDeniedError) as exc:
        _registry(env, verifier=Verifier("ab" * 16), require_signature=True).register(
            _approved(env)
        )
    assert exc.value.code == "signature_required"


def test_adapter_must_carry_the_manifest(env: Env) -> None:
    registry = _registry(env)
    with pytest.raises(InvariantViolationError):
        registry.register(_approved(env, version="9.9.9"), env.site.compute)


def _populated(env: Env, order: list[tuple[AdapterFamily, str]]) -> AdapterRegistry:
    registry = _registry(env)
    for family, version in order:
        registry.register(_approved(env, family, version=version))
    return registry


def test_lookups_are_deterministic(env: Env) -> None:
    order = [
        (AdapterFamily.TELEMETRY, "1.0.0"),
        (AdapterFamily.COMPUTE, "2.0.0"),
        (AdapterFamily.NETWORK, "1.0.0"),
        (AdapterFamily.COMPUTE, "1.0.0"),
    ]
    a = _populated(env, order)
    clock2, ids2 = FixedClock(), SequentialIdFactory()
    env2 = Env(clock2, ids2, RecordingAuditSink(), env.provider, env.site, env.ctx_a, env.ctx_b)
    b = _populated(env2, list(reversed(order)))
    key = lambda entries: [(e.name, e.version, e.manifest_hash) for e in entries]  # noqa: E731
    assert key(a.entries()) == key(b.entries())
    assert key(a.find(family=AdapterFamily.COMPUTE)) == [
        ("mock-compute", "1.0.0", a.get("mock-compute", "1.0.0").manifest_hash),
        ("mock-compute", "2.0.0", a.get("mock-compute", "2.0.0").manifest_hash),
    ]
    assert key(a.find(capability="snapshot")) == key(b.find(capability="snapshot"))
    assert [e.name for e in a.find(operation="network.mirror.create")] == ["mock-network"]
    assert a.find(provider="esxi") == ()
    # Version pinning: no "latest" guessing.
    with pytest.raises(ConflictError, match="pin"):
        a.get("mock-compute")
    assert a.get("mock-network").version == "1.0.0"
    with pytest.raises(NotFoundError):
        a.get("mock-compute", "3.0.0")
    with pytest.raises(ConflictError):
        a.for_provider(AdapterFamily.COMPUTE, "mock")
    assert a.for_provider(AdapterFamily.NETWORK, "mock").name == "mock-network"
    with pytest.raises(NotFoundError):
        a.for_provider(AdapterFamily.NETWORK, "esxi")


def test_resolve_pin_checks_digest(env: Env) -> None:
    registry = _populated(env, [(AdapterFamily.COMPUTE, "1.0.0")])
    entry = registry.get("mock-compute", "1.0.0")
    assert registry.resolve(entry.pin()) is entry
    wrong = entry.pin().evolve(manifest_hash="sha256:" + "1" * 64)
    with pytest.raises(ConflictError):
        registry.resolve(wrong)
    with pytest.raises(NotFoundError):
        entry.require_adapter()


def test_manifest_round_trip_keeps_checksum(env: Env) -> None:
    manifest = _approved(env)
    again = CapabilityManifest.from_yaml(manifest.to_yaml())
    assert again == manifest and again.checksum_ok()


def _record(manifest: CapabilityManifest, env: Env, role: Role, n: int) -> ApprovalRecord:
    return ApprovalRecord(
        approval_id=f"apr_r{n}",
        approver="someone",
        approver_role=role,
        decided_at=env.clock.now(),
        subject_hash=manifest.content_hash(),
    )


@pytest.mark.parametrize(
    "role",
    [
        Role.TRAINEE,
        Role.TRAINER,
        Role.EVALUATOR,
        Role.VENDOR_OPERATOR,
        Role.AUDITOR,
        Role.TENANT_ADMIN,
    ],
)
def test_approval_must_come_from_an_approver_role(env: Env, role: Role) -> None:
    manifest = mock_manifest(AdapterFamily.COMPUTE)
    bad = manifest.approved_by(
        _record(manifest, env, Role.SECURITY_APPROVER, 1), _record(manifest, env, role, 2)
    )
    with pytest.raises(PolicyDeniedError, match="cannot approve"):
        _registry(env).register(bad)


def test_a_security_approver_is_required(env: Env) -> None:
    manifest = mock_manifest(AdapterFamily.NETWORK)
    network_only = manifest.approved_by(_record(manifest, env, Role.NETWORK_APPROVER, 1))
    with pytest.raises(PolicyDeniedError, match="security approver"):
        _registry(env).register(network_only)
    both = manifest.approved_by(
        _record(manifest, env, Role.NETWORK_APPROVER, 1),
        _record(manifest, env, Role.SECURITY_APPROVER, 2),
    )
    assert _registry(env).register(both)


def test_raising_verifier_is_an_audited_bad_signature(env: Env) -> None:
    class Broken:
        def verify(self, digest: str, signature: ManifestSignature) -> bool:
            raise RuntimeError("key store unreachable")

    sig = ManifestSignature(
        algorithm="ed25519", key_ref=SecretRef(ref="secret://platform/signing"), value="ab" * 16
    )
    signed = _approved(env).evolve(signature=sig)
    with pytest.raises(PolicyDeniedError) as exc:
        _registry(env, verifier=Broken()).register(signed)
    assert exc.value.code == "bad_signature"
    (event,) = env.audit.find(action="adapter.register")
    assert event.outcome is AuditOutcome.DENIED
    assert event.details["error_code"] == "bad_signature"


def test_same_adapter_version_bound_per_site(env: Env) -> None:
    from cyberrange.adapters.mock import MockComputeAdapter, MockProvider

    registry = _registry(env)
    lab1 = env.site.compute
    lab2 = MockComputeAdapter(
        provider=MockProvider(site="lab-2", ids=env.ids),
        manifest=lab1.manifest,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
    )
    registry.register(lab1.manifest, lab1)
    registry.register(lab2.manifest, lab2)
    with pytest.raises(ConflictError) as exc:
        registry.register(lab1.manifest, lab1)
    assert exc.value.code == "duplicate_adapter"
    assert registry.get("mock-compute", "1.0.0", site="lab-2").require_adapter() is lab2
    assert registry.for_provider(AdapterFamily.COMPUTE, "mock", site="lab-1").adapter is lab1
    with pytest.raises(ConflictError) as amb:
        registry.get("mock-compute", "1.0.0")
    assert amb.value.code == "ambiguous_adapter_site"
    assert [e.site for e in registry.entries()] == ["lab-1", "lab-2"]
    assert registry.find(site="lab-3") == ()
    # Same name+version with different content at another site is refused.
    other = _approved(env, description="different build")
    with pytest.raises(ConflictError) as exc:
        registry.register(other, site="lab-9")
    assert exc.value.code == "manifest_content_conflict"
    # A bound adapter must be registered for its own site.
    with pytest.raises(InvariantViolationError):
        _registry(env).register(lab1.manifest, lab1, site="lab-2")


@pytest.mark.parametrize("site", ["", "   ", " lab-1"])
def test_blank_or_malformed_site_is_rejected(env: Env, site: str) -> None:
    from cyberrange.adapters.contract import check_site
    from cyberrange.adapters.mock import MockProvider
    from cyberrange.domain import DomainValidationError

    registry = _registry(env)
    with pytest.raises(DomainValidationError) as exc:
        registry.register(_approved(env), site=site)
    assert exc.value.code == "invalid_site"
    assert env.audit.find(action="adapter.register")[-1].outcome is AuditOutcome.DENIED
    for call in (
        lambda: registry.entries(site=site),
        lambda: registry.find(site=site),
        lambda: registry.get("mock-compute", site=site),
        lambda: registry.for_provider(AdapterFamily.COMPUTE, "mock", site=site),
        lambda: MockProvider(site=site, ids=env.ids),
        lambda: check_site(site),
    ):
        with pytest.raises(DomainValidationError):
            call()


def test_for_provider_ambiguity_across_sites(env: Env) -> None:
    from cyberrange.adapters.mock import MockComputeAdapter, MockProvider

    registry = _registry(env)
    lab2 = MockComputeAdapter(
        provider=MockProvider(site="lab-2", ids=env.ids),
        manifest=env.site.compute.manifest,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
    )
    registry.register(env.site.compute.manifest, env.site.compute)
    registry.register(lab2.manifest, lab2)
    with pytest.raises(ConflictError) as exc:
        registry.for_provider(AdapterFamily.COMPUTE, "mock")
    assert exc.value.code == "ambiguous_adapter_site"
    assert registry.for_provider(AdapterFamily.COMPUTE, "mock", site="lab-2").adapter is lab2
