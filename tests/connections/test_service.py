"""The connection service (T46 acceptance 1-8), over in-memory and sqlite stores."""

from __future__ import annotations

import logging
import threading
from typing import Any

import pytest

from cyberrange.adapters import ProbeResult, ProbeTarget
from cyberrange.adapters.mock import MockComputeAdapter
from cyberrange.connections import (
    ConnectionDisabledError,
    ConnectionInUseError,
    ConnectionPermissionError,
    ConnectionScope,
    ConnectionStatus,
    ConnectionUsage,
    SecretUnresolvedError,
)
from cyberrange.domain import (
    AuditOutcome,
    ConflictError,
    CyberRangeError,
    DomainValidationError,
    HealthStatus,
    NotFoundError,
)

from .conftest import (
    ADMIN,
    ADMIN_B,
    MARKER,
    REF,
    ROOT,
    TENANT,
    USER,
    USER_B,
    VIEWER,
    Harness,
)

# --------------------------------------------------------------------- 2. validation


def problems(exc: DomainValidationError) -> set[tuple[str, str]]:
    return {(p["path"], p["code"]) for p in exc.details["problems"]}


def test_create_stores_endpoint_settings_and_a_reference(h: Harness) -> None:
    created = h.service.create(
        ADMIN,
        name="Lab vCenter",
        connection_type="vcenter",
        endpoint="vc1.lab.example:443",
        settings={"username": "svc", "datacenter": "dc1"},
        credential=REF,
    )
    assert created.endpoint == "vc1.lab.example:443"
    assert dict(created.settings) == {"username": "svc", "datacenter": "dc1"}
    assert created.credential is not None and str(created.credential) == REF
    assert created.tls_verify is True and created.status is ConnectionStatus.ENABLED
    assert created.owner == ADMIN.id and created.tenant == TENANT
    assert h.store.get(created.id) == created


def test_unknown_type_is_rejected(h: Harness) -> None:
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(ADMIN, name="x", connection_type="mainframe")
    assert caught.value.code == "unknown_connection_type"


def test_missing_required_setting_is_rejected(h: Harness) -> None:
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(
            ADMIN, name="x", connection_type="vcenter", endpoint="vc.example", credential=REF
        )
    assert ("username", "missing_setting") in problems(caught.value)
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(
            ADMIN,
            name="x",
            connection_type="vcenter",
            settings={"username": "svc"},
            credential=REF,
        )
    assert ("endpoint", "missing_setting") in problems(caught.value)


@pytest.mark.parametrize(
    "settings,expected",
    [
        ({"username": "svc", "password": "hunter2-MARKER"}, ("password", "secret_in_setting")),
        ({"username": "svc", "api_token": "x"}, ("api_token", "secret_in_setting")),
        (
            {"username": "svc", "datacenter": "password=hunter2-MARKER"},
            ("datacenter", "secret_in_setting"),
        ),
        ({"username": "https://svc:hunter2-MARKER@vc"}, ("username", "secret_in_setting")),
        ({"username": "svc", "bogus": "x"}, ("bogus", "unknown_setting")),
        ({"username": 5}, ("username", "invalid_setting_type")),
    ],
)
def test_a_secret_in_a_non_secret_field_is_rejected_and_never_echoed(
    h: Harness, settings: dict[str, Any], expected: tuple[str, str]
) -> None:
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(
            ADMIN,
            name="x",
            connection_type="vcenter",
            endpoint="vc.example",
            settings=settings,
            credential=REF,
        )
    assert expected in problems(caught.value)
    assert "hunter2" not in str(caught.value.to_dict())


@pytest.mark.parametrize(
    "endpoint", ["https://vc.example", "vc.example/path", "u:p@vc.example", "a b"]
)
def test_an_endpoint_is_host_and_port_only(h: Harness, endpoint: str) -> None:
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(
            ADMIN,
            name="x",
            connection_type="vcenter",
            endpoint=endpoint,
            settings={"username": "svc"},
            credential=REF,
        )
    assert ("endpoint", "invalid_endpoint") in problems(caught.value)


