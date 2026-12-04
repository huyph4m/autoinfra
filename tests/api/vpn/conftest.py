"""Harness for the VPN session routes: two tenants, people with different rights, and live
grants whose peers are planted on the application's simulated gateway."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest

from cyberrange.access import AccessGrant
from cyberrange.access.testing import sample_scope
from cyberrange.access_gateway import PeerSpec, SimulatedGateway

from ..core.harness import (  # noqa: F401  (fixtures)
    OTHER_TENANT,
    TENANT,
    Person,
    SessionApp,
    make_session_app,
    root,
    sapp,
)


@dataclass
class Cast:
    app: SessionApp
    root: Person
    admin: Person
    trainer: Person
    viewer: Person
    admin_b: Person
    grants: dict[str, AccessGrant] = field(default_factory=dict)

    @property
    def gateway(self) -> SimulatedGateway:
        gateway = self.app.services.vpn_gateway
        assert isinstance(gateway, SimulatedGateway)
        return gateway

    def grant(self, identity: str, reservation: str = "res_000001") -> AccessGrant:
        scope = sample_scope(reservation, tenant=TENANT, identities=("alice", "bob", "carol"))
        pool = "10.250.0.0/28" if reservation == "res_000001" else "10.250.1.0/28"
        scope = scope.evolve(tenant_prefixes={TENANT: ("10.20.0.0/16",)}, client_pool=pool)
        spec = next(s for s in scope.requested_grants if s.principal == identity)
        grant = self.app.services.access.issue_grant(scope, spec, actor="issuer")
        self.gateway.add_peer(
            PeerSpec(
                public_key=grant.public_key,
                client_address=grant.client_address,
                routes=grant.route_prefixes,
                label=f"cyberrange:lab-1:{reservation}:{identity}",
            )
        )
        self.grants[identity] = grant
        return grant

    def revoke(self, who: Person, session_id: str, reason: str = "left the course") -> Any:
        return self.app.post(f"/vpn/sessions/{session_id}/revoke", who, {"reason": reason})


@pytest.fixture
def cast(sapp: SessionApp, root: Person) -> Cast:  # noqa: F811
    return Cast(
        app=sapp,
        root=root,
        admin=sapp.invite(root, "tadmin", "tenant_admin"),
        trainer=sapp.invite(root, "trainer", "trainer"),
        viewer=sapp.invite(root, "viewer", "viewer"),
        admin_b=sapp.invite(
            root, "badmin", "tenant_admin", tenants=[OTHER_TENANT], scope="platform"
        ),
    )
