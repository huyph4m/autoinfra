"""Decision D17: initial assignments come from configuration, applied at start-up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from cyberrange.api import create_app
from cyberrange.api.settings import BootstrapAssignmentSettings, Settings
from cyberrange.domain import (
    DEFAULT_EPOCH,
    DomainValidationError,
    FixedClock,
    Principal,
    RandomIdFactory,
    Role,
    SafetyClass,
)

from ..core.harness import BOOTSTRAP_ENV, ROOT_LOGIN, ROOT_PASSWORD, TENANT
from .conftest import OTHER_TENANT, RbacApp, settings


def entry(user: str = ROOT_LOGIN, role: str = "security_approver", tenant: str = TENANT) -> Any:
    return BootstrapAssignmentSettings(user=user, role=role, tenant=tenant)


def with_entries(*entries: Any, **over: Any) -> Settings:
    return settings(bootstrap_assignments=entries, **over)


def test_a_seeded_security_approver_can_then_approve(make_rbac_app: Any) -> None:
    app: RbacApp = make_rbac_app(settings=with_entries(entry(), entry(role="network_approver")))
    root = app.people[ROOT_LOGIN]
    user = app.services.identity.get_user(actor=root.id, scope=None, user_id=root.id)
    roles = app.services.role_source.roles_for(user, TENANT)
    assert {"security_approver", "network_approver", "platform_admin"} <= set(roles)
    assert set(app.get("/auth/me", root).json()["roles_by_tenant"][TENANT]) >= {
        "security_approver",
        "network_approver",
    }
    approver = Principal(id=user.id, tenant=TENANT, roles=roles)
    requester = Principal(id="usr_requester", tenant=TENANT, roles=("trainer",))
    request = app.services.approvals.request(
        requester=requester,
        subject_type="run_manifest",
        subject_id="run_1",
        subject_hash="sha256:" + "1" * 64,
        correlation_id="cor_1",
        safety_class=SafetyClass.LIVE_FIRE_POC,
    )
    assert Role.SECURITY_APPROVER in request.required_roles
    approval = app.services.approvals.approve(
        request.id,
        approver=approver,
        role=Role.SECURITY_APPROVER,
        subject_hash=request.subject_hash,
    )
    assert approval.approver_role is Role.SECURITY_APPROVER and approval.approver == user.id
    # the seed is audited with a system actor, once per entry
    events = [e for e in app.audit_events() if e.action == "rbac.assignment_create"]
    assert [e.actor for e in events] == ["system.bootstrap"] * 2
    assert {e.details["role"] for e in events} == {"security_approver", "network_approver"}
    assert all(e.details["source"] == "bootstrap" and e.tenant == TENANT for e in events)


def test_the_api_still_cannot_mint_an_approver(rapp: RbacApp, root: Any) -> None:
    refused = rapp.post(
        "/rbac/assignments", root, {"user_id": root.id, "role": "security_approver"}
    )
    assert refused.status_code == 403 and refused.json()["code"] == "grant_exceeds_caller"


def test_a_restart_adds_no_rows_and_no_audit_events(make_rbac_app: Any, tmp_path: Path) -> None:
    config = with_entries(entry(), storage="sqlite", data_dir=tmp_path / "data")
    ids = RandomIdFactory()
    first = make_rbac_app(settings=config, ids=ids)
    stored = first.source.store.assignments()
    assert [(a.role, a.tenant, a.created_by) for a in stored] == [
        ("security_approver", TENANT, "system.bootstrap")
    ]
    before = len(first.audit_events())
    first.client.close()
    first.services.close()

    second = make_rbac_app(settings=config, ids=ids)
    assert second.source.store.assignments() == stored  # same row, not a second one
    assert len(second.audit_events()) == before  # and no second event


@pytest.mark.parametrize(
    ("bad", "code"),
    [
        (entry(user="nobody"), "bootstrap_user_unknown"),
        (entry(user="Not A Login!"), "bootstrap_user_unknown"),
        (entry(role="no_such_role"), "bootstrap_role_invalid"),
        (entry(role="acme.custom_role"), "bootstrap_role_invalid"),
        (entry(role="platform_admin"), "bootstrap_role_invalid"),
        (entry(tenant=OTHER_TENANT), "bootstrap_tenant_unknown"),
    ],
)
def test_a_bad_entry_refuses_to_start(bad: Any, code: str) -> None:
    with pytest.raises(DomainValidationError) as info:
        create_app(
            with_entries(entry(role="viewer"), bad),
            clock=FixedClock(DEFAULT_EPOCH),
            ids=RandomIdFactory(),
            environ=BOOTSTRAP_ENV,
        )
    assert info.value.code == code


def test_a_static_role_source_cannot_take_bootstrap_assignments() -> None:
    from cyberrange.api.roles import StaticRoleSource

    with pytest.raises(DomainValidationError) as info:
        create_app(with_entries(entry()), role_source=StaticRoleSource(), environ=BOOTSTRAP_ENV)
    assert info.value.code == "invalid_settings"


def test_the_environment_form_follows_the_bootstrap_admin_pattern() -> None:
    env = {"CYBERRANGE_BOOTSTRAP_ASSIGNMENTS": "root:security_approver:acme, ops:tenant_admin:acme"}
    parsed = Settings.from_env(env)
    assert [(a.user, a.role, a.tenant) for a in parsed.bootstrap_assignments] == [
        ("root", "security_approver", "acme"),
        ("ops", "tenant_admin", "acme"),
    ]
    assert Settings.from_env({}).bootstrap_assignments == ()
    for malformed in ("root:security_approver", "root::acme", "a:b:c:d"):
        with pytest.raises(DomainValidationError) as info:
            Settings.from_env({"CYBERRANGE_BOOTSTRAP_ASSIGNMENTS": malformed})
        assert info.value.code == "invalid_settings"
    with pytest.raises(ValidationError):  # unknown keys are refused like every setting
        BootstrapAssignmentSettings.model_validate(
            {"user": "a", "role": "b", "tenant": "c", "x": 1}
        )


def test_an_environment_seeded_app_starts_and_grants(tmp_path: Path) -> None:
    config = Settings.model_validate(
        {
            **settings().model_dump(),
            "bootstrap_assignments": Settings.from_env(
                {"CYBERRANGE_BOOTSTRAP_ASSIGNMENTS": f"{ROOT_LOGIN}:security_approver:{TENANT}"}
            ).bootstrap_assignments,
        }
    )
    app = create_app(config, ids=RandomIdFactory(), environ=BOOTSTRAP_ENV)
    with TestClient(app, base_url="https://testserver") as client:
        signed = client.post(
            "/api/v1/auth/sign-in",
            json={"login": ROOT_LOGIN, "password": ROOT_PASSWORD, "delivery": "bearer"},
        ).json()
        me = client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {signed['token']}"}
        ).json()
        assert "security_approver" in me["roles_by_tenant"][TENANT]