def test_a_raw_credential_value_instead_of_a_reference_is_rejected_without_echo(h: Harness) -> None:
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(
            ADMIN,
            name="x",
            connection_type="vcenter",
            endpoint="vc.example",
            settings={"username": "svc"},
            credential=MARKER,
        )
    assert MARKER not in str(caught.value.to_dict()) and MARKER not in str(caught.value)


def test_credential_rules_follow_the_type(h: Harness) -> None:
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(
            ADMIN,
            name="x",
            connection_type="vcenter",
            endpoint="vc.example",
            settings={"username": "svc"},
        )
    assert caught.value.code == "credential_required"
    with pytest.raises(DomainValidationError) as caught:
        h.service.create(ADMIN, name="y", connection_type="simulated", credential=REF)
    assert caught.value.code == "credential_not_accepted"


def test_a_secret_looking_name_is_rejected(h: Harness) -> None:
    with pytest.raises(DomainValidationError):
        h.service.create(ADMIN, name="password=hunter2-MARKER", connection_type="simulated")


def test_names_are_unique_per_owner_scope_ignoring_case(h: Harness) -> None:
    h.simulated(name="Alpha")
    with pytest.raises(ConflictError) as caught:
        h.simulated(name="alpha")
    assert caught.value.code == "connection_name_taken"
    h.simulated(ADMIN_B, name="alpha")  # another tenant may reuse it


def test_settings_defaults_apply(h: Harness) -> None:
    created = h.service.create(ADMIN, name="d", connection_type="simulated")
    assert created.settings["simulate"] == "healthy" and created.settings["latency_ms"] == 3


def test_update_changes_fields_and_is_optimistic(h: Harness) -> None:
    cid = h.vcenter()
    first = h.service.update(ADMIN, cid, description="lab", tls_verify=False)
    assert first.revision == 2 and first.tls_verify is False
    moved = h.service.update(ADMIN, cid, endpoint="vc2.lab.example", expected_revision=2)
    assert (
        moved.endpoint == "vc2.lab.example" and dict(moved.settings)["username"] == "svc-cyberrange"
    )
    with pytest.raises(ConflictError) as caught:
        h.service.update(ADMIN, cid, description="stale", expected_revision=1)
    assert caught.value.code == "connection_revision_conflict"
    assert caught.value.details["current_revision"] == 3
    with pytest.raises(DomainValidationError):
        h.service.update(ADMIN, cid, settings={"username": "svc", "password": "x"})


# ----------------------------------------------------------- 3. test-connection outcomes


@pytest.mark.parametrize(
    "simulate,status,reason",
    [
        ("healthy", HealthStatus.HEALTHY, "ok"),
        ("degraded", HealthStatus.DEGRADED, "degraded"),
        ("down", HealthStatus.DOWN, "unhealthy"),
        ("unreachable", HealthStatus.DOWN, "unreachable"),
        ("timeout", HealthStatus.DOWN, "timeout"),
        ("tls_failure", HealthStatus.DOWN, "tls_verification_failed"),
        ("auth_failure", HealthStatus.DOWN, "auth_failed"),
    ],
)
def test_each_simulated_outcome_has_a_status_and_a_stable_reason(
    h: Harness, simulate: str, status: HealthStatus, reason: str
) -> None:
    cid = h.simulated(settings={"simulate": simulate})
    result = h.service.test(ADMIN, cid)
    assert (result.status, result.reason) == (status, reason)
    assert h.service.get(ADMIN, cid)[0].last_probe == result
    event = h.audit.find(action="connection.test", subject_id=cid)[-1]
    assert event.details["reason"] == reason


def test_a_tls_failure_is_never_accepted_silently(h: Harness) -> None:
    verified = h.simulated(name="v", settings={"simulate": "tls_failure"})
    assert h.service.test(ADMIN, verified).status is HealthStatus.DOWN
    # even when the operator turned verification off, the answer is not "healthy"
    lax = h.simulated(name="l", settings={"simulate": "tls_failure"}, tls_verify=False)
    result = h.service.test(ADMIN, lax)
    assert result.status is HealthStatus.DEGRADED
    assert result.reason == "tls_verification_disabled"
    plain = h.simulated(name="p", tls_verify=False)
    assert h.service.test(ADMIN, plain).reason == "tls_verification_disabled"


