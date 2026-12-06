"""The definition registry over both stores (T43 acceptance 1-4, 7 and the invariants)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from cyberrange.catalog import (
    PERMISSION_APPROVE,
    PERMISSION_MANAGE,
    ChainedApprovalLookup,
    ComponentCatalog,
    DefinitionIntegrityError,
    DefinitionNotFoundError,
    DefinitionPackage,
    DefinitionPermissionError,
    DefinitionRegistry,
    DefinitionStateError,
    DefinitionVersionConflictError,
    PackageRejectedError,
    RolePermissions,
    SelfApprovalError,
    install_starters,
    starter_packages,
)
from cyberrange.catalog.definition_store import DefinitionRecord
from cyberrange.catalog.package import ICON_FILE
from cyberrange.domain import (
    AuditOutcome,
    DefinitionResolutionStatus,
    DefinitionStatus,
    Node,
    NodeDefinitionPin,
    NodeType,
    Topology,
    Visibility,
)
from cyberrange.topology import ApprovalState, validate_topology

from .definition_support import (
    APPROVER,
    AUTHOR,
    MARKER,
    OTHER_AUTHOR,
    OTHER_TENANT,
    OTHER_TENANT_APPROVER,
    OTHER_TENANT_AUTHOR,
    PLATFORM_ADMIN,
    READER,
    SIM_FILE,
    TENANT,
    files,
    make_registry,
    manifest,
    who,
)

KINDS = ["memory", "sqlite"]


@pytest.fixture(params=KINDS)
def env(request: pytest.FixtureRequest, tmp_path: Path):
    registry, audit, store = make_registry(request.param, tmp_path)
    return registry, audit, store


def approved(registry: DefinitionRegistry, m: dict[str, Any] | None = None, **kw: Any):
    record = registry.register(AUTHOR, m or manifest(), kw.pop("f", files()), **kw)
    registry.submit(AUTHOR, record.id)
    return registry.approve(APPROVER, record.id)


# ------------------------------------------------------ acceptance 1: the starters


def test_each_of_the_eight_starters_loads_and_validates(env) -> None:
    registry, audit, _ = env
    assert install_starters(registry) == (
        "docker-container",
        "firewall",
        "proxy",
        "router",
        "switch",
        "vm",
        "waf",
        "workstation",
    )
    records = registry.list(AUTHOR)
    assert len(records) == 8
    for record in records:
        assert record.status is DefinitionStatus.APPROVED and record.tenant is None
        m = record.manifest
        assert m.ports and m.parameter_schema and m.health_checks and m.category
        assert m.engine.name == "simulated" and m.engine.entry_point in {
            f.path for f in record.files
        }
        assert ICON_FILE in {f.path for f in record.files}
        assert registry.load_package(record.id).digest == record.package_digest
    kinds = {r.definition_id: r.manifest.kind for r in records}
    assert kinds["firewall"] == kinds["waf"] == kinds["proxy"] == NodeType.SECURITY_APPLIANCE
    assert kinds["workstation"] is NodeType.ENDPOINT
    assert kinds["vm"] is NodeType.VM and kinds["docker-container"] is NodeType.CONTAINER
    assert kinds["switch"] is NodeType.SWITCH and kinds["router"] is NodeType.ROUTER
    # the approver is a different identity than the author, and installing twice is a no-op
    assert {r.approved_by for r in records} == {"platform-bootstrap-approver"}
    assert {r.author for r in records} == {"platform-bootstrap"}
    count = len(audit.events)
    install_starters(registry)
    assert len(audit.events) == count and len(registry.list(AUTHOR)) == 8


def valid_config(schema: Any, name: str) -> dict[str, Any]:
    """Minimal parameter values that satisfy a definition's required parameters (T44 checks
    node configuration against the pinned definition's schema)."""
    values: dict[str, Any] = {}
    for key in schema.get("required", ()):
        spec = schema["properties"][key]
        if spec.get("type") == "string":
            values[key] = name if spec.get("format") == "hostname" else "base-image"
        elif spec.get("type") == "integer":
            values[key] = spec.get("minimum", 1)
        elif spec.get("type") == "boolean":
            values[key] = True
        else:
            raise AssertionError(f"no sample value for {key}")
    return values


