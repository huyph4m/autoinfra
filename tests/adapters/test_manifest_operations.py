"""Capability manifest field groups (plan §5.2) and the normalized vocabulary."""

from __future__ import annotations

import pytest

from cyberrange.adapters import (
    FAMILY_INTERFACES,
    OPERATIONS,
    UNIVERSAL_OPERATIONS,
    CapabilityManifest,
    Effect,
    compensation_for,
    get_operation,
    operations_for,
)
from cyberrange.adapters.contract import family_operations
from cyberrange.adapters.mock import MockComputeAdapter, mock_manifest
from cyberrange.adapters.testing import Env
from cyberrange.domain import AdapterFamily, DomainValidationError, NotFoundError


def _data() -> dict:  # type: ignore[type-arg]
    return mock_manifest(AdapterFamily.COMPUTE).to_data()


def test_manifest_has_every_field_group() -> None:
    m = mock_manifest(AdapterFamily.COMPUTE)
    # §5.2 bullet 1
    assert {
        "tool_type",
        "modes",
        "interfaces",
        "protocols",
        "capacity",
        "locality",
        "licenses",
        "os_requirements",
        "attachment_method",
    } <= set(type(m.tool).model_fields)
    # bullet 2
    assert {
        "accepts",
        "parameters",
        "supports_seed",
        "rate_pps",
        "duration_seconds",
        "source_roles",
        "destination_roles",
    } <= set(type(m.inputs).model_fields)
    # bullet 3
    assert {
        "safety_class",
        "required_approvals",
        "safety_limits",
        "privilege_requirements",
        "secret_references",
        "egress",
        "stop_semantics",
        "cleanup_method",
    } <= set(type(m.policy).model_fields)
    # bullet 4
    assert {
        "health_checks",
        "lifecycle_callbacks",
        "result_schema",
        "artifact_types",
        "completeness_rules",
        "retry",
        "error_codes",
    } <= set(type(m.runtime).model_fields)
    assert {"approval", "checksum", "signature"} <= set(type(m).model_fields)
    assert m.checksum_ok()


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda d: d.update(operations=["compute.vm.clone"]), "missing_lifecycle_operation"),
        (lambda d: d["operations"].append("network.segment.create"), "foreign_operation"),
        (lambda d: d["operations"].append("compute.vm.teleport"), "unknown_operation"),
        (lambda d: d["operations"].append("compute.vm.clone"), "duplicate_operation"),
        (lambda d: d["policy"].update(safety_class="prohibited"), "prohibited_adapter"),
        (lambda d: d["runtime"].update(error_codes=[]), "too_short"),
        (lambda d: d.update(surprise=1), "extra_forbidden"),
        (lambda d: d["metadata"].update(admin_password="x"), "secret_requires_ref"),
        (lambda d: d["policy"]["egress"].update(mode="allowlist"), "egress_allowlist"),
    ],
)
def test_manifest_rejects(mutate, code) -> None:  # type: ignore[no-untyped-def]
    data = _data()
    mutate(data)
    with pytest.raises(DomainValidationError) as exc:
        CapabilityManifest.parse(data)
    types = {e["type"] for e in exc.value.details["errors"]}
    assert code in types, types


def test_unknown_operation_name_in_manifest() -> None:
    data = _data()
    data["operations"].append("compute.vm.teleport")
    with pytest.raises(DomainValidationError):
        CapabilityManifest.parse(data)


def test_content_hash_excludes_integrity_fields() -> None:
    m = mock_manifest(AdapterFamily.COMPUTE)
    assert m.evolve(checksum=None).content_hash() == m.content_hash()
    assert m.evolve(description="x").content_hash() != m.content_hash()
    assert m.pin().manifest_hash == m.content_hash()


def test_vocabulary_is_consistent() -> None:
    for name, spec in OPERATIONS.items():
        assert spec.name == name
        family = name.split(".")[0]
        if spec.universal:
            assert family == "lifecycle"
        if spec.compensation is not None:
            comp = get_operation(spec.compensation)
            assert comp.family is spec.family
            assert comp.effect in {Effect.DESTROY, Effect.MUTATE}
            assert spec.effect in {Effect.CREATE, Effect.MUTATE}
    # Every creating family operation can be undone.
    for name, spec in OPERATIONS.items():
        if spec.effect is Effect.CREATE and not spec.universal:
            assert compensation_for(name) is not None, name
    with pytest.raises(NotFoundError):
        get_operation("compute.vm.teleport")


def test_every_family_has_operations_and_an_interface() -> None:
    for family in AdapterFamily:
        assert operations_for(family)
        assert family_operations(family)[: len(UNIVERSAL_OPERATIONS)] == UNIVERSAL_OPERATIONS
        iface = FAMILY_INTERFACES[family]
        assert iface.FAMILY is family
        assert set(iface.REQUIRED_OPERATIONS) <= set(operations_for(family))


def test_vsphere_mapping_is_expressible() -> None:
    """T19 maps these onto clone/reconfigure/power/snapshot/revert/destroy, port groups
    and mirroring sessions."""
    for op in (
        "compute.vm.clone",
        "compute.workload.configure",
        "compute.workload.power_on",
        "compute.workload.snapshot",
        "compute.workload.revert",
        "compute.workload.delete",
        "network.segment.create",
        "network.mirror.create",
    ):
        assert op in OPERATIONS
    assert "vlan" in get_operation("network.segment.create").optional
    assert "mode" in get_operation("network.mirror.create").optional
    assert "template" in get_operation("compute.vm.clone").required


def test_adapter_must_handle_its_manifest(env: Env) -> None:
    class Incomplete(MockComputeAdapter):
        do_compute_vm_clone = None  # type: ignore[assignment]

    with pytest.raises(Exception) as exc:
        Incomplete(
            provider=env.provider,
            manifest=mock_manifest(AdapterFamily.COMPUTE),
            clock=env.clock,
            ids=env.ids,
            audit=env.audit,
        )
    assert getattr(exc.value, "code", None) == "adapter_contract_incomplete"
    with pytest.raises(Exception) as exc:
        MockComputeAdapter(
            provider=env.provider,
            manifest=mock_manifest(AdapterFamily.NETWORK),
            clock=env.clock,
            ids=env.ids,
            audit=env.audit,
        )
    assert getattr(exc.value, "code", None) == "manifest_family_mismatch"