def test_a_latency_beyond_the_deadline_is_a_timeout(h: Harness) -> None:
    cid = h.simulated(settings={"latency_ms": 20000})
    result = h.service.test(ADMIN, cid, timeout_seconds=1)
    assert (result.status, result.reason) == (HealthStatus.DOWN, "timeout")


def test_a_probe_that_never_answers_is_down_at_the_deadline(h: Harness) -> None:
    release = threading.Event()

    class Hangs(MockComputeAdapter):
        def probe(self, target: ProbeTarget | None = None, **_: Any) -> ProbeResult:
            release.wait(10)
            raise AssertionError("unreachable")

    h.service.adapters = {"simulated": _as(Hangs, h)}
    cid = h.simulated()
    try:
        result = h.service.test(ADMIN, cid, timeout_seconds=0.1)
    finally:
        release.set()
    assert (result.status, result.reason) == (HealthStatus.DOWN, "timeout")


def test_a_probe_that_raises_is_down_and_its_text_is_dropped(h: Harness) -> None:
    class Boom(MockComputeAdapter):
        def probe(self, target: ProbeTarget | None = None, **_: Any) -> ProbeResult:
            raise RuntimeError(f"connect failed with {MARKER}")

    h.service.adapters = {"simulated": _as(Boom, h)}
    result = h.service.test(ADMIN, h.simulated())
    assert (result.status, result.reason) == (HealthStatus.DOWN, "probe_error")
    assert MARKER not in result.model_dump_json()


def test_a_type_without_an_adapter_is_not_probed(h: Harness) -> None:
    cid = h.vcenter()
    result = h.service.test(ADMIN, cid)
    assert (result.status, result.reason) == (HealthStatus.DOWN, "not_configured")


def test_a_disabled_connection_is_not_probed(h: Harness) -> None:
    cid = h.simulated()
    h.service.set_status(ADMIN, cid, ConnectionStatus.DISABLED)
    assert h.service.test(ADMIN, cid).reason == "disabled"


def test_an_unresolvable_credential_makes_the_probe_down(h: Harness) -> None:
    h.service.adapters = {"vcenter": _live_adapter(h)}
    cid = h.vcenter(credential="secret://tenants/acme/missing")
    result = h.service.test(ADMIN, cid)
    assert (result.status, result.reason) == (HealthStatus.DOWN, "credential_unresolved")


def test_a_live_style_adapter_receives_the_credential_only_through_the_target(
    h: Harness,
) -> None:
    seen: list[str] = []
    h.service.adapters = {"vcenter": _live_adapter(h, seen)}
    cid = h.vcenter()
    result = h.service.test(ADMIN, cid)
    assert result.status is HealthStatus.HEALTHY
    assert seen == [MARKER]  # the adapter could read it; nothing else carries it


def _as(cls: type[MockComputeAdapter], h: Harness) -> MockComputeAdapter:
    base = h.service.adapters["simulated"]
    assert isinstance(base, MockComputeAdapter)
    return cls(
        provider=base.mock,
        manifest=base.manifest,
        clock=h.clock,
        ids=base.ids,
        audit=h.audit,
    )


def _live_adapter(h: Harness, seen: list[str] | None = None) -> MockComputeAdapter:
    class Live(MockComputeAdapter):
        def probe(self, target: ProbeTarget | None = None, **_: Any) -> ProbeResult:
            from cyberrange.adapters import ProbeReason

            assert target is not None and target.credential is not None
            try:
                value = target.credential()
            except CyberRangeError:
                return ProbeResult(
                    status=HealthStatus.DOWN,
                    reason=ProbeReason.CREDENTIAL_UNRESOLVED.value,
                    observed_at=self.clock.now(),
                )
            if seen is not None:
                seen.append(value)
            return ProbeResult(
                status=HealthStatus.HEALTHY, reason="ok", observed_at=self.clock.now()
            )

    return _as(Live, h)


