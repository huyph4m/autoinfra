"""Playwright E2E server for the unified web shell and designer (tasks T17, T49).

Supports two explicit modes:
- ``--mode session`` (default for ``e2e/shell/`` and Wave 3 feature suites): real production
  ``SessionIdentityProvider`` (HttpOnly/Secure/SameSite=Strict cookies + ``X-CSRF-Token``),
  seeded via the domain identity and RBAC services with:
    * ``admin`` / ``Correct-Horse-9-Battery`` (platform administrator in ``acme``)
    * ``author`` / ``Another-Strong-Pass-7`` (``scenario_author`` in ``acme``,
      ``viewer`` in ``globex``)
    * ``restricted`` / ``Another-Strong-Pass-7`` (custom role ``audit_only``
      holding only ``audit.view``)
    * ``operator`` / ``Another-Strong-Pass-7`` (``range_operator`` + ``trainer`` in ``acme``,
      ``viewer`` in ``globex`` — approves scenarios, launches & operates instances, VPN grants)
    * ``curator`` / ``Another-Strong-Pass-7`` (``knowledge_curator`` + ``viewer`` in ``acme``)
    * ``outsider`` / ``Another-Strong-Pass-7`` (``scenario_author`` + ``knowledge_curator`` in
      ``globex`` only — cross-tenant isolation tests)
    * ``evaluator`` / ``Another-Strong-Pass-7`` (``evaluator`` + ``security_approver`` in
      ``acme`` — two-person definition approvals, evaluation runs, and POC charters)
- ``--mode test-headers``: ``TestHeaderIdentityProvider`` on ``127.0.0.1:8765`` so the existing T17
  ``e2e/designer.spec.ts`` suite continues passing unchanged until T54 migrates it.

In-memory stores and simulated providers only; nothing here talks to real infrastructure.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import uvicorn
from fastapi import FastAPI

from cyberrange.api import create_app
from cyberrange.api.settings import BootstrapAdminSettings, Settings
from cyberrange.api.testing import TestHeaderIdentityProvider
from cyberrange.domain import PlatformRole, Principal, PrincipalKind
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.rbac import AssignmentScope, RbacRoleSource, RbacService

ADMIN_LOGIN = "admin"
ADMIN_PASS = "Correct-Horse-9-Battery"
USER_PASS = "Another-Strong-Pass-7"
BOOTSTRAP_REF = "secret://bootstrap/e2e-platform-admin"

QUOTA = {
    "vcpu": 500,
    "memory_mb": 1_000_000,
    "storage_gb": 100_000,
    "physical_duts": 10,
    "generator_ports": 10,
    "licenses": 10,
    "access_grants": 10,
}


def build_session_e2e_app() -> FastAPI:
    settings = Settings(
        identity_config=IdentityConfig(
            scrypt=ScryptParams(n=16, r=1, p=1),
            max_failed_attempts=8,
        ),
        bootstrap_admin=BootstrapAdminSettings(
            login=ADMIN_LOGIN,
            display_name="Platform Admin",
            tenant="acme",
            password_ref=BOOTSTRAP_REF,
        ),
        tenant_quotas={"acme": QUOTA, "globex": QUOTA},
        job_executor="inline",
    )
    app = create_app(
        settings,
        environ={
            "CR_SECRET_BOOTSTRAP_E2E_PLATFORM_ADMIN_PASSWORD": ADMIN_PASS,
            "CR_SECRET_TENANTS_ACME_VCENTER_PASSWORD": "e2e-fake-vcenter-v1-marker",
            "CR_SECRET_TENANTS_ACME_VCENTER_V2_PASSWORD": "e2e-fake-vcenter-v2-marker",
        },
    )
    services = app.state.services
    assert isinstance(services.role_source, RbacRoleSource)

    rbac = RbacService(
        source=services.role_source,
        identity=services.identity,
        bundle=services.policy.bundle,
        clock=services.clock,
        ids=services.ids,
        audit=services.audit,
    )

    boot_session = services.identity.sign_in(ADMIN_LOGIN, ADMIN_PASS)
    admin_user = boot_session.user
    services.identity.sign_out(boot_session.token)
    admin_principal = Principal(
        id=admin_user.id,
        tenant="acme",
        kind=PrincipalKind.USER,
        roles=(PlatformRole.PLATFORM_ADMIN.value,),
        display_name=admin_user.display_name,
    )

    # 1. Seed `author` belonging to both `acme` and `globex`
    author_user, author_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="author",
        display_name="Alice Author",
        email="author@acme.invalid",
        tenants=("acme", "globex"),
        platform_admin=False,
    )
    assert author_tok.token is not None
    services.identity.accept_invitation(author_tok.token, USER_PASS)
    rbac.assign(
        admin_principal,
        user_id=author_user.id,
        role=PlatformRole.SCENARIO_AUTHOR.value,
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )
    rbac.assign(
        admin_principal,
        user_id=author_user.id,
        role=PlatformRole.VIEWER.value,
        scope=AssignmentScope.TENANT,
        tenant="globex",
    )

    # 2. Seed `restricted` holding only `audit.view` (lacks `topology.view` for `/designer`)
    restricted_user, restricted_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="restricted",
        display_name="Bob Restricted",
        email="restricted@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert restricted_tok.token is not None
    services.identity.accept_invitation(restricted_tok.token, USER_PASS)
    rbac.create_role(
        admin_principal,
        role="audit_only",
        description="May read audit logs only",
        permissions=["audit.view"],
        platform=False,
    )
    rbac.assign(
        admin_principal,
        user_id=restricted_user.id,
        role="audit_only",
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )

    # 3. Seed `operator` (range_operator + trainer in `acme`, viewer in `globex`) via D17 bootstrap
    operator_user, operator_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="operator",
        display_name="Owen Operator",
        email="operator@acme.invalid",
        tenants=("acme", "globex"),
        platform_admin=False,
    )
    assert operator_tok.token is not None
    services.identity.accept_invitation(operator_tok.token, USER_PASS)
    rbac.bootstrap_assign(user=operator_user, role="range_operator", tenant="acme")
    rbac.bootstrap_assign(user=operator_user, role="trainer", tenant="acme")
    rbac.bootstrap_assign(user=operator_user, role=PlatformRole.VIEWER.value, tenant="globex")

    # 4. Seed `curator` (knowledge_curator + viewer in `acme`)
    curator_user, curator_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="curator",
        display_name="Clara Curator",
        email="curator@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert curator_tok.token is not None
    services.identity.accept_invitation(curator_tok.token, USER_PASS)
    rbac.assign(
        admin_principal,
        user_id=curator_user.id,
        role=PlatformRole.KNOWLEDGE_CURATOR.value,
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )
    rbac.assign(
        admin_principal,
        user_id=curator_user.id,
        role=PlatformRole.VIEWER.value,
        scope=AssignmentScope.TENANT,
        tenant="acme",
    )

    # 5. Seed `outsider` (scenario_author + knowledge_curator in `globex` only)
    outsider_user, outsider_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="outsider",
        display_name="Olivia Outsider",
        email="outsider@globex.invalid",
        tenants=("globex",),
        platform_admin=False,
    )
    assert outsider_tok.token is not None
    services.identity.accept_invitation(outsider_tok.token, USER_PASS)
    rbac.assign(
        admin_principal,
        user_id=outsider_user.id,
        role=PlatformRole.SCENARIO_AUTHOR.value,
        scope=AssignmentScope.TENANT,
        tenant="globex",
    )
    rbac.assign(
        admin_principal,
        user_id=outsider_user.id,
        role=PlatformRole.KNOWLEDGE_CURATOR.value,
        scope=AssignmentScope.TENANT,
        tenant="globex",
    )

    # 6. Seed `evaluator` (evaluator + security_approver in `acme`) via D17 bootstrap
    evaluator_user, evaluator_tok = services.identity.invite(
        actor=admin_user.id,
        scope=None,
        login="evaluator",
        display_name="Evan Evaluator",
        email="evaluator@acme.invalid",
        tenants=("acme",),
        platform_admin=False,
    )
    assert evaluator_tok.token is not None
    services.identity.accept_invitation(evaluator_tok.token, USER_PASS)
    rbac.bootstrap_assign(user=evaluator_user, role="evaluator", tenant="acme")
    rbac.bootstrap_assign(user=evaluator_user, role="security_approver", tenant="acme")
    return app


def build_header_e2e_app() -> FastAPI:
    return create_app(
        Settings(job_executor="inline", tenant_quotas={"acme": QUOTA}),
        identity_provider=TestHeaderIdentityProvider(),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("session", "test-headers"), default="session")
    parser.add_argument("--port", type=int, default=8766)
    args = parser.parse_args()

    target_app = build_session_e2e_app() if args.mode == "session" else build_header_e2e_app()
    uvicorn.run(target_app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