def test_a_topology_using_all_eight_passes_validation_with_zero_errors(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    lookup = registry.lookup(tenant=TENANT, identity=AUTHOR.id)
    nodes = []
    for record in registry.list(AUTHOR):
        m = record.manifest
        nodes.append(
            {
                "id": f"n-{m.id}",
                "type": m.kind.value,
                "role": "endpoint" if m.kind is NodeType.ENDPOINT else "forwarding",
                "component": m.id,
                "definition": m.pin().to_data(),
                "config": valid_config(m.parameter_schema, m.id),
                "ports": [{"id": "mgmt", "type": "management"}],
            }
        )
    topology = Topology.parse(
        {"schema_version": 1, "name": "all-eight", "tenant": TENANT, "nodes": nodes}
    )
    for node in topology.nodes:
        assert node.definition is not None and lookup.resolve(node.definition).usable
    report = validate_topology(topology, lookup)
    assert [d.code for d in report.errors] == [], report


def test_a_ninth_definition_registered_at_run_time_is_used_in_a_topology(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    ninth = approved(
        registry, manifest(id="acme-honeypot", kind="target_workload", category="targets")
    )
    lookup = registry.lookup(tenant=TENANT, identity=AUTHOR.id)
    node = {
        "id": "pot",
        "type": "target_workload",
        "role": "endpoint",
        "component": "acme-honeypot",
        "definition": ninth.manifest.pin().to_data(),
        "config": {"hostname": "pot"},
        "ports": [{"id": "mgmt", "type": "management"}],
    }
    topology = Topology.parse(
        {"schema_version": 1, "name": "nine", "tenant": TENANT, "nodes": [node]}
    )
    assert lookup.resolve(topology.nodes[0].definition).usable  # type: ignore[arg-type]
    assert validate_topology(topology, lookup).errors == ()
    palette = registry.palette(AUTHOR)
    assert "acme-honeypot" in [e["definition_id"] for e in palette["targets"]]
    # another tenant neither resolves nor validates it
    other = registry.lookup(tenant=OTHER_TENANT, identity="x")
    assert other.resolve(topology.nodes[0].definition).status is (  # type: ignore[arg-type]
        DefinitionResolutionStatus.UNKNOWN
    )


def test_components_and_definitions_coexist_without_overriding(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    components = ComponentCatalog.load_default()
    chained = ChainedApprovalLookup(components, registry.lookup(tenant=TENANT))
    assert chained.component_state("lab-switch") is ApprovalState.APPROVED  # catalog
    assert chained.component_state("switch") is ApprovalState.APPROVED  # definition
    assert chained.component_state("nope") is ApprovalState.UNKNOWN
    assert chained.component_state("vendor-ips-appliance-pending") is ApprovalState.UNAPPROVED


# ----------------------------------------------------- acceptance 3: immutability


def test_a_changed_package_under_an_existing_version_is_rejected(env) -> None:
    registry, audit, _ = env
    first = registry.register(AUTHOR, manifest(), files())
    changed_file = files(iac__extra_txt=b"x")
    with pytest.raises(DefinitionVersionConflictError) as info:
        registry.register(AUTHOR, manifest(), changed_file)
    assert info.value.code == "definition_version_immutable"
    with pytest.raises(DefinitionVersionConflictError):
        registry.register(AUTHOR, manifest(description="changed"), files())
    with pytest.raises(DefinitionVersionConflictError):  # even another author of the tenant
        registry.register(OTHER_AUTHOR, manifest(description="changed"), files())
    # the same package again is idempotent: one record, no second registration event
    assert registry.register(AUTHOR, manifest(), files()).id == first.id
    assert len(registry.list(AUTHOR)) == 1
    assert [e.outcome for e in audit.find(action="definition.register")].count(
        AuditOutcome.SUCCESS
    ) == 1
    # a new version is fine
    assert registry.register(AUTHOR, manifest(version="1.1.0"), files()).id != first.id


def test_a_platform_version_cannot_be_shadowed_by_a_tenant(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    with pytest.raises(DefinitionVersionConflictError):
        registry.register(AUTHOR, manifest(id="switch", version="1.0.0"), files())


def test_export_then_import_reproduces_the_digest(env) -> None:
    registry, audit, _ = env
    record = approved(registry, f=files(**{ICON_FILE: starter_packages()[0].files[ICON_FILE]}))
    archive = registry.export_archive(AUTHOR, record.id)
    other = registry.import_archive(OTHER_TENANT_AUTHOR, archive)
    assert other.package_digest == record.package_digest
    assert other.manifest.digest == record.manifest.digest
    assert other.status is DefinitionStatus.DRAFT and other.tenant == OTHER_TENANT
    assert "definition.export" in audit.actions()
    # importing into the same tenant is the same package again: the same record
    assert registry.import_archive(AUTHOR, archive).id == record.id


def test_export_and_import_need_the_manage_permission(env) -> None:
    registry, audit, _ = env
    record = approved(registry)
    with pytest.raises(DefinitionPermissionError):
        registry.export_archive(READER, record.id)
    with pytest.raises(DefinitionPermissionError):
        registry.import_archive(READER, b"")
    denied = [e for e in audit.events if e.outcome is AuditOutcome.DENIED]
    assert {e.action for e in denied} == {"definition.export", "definition.import"}


def test_tampered_blobs_are_detected_on_read(tmp_path: Path) -> None:
    registry, _, store = make_registry("memory", tmp_path)
    record = approved(registry)
    digest = next(f.digest for f in record.files)
    store._blobs.tamper(digest, b"engine: evil\n")  # type: ignore[attr-defined]
    with pytest.raises(DefinitionIntegrityError):
        registry.load_package(record.id)
    with pytest.raises(DefinitionIntegrityError):
        registry.read_file(AUTHOR, record.id, SIM_FILE)


def test_tampered_files_on_disk_are_detected(tmp_path: Path) -> None:
    registry, _, _ = make_registry("sqlite", tmp_path)
    record = approved(registry)
    blob = next((tmp_path / "blobs").rglob("*"))
    blobs = [p for p in (tmp_path / "blobs").rglob("*") if p.is_file()]
    assert blobs
    blobs[0].write_bytes(b"engine: evil\n")
    with pytest.raises(DefinitionIntegrityError):
        registry.load_package(record.id)
    assert blob is not None


# ----------------------------------------------- acceptance 4: approval and lookup


def test_an_author_cannot_approve_their_own_definition(env) -> None:
    registry, audit, _ = env
    both = who("dual", "acme.dual")
    registry._permissions.by_role["acme.dual"] = {PERMISSION_MANAGE, PERMISSION_APPROVE}  # type: ignore[attr-defined]
    record = registry.register(both, manifest(), files())
    registry.submit(both, record.id)
    with pytest.raises(SelfApprovalError) as info:
        registry.approve(both, record.id)
    assert info.value.code == "definition_self_approval"
    assert registry.get(both, record.id).status is DefinitionStatus.IN_REVIEW
    assert audit.find(action="definition.approve")[-1].outcome is AuditOutcome.DENIED
    # nor can the submitter, when someone else authored it
    other = registry.register(AUTHOR, manifest(id="acme-other"), files())
    registry._permissions.by_role["acme.dual"] = {PERMISSION_MANAGE, PERMISSION_APPROVE}  # type: ignore[attr-defined]
    registry.submit(both, other.id)
    with pytest.raises(SelfApprovalError):
        registry.approve(both, other.id)
    # a different approver succeeds
    assert registry.approve(APPROVER, other.id).status is DefinitionStatus.APPROVED


def test_approval_needs_the_permission_and_a_custom_role_gets_none_by_default(env) -> None:
    registry, _, _ = env
    record = registry.register(AUTHOR, manifest(), files())
    registry.submit(AUTHOR, record.id)
    with pytest.raises(DefinitionPermissionError):
        registry.approve(AUTHOR, record.id)  # holds manage, not approve
    with pytest.raises(DefinitionPermissionError):
        registry.approve(READER, record.id)


def test_the_shipped_catalog_grants_the_definition_permissions_to_the_documented_roles() -> None:
    default = RolePermissions()
    grants = {
        "platform_admin": (True, True),
        "scenario_author": (True, False),
        "template_owner": (True, False),
        "security_approver": (False, True),
        "viewer": (False, False),
        "knowledge_curator": (False, False),
        "trainee": (False, False),
        "acme.unknown": (False, False),  # an unresolvable custom role grants nothing
    }
    for role, (manage, approve) in grants.items():
        assert default.holds(who("a", role), PERMISSION_MANAGE) is manage, role
        assert default.holds(who("a", role), PERMISSION_APPROVE) is approve, role


def test_the_default_permissions_drive_the_whole_lifecycle(tmp_path: Path) -> None:
    from cyberrange.catalog import InMemoryDefinitionStore
    from cyberrange.domain import FixedClock, RecordingAuditSink, SequentialIdFactory

    registry = DefinitionRegistry(
        store=InMemoryDefinitionStore(),
        clock=FixedClock(),
        ids=SequentialIdFactory(),
        audit=RecordingAuditSink(),
    )
    owner, approver = who("owner-1", "template_owner"), who("sec-1", "security_approver")
    record = registry.register(owner, manifest(), files())
    registry.submit(owner, record.id)
    with pytest.raises(DefinitionPermissionError):
        registry.approve(owner, record.id)  # holds manage, not approve
    admin = who("admin-1", "platform_admin")
    admin_record = registry.register(admin, manifest(id="admin-made"), files())
    registry.submit(admin, admin_record.id)
    with pytest.raises(SelfApprovalError):  # an administrator holds approve but not for their own
        registry.approve(admin, admin_record.id)
    assert registry.approve(approver, record.id).status is DefinitionStatus.APPROVED
    assert registry.approve(who("admin-2", "platform_admin"), admin_record.id).approved_by == (
        "admin-2"
    )


def test_the_state_machine_only_moves_forward(env) -> None:
    registry, _, store = env
    record = registry.register(AUTHOR, manifest(), files())
    with pytest.raises(DefinitionStateError):
        registry.approve(APPROVER, record.id)  # draft, not in review
    with pytest.raises(DefinitionStateError):
        registry.deprecate(AUTHOR, record.id)
    registry.submit(AUTHOR, record.id)
    with pytest.raises(DefinitionStateError):
        registry.submit(AUTHOR, record.id)
    registry.approve(APPROVER, record.id)
    with pytest.raises(DefinitionStateError):
        registry.approve(APPROVER, record.id)
    registry.deprecate(AUTHOR, record.id, reason="superseded")
    with pytest.raises(DefinitionStateError):
        registry.deprecate(AUTHOR, record.id)
    stored = store.get(record.id)
    assert (
        stored.status is DefinitionStatus.DEPRECATED and stored.deprecation_reason == "superseded"
    )
    # the store itself refuses to go backwards
    back = stored.evolve(manifest=stored.manifest.evolve(status="draft"))
    with pytest.raises(DefinitionStateError):
        store.update(back)


def test_unapproved_and_deprecated_definitions_are_reported_never_substituted(env) -> None:
    registry, _, _ = env
    draft = registry.register(AUTHOR, manifest(), files())
    lookup = registry.lookup(tenant=TENANT, identity=AUTHOR.id)
    pin = draft.manifest.pin()
    assert lookup.resolve(pin).status is DefinitionResolutionStatus.UNAPPROVED
    registry.submit(AUTHOR, draft.id)
    assert lookup.resolve(pin).status is DefinitionResolutionStatus.UNAPPROVED
    registry.approve(APPROVER, draft.id)
    assert lookup.resolve(pin).usable
    # a newer approved version never answers for an older pin
    newer = registry.register(AUTHOR, manifest(version="2.0.0"), files())
    registry.submit(AUTHOR, newer.id)
    registry.approve(APPROVER, newer.id)
    assert lookup.resolve(pin).definition.version == "1.0.0"  # type: ignore[union-attr]
    registry.deprecate(AUTHOR, draft.id)
    resolution = lookup.resolve(pin)
    assert resolution.status is DefinitionResolutionStatus.DEPRECATED and not resolution.usable
    assert resolution.definition is not None and resolution.definition.version == "1.0.0"
    wrong = NodeDefinitionPin(id=pin.id, version=pin.version, digest="sha256:" + "0" * 64)
    assert lookup.resolve(wrong).status is DefinitionResolutionStatus.DIGEST_MISMATCH
    unknown = NodeDefinitionPin(id="nope", version="1.0.0", digest=pin.digest)
    assert lookup.resolve(unknown).status is DefinitionResolutionStatus.UNKNOWN
    assert lookup.resolve(unknown).definition is None
    gone = NodeDefinitionPin(id=pin.id, version="9.9.9", digest=pin.digest)
    assert lookup.resolve(gone).status is DefinitionResolutionStatus.UNKNOWN
    # as an ApprovalLookup a deprecated-only definition is not approved
    assert lookup.component_state("acme-sensor") is ApprovalState.APPROVED  # v2 is approved
    registry.deprecate(AUTHOR, newer.id)
    assert lookup.component_state("acme-sensor") is ApprovalState.UNAPPROVED
    node = Node.parse(
        {
            "id": "n",
            "type": "sensor",
            "role": "passive_sensor",
            "component": "acme-sensor",
            "definition": pin.to_data(),
        }
    )
    assert lookup.licence_state(node) is ApprovalState.UNAPPROVED
    assert (
        lookup.image_state(
            Node.parse(
                {
                    "id": "m",
                    "type": "vm",
                    "role": "endpoint",
                    "image": {"name": "i", "version": "1"},
                }
            ).image
        )
        is ApprovalState.UNKNOWN
    )  # type: ignore[arg-type]


def test_the_registry_itself_is_the_platform_scope_lookup(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    switch = next(r for r in registry.list(AUTHOR) if r.definition_id == "switch")
    assert registry.resolve(switch.manifest.pin()).usable
    approved(registry)  # a tenant definition is not platform scope
    tenant_pin = next(
        r for r in registry.list(AUTHOR) if r.definition_id == "acme-sensor"
    ).manifest.pin()
    assert registry.resolve(tenant_pin).status is DefinitionResolutionStatus.UNKNOWN
    assert registry.component_state("switch") is ApprovalState.APPROVED


def test_every_state_change_is_audited(env) -> None:
    registry, audit, _ = env
    record = registry.register(AUTHOR, manifest(), files())
    registry.submit(AUTHOR, record.id)
    registry.approve(APPROVER, record.id)
    registry.deprecate(AUTHOR, record.id, reason="old")
    events = audit.events
    assert [e.action for e in events] == [
        "definition.register",
        "definition.submit",
        "definition.approve",
        "definition.deprecate",
    ]
    assert [e.actor for e in events] == ["author-1", "author-1", "approver-1", "author-1"]
    assert all(e.subject_id == record.id and e.tenant == TENANT for e in events)
    assert events[2].details["from_status"] == "in_review"
    assert events[2].details["to_status"] == "approved"
    assert events[2].details["digest"] == record.manifest.digest


def test_refusals_and_failures_are_audited_without_secrets(env) -> None:
    registry, audit, _ = env
    with pytest.raises(PackageRejectedError):
        registry.register(
            AUTHOR, manifest(), files(iac__main_tf=f'password = "{MARKER}"\n'.encode())
        )
    with pytest.raises(DefinitionPermissionError):
        registry.register(READER, manifest(), files())
    outcomes = [(e.action, e.outcome) for e in audit.events]
    assert ("definition.register", AuditOutcome.FAILURE) in outcomes
    assert ("definition.register", AuditOutcome.DENIED) in outcomes
    assert MARKER not in repr([e.to_data() for e in audit.events])


def test_submit_screens_again_with_the_current_rules(tmp_path: Path) -> None:
    class Late:
        name = "late"
        active = False

        def check(self, package: DefinitionPackage) -> list[Any]:
            from cyberrange.catalog import RuleFinding

            return [RuleFinding("banned", "now banned")] if self.active else []

    rule = Late()
    registry, audit, _ = make_registry("memory", tmp_path, rules=(rule,))
    record = registry.register(AUTHOR, manifest(), files())
    rule.active = True
    with pytest.raises(PackageRejectedError) as info:
        registry.submit(AUTHOR, record.id)
    assert info.value.code == "package_rule_failed"
    assert registry.get(AUTHOR, record.id).status is DefinitionStatus.DRAFT
    assert audit.find(action="definition.submit")[-1].outcome is AuditOutcome.FAILURE


# ------------------------------------------------ acceptance 7 and tenant scoping


def test_visibility_and_tenant_scope_on_every_read_path(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    mine = approved(registry, manifest(id="acme-mine"))
    private = registry.register(
        AUTHOR, manifest(id="acme-private"), files(), visibility=Visibility.PRIVATE
    )
    shared = registry.register(
        AUTHOR,
        manifest(id="acme-shared"),
        files(),
        visibility=Visibility.SHARED,
        shared_with=["reader-1"],
    )
    colleague = who("colleague")
    # another tenant: no result, no hint, identical error for missing and foreign
    for record in (mine, private, shared):
        with pytest.raises(DefinitionNotFoundError) as foreign:
            registry.get(OTHER_TENANT_AUTHOR, record.id)
        with pytest.raises(DefinitionNotFoundError) as missing:
            registry.get(OTHER_TENANT_AUTHOR, "ndf_zzzzzz")
        assert (foreign.value.code, foreign.value.message, foreign.value.details) == (
            missing.value.code,
            missing.value.message,
            missing.value.details,
        )
    assert {r.definition_id for r in registry.list(OTHER_TENANT_AUTHOR)} >= {"switch"}
    assert not {r.definition_id for r in registry.list(OTHER_TENANT_AUTHOR)} & {
        "acme-mine",
        "acme-private",
        "acme-shared",
    }
    # inside the tenant
    seen = lambda p: {r.definition_id for r in registry.list(p)}  # noqa: E731
    assert {"acme-mine"} <= seen(colleague) and not {"acme-private", "acme-shared"} & seen(
        colleague
    )
    assert {"acme-private", "acme-shared"} <= seen(AUTHOR)
    assert "acme-shared" in seen(READER) and "acme-private" not in seen(READER)
    with pytest.raises(DefinitionNotFoundError):
        registry.get(colleague, private.id)
    # another tenant cannot mutate either, and a platform record cannot be deprecated by non-admins
    with pytest.raises(DefinitionNotFoundError):
        registry.approve(OTHER_TENANT_APPROVER, mine.id)
    switch = next(r for r in registry.list(AUTHOR) if r.definition_id == "switch")
    with pytest.raises(DefinitionNotFoundError):
        registry.submit(AUTHOR, switch.id)
    with pytest.raises(DefinitionPermissionError):
        registry.deprecate(AUTHOR, switch.id)
    # only PRIVATE, SHARED and TENANT are available to registered definitions
    with pytest.raises(PackageRejectedError):
        registry.register(AUTHOR, manifest(id="acme-plat"), files(), visibility=Visibility.PLATFORM)


def test_platform_definition_deprecation_requires_platform_admin_and_is_audited(env) -> None:
    registry, audit, _ = env
    install_starters(registry)
    switch = next(r for r in registry.list(AUTHOR) if r.definition_id == "switch")
    pin = switch.manifest.pin()

    for denied_caller in (AUTHOR, APPROVER, READER):
        with pytest.raises(DefinitionPermissionError) as err:
            registry.deprecate(denied_caller, switch.id, reason="unauthorized")
        assert err.value.code == "definition_permission_denied"
        denied_ev = audit.find(action="definition.deprecate")[-1]
        assert denied_ev.outcome is AuditOutcome.DENIED
        assert denied_ev.details["reason"] == "platform_admin_required"
        assert denied_ev.details["scope"] == "platform"

    assert registry.get(AUTHOR, switch.id).status is DefinitionStatus.APPROVED

    from cyberrange.domain import DomainValidationError

    with pytest.raises(DomainValidationError) as secret_err:
        registry.deprecate(PLATFORM_ADMIN, switch.id, reason=f"password={MARKER}")
    assert secret_err.value.code == "secret_value_forbidden"
    assert MARKER not in str(secret_err.value)
    assert registry.get(AUTHOR, switch.id).status is DefinitionStatus.APPROVED

    retired = registry.deprecate(PLATFORM_ADMIN, switch.id, reason="Superseded by switch 2.0")
    assert retired.status is DefinitionStatus.DEPRECATED
    assert retired.tenant is None
    assert retired.deprecated_by == PLATFORM_ADMIN.id
    assert retired.deprecation_reason == "Superseded by switch 2.0"
    ok_ev = audit.find(action="definition.deprecate")[-1]
    assert ok_ev.outcome is AuditOutcome.SUCCESS
    assert ok_ev.actor == PLATFORM_ADMIN.id
    assert ok_ev.details["scope"] == "platform"
    assert ok_ev.details["reason"] == "Superseded by switch 2.0"

    assert registry.resolve(pin).status is DefinitionResolutionStatus.DEPRECATED
    assert "switch" not in {
        e["definition_id"] for g in registry.palette(AUTHOR).values() for e in g
    }

    with pytest.raises(DefinitionStateError):
        registry.deprecate(PLATFORM_ADMIN, switch.id, reason="twice")


def test_a_private_draft_is_unknown_to_a_colleagues_lookup(env) -> None:
    registry, _, _ = env
    private = registry.register(AUTHOR, manifest(), files(), visibility=Visibility.PRIVATE)
    pin = private.manifest.pin()
    assert registry.lookup(tenant=TENANT, identity="author-1").resolve(pin).status is (
        DefinitionResolutionStatus.UNAPPROVED
    )
    assert registry.lookup(tenant=TENANT, identity="colleague").resolve(pin).status is (
        DefinitionResolutionStatus.UNKNOWN
    )
    assert registry.lookup(tenant=TENANT).resolve(pin).status is DefinitionResolutionStatus.UNKNOWN


def test_the_palette_groups_approved_definitions_with_search(env) -> None:
    registry, _, _ = env
    install_starters(registry)
    palette = registry.palette(READER)
    assert list(palette) == ["compute", "endpoints", "network", "security"]
    assert [e["definition_id"] for e in palette["security"]] == ["firewall", "proxy", "waf"]
    entry = palette["network"][0]
    assert set(entry) == {
        "id",
        "definition_id",
        "version",
        "display_name",
        "category",
        "kind",
        "description",
        "icon",
        "keywords",
        "ports",
        "parameter_schema",
        "default_resources",
        "health_checks",
        "pin",
        "scope",
    }
    assert entry["icon"] == {"path": "icon.png", "media_type": "image/png"}
    assert entry["pin"]["digest"].startswith("sha256:") and entry["parameter_schema"]["properties"]
    assert "switch" in entry["keywords"] or "router" in entry["keywords"]
    only = registry.palette(READER, category="compute")
    assert list(only) == ["compute"]
    found = registry.palette(READER, query="web app")
    assert [e["definition_id"] for g in found.values() for e in g] == ["waf"]
    assert [
        e["definition_id"] for g in registry.palette(READER, query="FIRE").values() for e in g
    ] == [
        "firewall",
        "waf",
    ]
    assert registry.palette(READER, query="zzz-nothing") == {}
    # drafts, in-review and deprecated versions are not offered
    draft = registry.register(AUTHOR, manifest(), files())
    assert "acme-sensor" not in {
        e["definition_id"] for g in registry.palette(AUTHOR).values() for e in g
    }
    registry.submit(AUTHOR, draft.id)
    registry.approve(APPROVER, draft.id)
    assert "acme-sensor" in {
        e["definition_id"] for g in registry.palette(AUTHOR).values() for e in g
    }
    registry.deprecate(AUTHOR, draft.id)
    assert "acme-sensor" not in {
        e["definition_id"] for g in registry.palette(AUTHOR).values() for e in g
    }
    # tenant scope: another tenant sees platform entries only
    mine = approved(registry, manifest(id="acme-tenant-only"))
    assert mine is not None
    others = {e["definition_id"] for g in registry.palette(OTHER_TENANT_AUTHOR).values() for e in g}
    assert "acme-tenant-only" not in others and "switch" in others


def test_the_palette_shows_the_latest_approved_version_only(env) -> None:
    registry, _, _ = env
    approved(registry, manifest(version="1.0.0"))
    approved(registry, manifest(version="1.10.0"))
    approved(registry, manifest(version="1.2.0"))
    entries = [e for g in registry.palette(AUTHOR).values() for e in g]
    assert [(e["definition_id"], e["version"]) for e in entries] == [("acme-sensor", "1.10.0")]


def test_iac_content_needs_the_manage_permission(env) -> None:
    registry, audit, _ = env
    record = approved(registry)
    # neither the palette nor the record view of a reader mentions iac
    palette_text = repr(registry.palette(READER))
    detail = registry.detail(READER, record.id)
    for text in (palette_text, repr(detail)):
        assert "iac/" not in text and "main.sim" not in text
    assert "files" not in detail and detail["engine"] == {"name": "simulated"}
    with pytest.raises(DefinitionPermissionError):
        registry.read_file(READER, record.id, SIM_FILE)
    assert audit.events[-1].outcome is AuditOutcome.DENIED
    # a manager sees file names, entry point and content
    managed = registry.detail(AUTHOR, record.id)
    assert [f["path"] for f in managed["files"]] == [SIM_FILE]
    assert managed["engine"]["entry_point"] == SIM_FILE
    assert registry.read_file(AUTHOR, record.id, SIM_FILE).startswith(b"engine: simulated")
    # the icon is not iac content
    icon = starter_packages()[0].files[ICON_FILE]
    with_icon = approved(registry, manifest(id="acme-iconic"), f=files(**{ICON_FILE: icon}))
    assert registry.read_file(READER, with_icon.id, ICON_FILE) == icon


def test_list_is_deterministic_and_filters_by_status(env) -> None:
    registry, _, _ = env
    registry.register(AUTHOR, manifest(id="b-node", version="1.10.0"), files())
    registry.register(AUTHOR, manifest(id="b-node", version="1.2.0"), files())
    registry.register(AUTHOR, manifest(id="a-node"), files())
    assert [(r.definition_id, r.version) for r in registry.list(AUTHOR)] == [
        ("a-node", "1.0.0"),
        ("b-node", "1.2.0"),
        ("b-node", "1.10.0"),
    ]
    assert registry.list(AUTHOR, status=DefinitionStatus.APPROVED) == ()


# ------------------------------------------------------------------ store details


def test_the_sqlite_store_survives_a_reopen_and_blocks_direct_rewrites(tmp_path: Path) -> None:
    registry, _, store = make_registry("sqlite", tmp_path)
    record = approved(registry)
    store.close()  # type: ignore[attr-defined]
    registry2, _, store2 = make_registry("sqlite", tmp_path)
    assert registry2.get(AUTHOR, record.id).status is DefinitionStatus.APPROVED
    assert registry2.load_package(record.id).digest == record.package_digest
    db = sqlite3.connect(tmp_path / "defs.db")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM definitions")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE definitions SET package_digest = 'x'")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE definitions SET version = '9.9.9'")
    db.close()
    store2.close()  # type: ignore[attr-defined]


def test_direct_sql_cannot_move_a_definition_outside_the_forward_transitions(
    tmp_path: Path,
) -> None:
    registry, _, store = make_registry("sqlite", tmp_path)
    record = approved(registry)
    draft = registry.register(AUTHOR, manifest(id="acme-draft"), files())
    db = store._db  # type: ignore[attr-defined]
    with pytest.raises(sqlite3.DatabaseError):  # backwards
        db.execute("UPDATE definitions SET status = 'draft' WHERE record_id = ?", (record.id,))
    with pytest.raises(sqlite3.DatabaseError):  # skipping review
        db.execute("UPDATE definitions SET status = 'approved' WHERE record_id = ?", (draft.id,))
    assert registry.get(AUTHOR, record.id).status is DefinitionStatus.APPROVED
    assert registry.get(AUTHOR, draft.id).status is DefinitionStatus.DRAFT


def test_a_record_whose_columns_disagree_with_its_data_is_refused(tmp_path: Path) -> None:
    """Even if the triggers were dropped, loading verifies status, ID and package digest
    against the record itself and fails closed with a stable code."""
    registry, _, store = make_registry("sqlite", tmp_path)
    record = approved(registry)
    other = registry.register(AUTHOR, manifest(id="acme-other"), files())
    db = store._db  # type: ignore[attr-defined]
    db.execute("DROP TRIGGER definitions_forward_only")
    db.execute("DROP TRIGGER definitions_identity")
    db.execute("UPDATE definitions SET status = 'draft' WHERE record_id = ?", (record.id,))
    with pytest.raises(DefinitionIntegrityError) as info:
        store.get(record.id)
    assert info.value.code == "definition_integrity_failed"
    db.execute("UPDATE definitions SET status = 'approved' WHERE record_id = ?", (record.id,))
    assert store.get(record.id).status is DefinitionStatus.APPROVED
    db.execute(
        "UPDATE definitions SET package_digest = ? WHERE record_id = ?",
        ("sha256:" + "2" * 64, record.id),
    )
    with pytest.raises(DefinitionIntegrityError):
        store.get(record.id)
    with pytest.raises(DefinitionIntegrityError):  # list never skips a bad row silently
        store.list()
    assert other.id  # the untouched record was fine


def test_a_forged_approval_in_the_data_is_refused_on_load(tmp_path: Path) -> None:
    """Approved by the author, or approved with nobody recorded: the record is invalid."""
    registry, _, store = make_registry("sqlite", tmp_path)
    record = registry.register(AUTHOR, manifest(), files())
    db = store._db  # type: ignore[attr-defined]
    db.execute("DROP TRIGGER definitions_forward_only")
    forged = json.loads(store.get(record.id).to_json())
    forged["manifest"]["status"] = "approved"
    forged["submitted_by"] = "author-1"
    forged["approved_by"] = "author-1"  # the author approving their own work
    db.execute(
        "UPDATE definitions SET status = 'approved', data = ? WHERE record_id = ?",
        (json.dumps(forged), record.id),
    )
    with pytest.raises(DefinitionIntegrityError):
        store.get(record.id)
    forged["approved_by"] = None
    db.execute(
        "UPDATE definitions SET data = ? WHERE record_id = ?", (json.dumps(forged), record.id)
    )
    with pytest.raises(DefinitionIntegrityError):
        store.get(record.id)


def test_a_submitted_private_draft_can_be_reviewed_by_approvers_of_its_tenant(env) -> None:
    registry, _, _ = env
    private = registry.register(AUTHOR, manifest(), files(), visibility=Visibility.PRIVATE)
    # while it is a draft only its author sees it, approvers included
    with pytest.raises(DefinitionNotFoundError):
        registry.get(APPROVER, private.id)
    assert registry.list(APPROVER) == ()
    registry.submit(AUTHOR, private.id)
    assert registry.get(APPROVER, private.id).status is DefinitionStatus.IN_REVIEW
    assert [r.id for r in registry.list(APPROVER)] == [private.id]
    # a colleague without the approve permission still sees nothing
    with pytest.raises(DefinitionNotFoundError):
        registry.get(who("colleague"), private.id)
    with pytest.raises(DefinitionNotFoundError):
        registry.get(READER, private.id)
    # never across tenants, even for an approver
    with pytest.raises(DefinitionNotFoundError):
        registry.get(OTHER_TENANT_APPROVER, private.id)
    with pytest.raises(DefinitionNotFoundError):
        registry.approve(OTHER_TENANT_APPROVER, private.id)
    assert registry.list(OTHER_TENANT_APPROVER) == ()
    done = registry.approve(APPROVER, private.id)
    assert done.status is DefinitionStatus.APPROVED and done.visibility is Visibility.PRIVATE
    # the approver can still read what they approved; others still cannot see the private one
    assert registry.get(APPROVER, private.id).approved_by == "approver-1"
    with pytest.raises(DefinitionNotFoundError):
        registry.get(who("colleague"), private.id)
    assert private.id not in {r.id for r in registry.list(who("colleague"))}


def test_stores_refuse_immutable_field_changes(env) -> None:
    _, _, store = env
    registry = env[0]
    record = registry.register(AUTHOR, manifest(), files())
    for changes in (
        {"author": "someone-else"},
        {"package_digest": "sha256:" + "1" * 64},
        {"manifest": record.manifest.evolve(description="sneaky")},
        {"visibility": Visibility.PRIVATE},
    ):
        tampered: DefinitionRecord = record.evolve(**changes)
        with pytest.raises(DefinitionVersionConflictError):
            store.update(tampered)
    with pytest.raises(DefinitionNotFoundError):
        store.get("ndf_missing")
    with pytest.raises(DefinitionVersionConflictError):
        store.add(record, files())  # duplicate id/version