# --------------------------------------------------------------- 4. delete and disable


def test_delete_is_refused_while_referenced_and_lists_what_refers(h: Harness) -> None:
    cid = h.vcenter()
    h.use(
        ConnectionUsage("scenario", "scn_000001", "Branch office", TENANT),
        ConnectionUsage("instance", "ins_000001", "Branch office run", TENANT),
    )
    with pytest.raises(ConnectionInUseError) as caught:
        h.service.delete(ADMIN, cid)
    assert caught.value.code == "connection_in_use"
    used = caught.value.details["used_by"]
    assert {(u["kind"], u["id"]) for u in used} == {
        ("scenario", "scn_000001"),
        ("instance", "ins_000001"),
    }
    assert h.store.get(cid)  # still there
    assert [u.kind for u in h.service.usage_of(ADMIN, cid)] == ["instance", "scenario"]


def test_an_unreferenced_connection_is_deleted_and_audited(h: Harness) -> None:
    cid = h.vcenter()
    h.service.delete(ADMIN, cid)
    with pytest.raises(NotFoundError):
        h.store.get(cid)
    assert h.audit.find(action="connection.delete", outcome=AuditOutcome.SUCCESS)


def test_a_disabled_connection_fails_new_launches_closed_but_allows_teardown(h: Harness) -> None:
    cid = h.vcenter()
    ref = h.service.select_for_launch(USER, cid).reference()
    h.service.set_status(ADMIN, cid, ConnectionStatus.DISABLED)
    with pytest.raises(ConnectionDisabledError) as caught:
        h.service.select_for_launch(USER, cid)
    assert caught.value.code == "connection_disabled" and "disabled" in str(caught.value)
    with pytest.raises(ConnectionDisabledError):
        h.service.target_for(ref, tenant=TENANT, new_launch=True)
    target = h.service.target_for(ref, tenant=TENANT, new_launch=False)  # teardown still served
    assert target.endpoint == "vc1.lab.example:443"
    h.service.set_status(ADMIN, cid, ConnectionStatus.ENABLED)
    assert h.service.select_for_launch(USER, cid).id == cid


# -------------------------------------------------------------- 5. use versus manage


def test_a_use_only_caller_selects_but_cannot_manage(h: Harness) -> None:
    cid = h.vcenter()
    assert h.service.select_for_launch(USER, cid).reference().connection_type == "vcenter"
    connection, may_manage = h.service.get(USER, cid)
    assert may_manage is False and connection.id == cid
    listed = h.service.list_for(USER)
    assert [(c.id, m) for c, m in listed] == [(cid, False)]
    for denied in (
        lambda: h.service.update(USER, cid, description="x"),
        lambda: h.service.test(USER, cid),
        lambda: h.service.rotate(USER, cid),
        lambda: h.service.delete(USER, cid),
        lambda: h.service.usage_of(USER, cid),
        lambda: h.service.set_status(USER, cid, ConnectionStatus.DISABLED),
        lambda: h.service.create(USER, name="n", connection_type="simulated"),
    ):
        with pytest.raises(ConnectionPermissionError):
            denied()


def test_a_caller_with_neither_right_gets_nothing(h: Harness) -> None:
    cid = h.vcenter()
    assert h.service.list_for(VIEWER) == ()
    for call in (
        lambda: h.service.get(VIEWER, cid),
        lambda: h.service.select_for_launch(VIEWER, cid),
    ):
        with pytest.raises(ConnectionPermissionError):
            call()
    assert h.audit.find(outcome=AuditOutcome.DENIED)


# ---------------------------------------------------------------------- 7. rotation


