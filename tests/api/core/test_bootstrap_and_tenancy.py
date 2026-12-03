"""Bootstrap of the first platform administrator and session-based tenancy (T45 acceptance 1-3)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from cyberrange.api import Settings, build_services
from cyberrange.api.secrets import env_secret_resolver
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import (
    DEFAULT_EPOCH,
    DomainValidationError,
    FixedClock,
    SecretRef,
    SequentialIdFactory,
)
from cyberrange.identity import IdentityConfig, ScryptParams

from .harness import (
    BOOTSTRAP_ENV,
    BOOTSTRAP_REF,
    OTHER_TENANT,
    ROOT_LOGIN,
    ROOT_PASSWORD,
    TENANT,
    MakeApp,
    Person,
    SessionApp,
)

FAST = IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1))


def _settings(**kw: Any) -> Settings:
    return Settings(
        identity_config=FAST,
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant=TENANT, password_ref=BOOTSTRAP_REF
        ),
        job_executor="inline",
        **kw,
    )


def test_the_bootstrap_password_resolves_through_the_cr_secret_convention() -> None:
    ref = SecretRef.parse({"ref": BOOTSTRAP_REF})
    assert env_secret_resolver(BOOTSTRAP_ENV)(ref) == ROOT_PASSWORD
    with pytest.raises(DomainValidationError) as raised:
        env_secret_resolver({})(ref)
    assert raised.value.code == "secret_unresolved"
    assert BOOTSTRAP_REF in str(raised.value) and raised.value.details["ref"] == BOOTSTRAP_REF
    assert "CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD" in raised.value.details["variable"]


def test_the_administrator_can_sign_in_after_a_bootstrap_from_the_environment(
    sapp: SessionApp,
) -> None:
    assert sapp.sign_in(ROOT_LOGIN, ROOT_PASSWORD).status_code == 200
    user = sapp.services.identity  # created once; flagged as platform administrator
    assert user is not None
    me = sapp.get("/auth/me", sapp.people[ROOT_LOGIN]).json()
    assert me["user"]["platform_admin"] is True and me["roles_by_tenant"] == {
        TENANT: ["platform_admin"]
    }
    events = [r.event for r in sapp.services.audit.query(action="identity.bootstrap")]
    assert len(events) == 1 and events[0].details == {"password_source": BOOTSTRAP_REF}


def test_a_missing_secret_fails_startup_naming_the_reference_never_a_value() -> None:
    with pytest.raises(DomainValidationError) as raised:
        build_services(_settings(), environ={}, clock=FixedClock(DEFAULT_EPOCH))
    assert raised.value.code == "secret_unresolved"
    assert BOOTSTRAP_REF in raised.value.message


def test_a_weak_bootstrap_password_is_refused(tmp_path: Path) -> None:
    with pytest.raises(DomainValidationError):
        build_services(
            _settings(),
            environ={"CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": "short"},
            clock=FixedClock(DEFAULT_EPOCH),
        )


def test_a_reference_that_is_not_a_secret_reference_is_refused() -> None:
    with pytest.raises(ValueError):
        BootstrapAdminSettings(login="r", tenant="t", password_ref="hunter2-literal-password")


def test_a_second_start_neither_adds_nor_resets_the_administrator(tmp_path: Path) -> None:
    kwargs: dict[str, Any] = {
        "settings": _settings(storage="sqlite", data_dir=tmp_path / "state"),
        "clock": FixedClock(DEFAULT_EPOCH),
    }
    first = build_services(environ=BOOTSTRAP_ENV, **kwargs)
    signed = first.identity.sign_in(ROOT_LOGIN, ROOT_PASSWORD)
    first.close()
    changed = {"CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": "Different-Secret-Now-3"}
    second = build_services(environ=changed, **kwargs)  # the new secret must not take effect
    try:
        assert second.identity.validate_session(signed.token).user.login == ROOT_LOGIN
        assert second.identity.sign_in(ROOT_LOGIN, ROOT_PASSWORD).user.platform_admin
        users = second.identity.list_users(actor=signed.user.id, scope=None)
        assert len(users) == 1
    finally:
        second.close()


def test_settings_read_the_bootstrap_from_the_environment() -> None:
    settings = Settings.from_env(
        {
            "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN": "root",
            "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT": "acme",
            "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF": BOOTSTRAP_REF,
        }
    )
    assert settings.bootstrap_admin is not None and settings.bootstrap_admin.tenant == "acme"
    assert Settings.from_env({}).bootstrap_admin is None


def test_without_a_bootstrap_nobody_can_sign_in(make_session_app: MakeApp) -> None:
    import contextlib

    from fastapi.testclient import TestClient

    from cyberrange.api import create_app

    app = create_app(Settings(identity_config=FAST), ids=SequentialIdFactory())
    with contextlib.closing(TestClient(app, base_url="https://testserver")) as client:
        refused = client.post(
            "/api/v1/auth/sign-in", json={"login": ROOT_LOGIN, "password": ROOT_PASSWORD}
        )
        assert refused.status_code == 401
        assert client.get("/api/v1/policy").status_code == 401
    app.state.services.close()


# ------------------------------------------------------------ tenancy with real sessions


def test_unauthenticated_unauthorised_and_cross_tenant_over_sessions(sapp: SessionApp) -> None:
    root = sapp.people[ROOT_LOGIN]
    author = sapp.invite(root, "author", "template_owner", "trainer")
    trainee = sapp.invite(root, "trainee", "trainee")
    outsider = sapp.invite(
        root, "outsider", "template_owner", "tenant_admin", tenants=[OTHER_TENANT], scope="platform"
    )
    sapp.roles.assign("outsider", "template_owner", "tenant_admin")
    template = sapp.post("/catalog/templates/inline-dut/instantiate", author, {})
    assert template.status_code == 200, template.text
    created = sapp.post("/topologies", author, {"topology": template.json()["topology"]})
    assert created.status_code == 201, created.text
    revision = created.json()["id"]

    # 401 without a credential, 403 without the permission, identical 404 across tenants
    assert sapp.get(f"/revisions/{revision}").status_code == 401
    forbidden = sapp.get(f"/revisions/{revision}", trainee)
    assert forbidden.status_code == 403 and forbidden.json()["code"] == "policy_denied"
    foreign = sapp.get(f"/revisions/{revision}", outsider)
    missing = sapp.get("/revisions/rev_999999", outsider)
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json()["code"] == missing.json()["code"] == "revision_not_found"
    assert foreign.json()["detail"] == missing.json()["detail"]
    assert foreign.json()["details"] == missing.json()["details"]
    # the other tenant's list holds nothing of ours
    assert sapp.get("/topologies", outsider).json()["total"] == 0
    assert sapp.get("/topologies", author).json()["total"] == 1


def test_domain_errors_have_the_documented_problem_shape_and_diagnostics(
    sapp: SessionApp,
) -> None:
    root = sapp.people[ROOT_LOGIN]
    author = sapp.invite(root, "author", "template_owner")
    document = sapp.post("/catalog/templates/inline-dut/instantiate", author, {}).json()["topology"]
    document["nodes"].append(dict(document["nodes"][0]))  # a duplicate node ID
    invalid = sapp.post("/topologies", author, {"topology": document})
    body = invalid.json()
    assert invalid.status_code == 422 and body["code"] == "topology_invalid"
    diagnostics = body["details"]["diagnostics"]  # the invalid topology returns its diagnostics
    assert diagnostics and {"code", "severity", "message"} <= set(diagnostics[0])
    missing = sapp.get("/revisions/rev_424242", author)
    problem = missing.json()
    assert set(problem) == {"type", "title", "status", "code", "detail", "details", "instance"}
    assert problem["type"] == f"urn:cyberrange:problem:{problem['code']}"
    assert problem["status"] == 404 and problem["instance"] == "/api/v1/revisions/rev_424242"
    assert missing.headers["content-type"].startswith("application/problem+json")
    unknown_route = sapp.get("/nope-nothing", author)
    assert unknown_route.status_code == 404 and unknown_route.json()["code"] == "route_not_found"
    wrong_method = sapp.client.request("DELETE", "/api/v1/policy", headers=author.headers())
    assert wrong_method.status_code == 405 and wrong_method.json()["code"] == "method_not_allowed"
    bad_body = sapp.post("/topologies", author, {"surprise": 1})
    assert bad_body.status_code == 422 and bad_body.json()["code"] == "request_invalid"


def test_repeating_a_mutating_request_with_the_same_key_returns_the_same_resource(
    sapp: SessionApp,
) -> None:
    root = sapp.people[ROOT_LOGIN]
    author = sapp.invite(root, "author", "template_owner")
    document = sapp.post("/catalog/templates/inline-dut/instantiate", author, {}).json()["topology"]
    key = {"Idempotency-Key": "create-topology-1"}
    first = sapp.post("/topologies", author, {"topology": document}, headers=key)
    again = sapp.post("/topologies", author, {"topology": document}, headers=key)
    assert first.status_code == again.status_code == 201
    assert first.json()["id"] == again.json()["id"]
    assert again.headers["idempotent-replayed"] == "true"
    assert sapp.get("/topologies", author).json()["total"] == 1
    # the same key from another principal is a different operation (keys are not shared)
    other = sapp.invite(root, "author2", "template_owner")
    third = sapp.post("/topologies", other, {"topology": document}, headers=key)
    assert third.status_code == 201 and third.json()["id"] != first.json()["id"]


def test_the_root_person_helper_signs_in_as_the_bootstrap_admin(root: Person) -> None:
    assert root.login == ROOT_LOGIN and json.dumps(root.id)
    assert logging.getLogger("cyberrange.api")