def test_rotation_moves_new_operations_to_the_new_version_and_pins_running_ones(
    h: Harness,
) -> None:
    seen: list[str] = []
    h.service.adapters = {"vcenter": _live_adapter(h, seen)}
    cid = h.vcenter()
    started = h.service.select_for_launch(USER, cid).reference()
    assert started.secret_version == 1
    h.secrets.put(REF, "second-value", 2)
    rotated = h.service.rotate(ADMIN, cid)
    assert rotated.secret_version == 2 and rotated.revision == 2
    fresh = h.service.select_for_launch(USER, cid).reference()
    assert fresh.secret_version == 2
    old = h.service.target_for(started, tenant=TENANT, new_launch=False)
    new = h.service.target_for(fresh, tenant=TENANT, new_launch=True)
    assert old.credential is not None and new.credential is not None
    assert old.credential() == MARKER  # the running operation finishes with its version
    assert new.credential() == "second-value"
    event = h.audit.find(action="connection.rotate", subject_id=cid)[-1]
    assert event.details["new_version"] == 2 and event.details["previous_version"] == 1


def test_rotation_to_a_new_reference_and_an_unprovisioned_version_is_refused(h: Harness) -> None:
    cid = h.vcenter()
    with pytest.raises(SecretUnresolvedError) as caught:
        h.service.rotate(ADMIN, cid)  # nobody provisioned version 2
    assert caught.value.details["ref"] == REF and MARKER not in str(caught.value.to_dict())
    assert h.service.get(ADMIN, cid)[0].secret_version == 1  # unchanged
    h.secrets.put("secret://tenants/acme/vc1-new", "n", 2)
    moved = h.service.rotate(ADMIN, cid, new_ref="secret://tenants/acme/vc1-new")
    assert str(moved.credential) == "secret://tenants/acme/vc1-new"
    assert str(moved.credential_for(1)) == REF  # history is kept for running operations


def test_a_type_without_credentials_cannot_rotate(h: Harness) -> None:
    with pytest.raises(DomainValidationError):
        h.service.rotate(ADMIN, h.simulated())


# --------------------------------------------------------------------- 8. tenancy


def test_connections_are_tenant_scoped_on_every_read_path(h: Harness) -> None:
    cid = h.vcenter()
    assert h.service.list_for(ADMIN_B) == ()
    assert h.service.list_for(USER_B) == ()
    probes = (
        lambda: h.service.get(ADMIN_B, cid),
        lambda: h.service.update(ADMIN_B, cid, description="x"),
        lambda: h.service.test(ADMIN_B, cid),
        lambda: h.service.delete(ADMIN_B, cid),
        lambda: h.service.select_for_launch(USER_B, cid),
        lambda: h.service.usage_of(ADMIN_B, cid),
    )
    for probe in probes:
        with pytest.raises(NotFoundError) as foreign:
            probe()
        with pytest.raises(NotFoundError) as missing:
            h.service.get(ADMIN_B, "con_999999")
        assert foreign.value.to_dict() == missing.value.to_dict()
    ref = h.service.get(ADMIN, cid)[0].reference()
    with pytest.raises(NotFoundError):
        h.service.target_for(ref, tenant="globex", new_launch=True)


def test_a_platform_connection_is_usable_only_by_tenants_it_is_shared_with(h: Harness) -> None:
    with pytest.raises(ConnectionPermissionError):  # a tenant administrator cannot create one
        h.service.create(
            ADMIN, name="p", connection_type="simulated", scope=ConnectionScope.PLATFORM
        )
    shared = h.service.create(
        ROOT,
        name="shared-gw",
        connection_type="simulated",
        scope=ConnectionScope.PLATFORM,
        shared_with=["acme"],
    )
    assert shared.tenant is None and shared.shared_with == ("acme",)
    # shared tenant: use, read, but never manage
    assert [(c.id, m) for c, m in h.service.list_for(USER)] == [(shared.id, False)]
    assert h.service.select_for_launch(USER, shared.id).id == shared.id
    with pytest.raises(ConnectionPermissionError):
        h.service.update(ADMIN, shared.id, description="x")
    with pytest.raises(ConnectionPermissionError):
        h.service.delete(ADMIN, shared.id)
    # an unshared tenant sees nothing and gets a plain 404
    assert h.service.list_for(USER_B) == ()
    with pytest.raises(NotFoundError):
        h.service.select_for_launch(USER_B, shared.id)
    # sharing changes take effect at once
    h.service.update(ROOT, shared.id, shared_with=["globex"])
    with pytest.raises(NotFoundError):
        h.service.select_for_launch(USER, shared.id)
    assert h.service.select_for_launch(USER_B, shared.id).id == shared.id


def test_a_tenant_connection_cannot_be_shared(h: Harness) -> None:
    with pytest.raises(DomainValidationError):
        h.simulated(shared_with=["globex"])


def test_platform_admin_sees_platform_connections_and_not_other_tenants_private_ones(
    h: Harness,
) -> None:
    mine = h.simulated(ADMIN_B, name="b-private")
    platform = h.service.create(
        ROOT, name="plat", connection_type="simulated", scope=ConnectionScope.PLATFORM
    )
    ids = {c.id for c, _ in h.service.list_for(ROOT)}
    assert platform.id in ids and mine not in ids
    with pytest.raises(NotFoundError):
        h.service.get(ROOT, mine)


def test_deleting_a_shared_platform_connection_is_blocked_by_any_tenants_use(h: Harness) -> None:
    platform = h.service.create(
        ROOT,
        name="plat",
        connection_type="simulated",
        scope=ConnectionScope.PLATFORM,
        shared_with=["acme"],
    )
    h.use(ConnectionUsage("instance", "ins_000009", "Acme run", "acme"))
    with pytest.raises(ConnectionInUseError) as caught:
        h.service.delete(ROOT, platform.id)
    assert caught.value.details["used_by_count"] == 1


# ------------------------------------------------- 1. no secret anywhere (service level)


def test_the_marker_secret_appears_nowhere(h: Harness, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    h.service.adapters = {"vcenter": _live_adapter(h, seen)}
    outputs: list[str] = []
    cid = h.vcenter()
    h.secrets.put(REF, "next-" + MARKER, 2)
    for step in (
        lambda: h.service.get(ADMIN, cid)[0],
        lambda: h.service.list_for(ADMIN),
        lambda: h.service.test(ADMIN, cid),
        lambda: h.service.update(ADMIN, cid, description="d"),
        lambda: h.service.rotate(ADMIN, cid),
        lambda: h.service.select_for_launch(USER, cid),
        lambda: h.service.usage_of(ADMIN, cid),
    ):
        outputs.append(repr(step()))
    target = h.service.target_for(
        h.service.get(ADMIN, cid)[0].reference(), tenant=TENANT, new_launch=True
    )
    outputs += [repr(target), str(target)]
    with pytest.raises(SecretUnresolvedError) as caught:
        h.service.rotate(ADMIN, cid)
    outputs.append(str(caught.value.to_dict()))
    outputs += [e.to_json() for e in h.audit.events]
    outputs += [r.getMessage() for r in caplog.records]
    blob = "\n".join(outputs)
    assert seen and MARKER not in blob and "next-" not in blob
    stored = [h.store.get(cid).to_json()]
    if h.path is not None:
        stored.append(h.path.read_bytes().decode("latin-1"))
    assert MARKER not in "".join(stored)


def test_every_state_change_is_audited_with_actor_and_connection(h: Harness) -> None:
    cid = h.vcenter()
    h.service.update(ADMIN, cid, description="x")
    h.service.set_status(ADMIN, cid, ConnectionStatus.DISABLED)
    h.service.set_status(ADMIN, cid, ConnectionStatus.ENABLED)
    h.secrets.put(REF, "v2", 2)
    h.service.rotate(ADMIN, cid)
    h.service.delete(ADMIN, cid)
    actions = [e.action for e in h.audit.find(subject_id=cid)]
    assert actions == [
        "connection.create",
        "connection.update",
        "connection.disable",
        "connection.enable",
        "connection.rotate",
        "connection.delete",
    ]
    assert all(e.actor == ADMIN.id and e.tenant == TENANT for e in h.audit.find(subject_id=cid))


def test_the_adapter_never_sees_an_endpoint_or_secret_in_a_reference(h: Harness) -> None:
    cid = h.vcenter()
    ref = h.service.get(ADMIN, cid)[0].reference()
    dumped = ref.model_dump_json()
    assert "vc1.lab" not in dumped and REF not in dumped and MARKER not in dumped
