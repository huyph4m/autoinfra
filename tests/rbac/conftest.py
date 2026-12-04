"""Fixtures for the role service: one world, parametrised over in-memory and sqlite stores."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    PlatformRole,
    Principal,
    RecordingAuditSink,
    SequentialIdFactory,
)
from cyberrange.identity import (
    IdentityConfig,
    IdentityService,
    InMemorySessionStore,
    InMemoryUserStore,
    ScryptParams,
    User,
    UserStatus,
)
from cyberrange.policy import PolicyEngine
from cyberrange.rbac import (
    Assignment,
    AssignmentScope,
    InMemoryRbacStore,
    RbacRoleSource,
    RbacService,
    RbacStore,
    SqliteRbacStore,
    role_content_hash,
)

TENANT = "acme"
OTHER = "globex"


@dataclass
class World:
    store: RbacStore
    source: RbacRoleSource
    service: RbacService
    identity: IdentityService
    users: InMemoryUserStore
    audit: RecordingAuditSink
    clock: FixedClock
    engine: PolicyEngine
    seeded: int = 0
    people: dict[str, User] = field(default_factory=dict)

    def user(
        self, name: str, *tenants: str, platform_admin: bool = False, active: bool = True
    ) -> User:
        user = User(
            id=f"usr_{name}",
            login=name,
            display_name=name.title(),
            tenants=tuple(tenants or (TENANT,)),
            status=UserStatus.ACTIVE if active else UserStatus.DISABLED,
            platform_admin=platform_admin,
            created_at=DEFAULT_EPOCH,
        )
        self.users.add_user(user)
        self.people[name] = user
        return user

    def seed(
        self,
        user: User,
        role: str,
        scope: AssignmentScope = AssignmentScope.TENANT,
        tenant: str | None = TENANT,
        project: str | None = None,
    ) -> Assignment:
        """Assign without the guards (what a deployment's bootstrap would do)."""
        self.seeded += 1
        assignment = Assignment(
            id=f"rol_seed{self.seeded}",
            user_id=user.id,
            role=role,
            scope=scope,
            tenant=None if scope is AssignmentScope.PLATFORM else tenant,
            project=project,
            role_hash=role_content_hash(role, None, ()),
            created_by="seed",
            created_at=DEFAULT_EPOCH,
        )
        self.store.add_assignment(assignment)
        return assignment

    def principal(self, user: User, tenant: str = TENANT) -> Principal:
        """The principal the API would build for ``user`` (roles from the source)."""
        return Principal(
            id=user.id,
            tenant=tenant,
            roles=self.source.roles_for(user, tenant),
            projects=self.source.projects_for(user, tenant),
        )


@pytest.fixture(params=["memory", "sqlite"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[World]:
    store: RbacStore = (
        InMemoryRbacStore() if request.param == "memory" else SqliteRbacStore(tmp_path / "rbac.db")
    )
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    audit = RecordingAuditSink()
    users = InMemoryUserStore()
    identity = IdentityService(
        users=users,
        sessions=InMemorySessionStore(),
        clock=clock,
        ids=ids,
        audit=audit,
        config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1)),
    )
    source = RbacRoleSource(store)
    engine = PolicyEngine.default(roles=source)
    service = RbacService(
        source=source,
        identity=identity,
        bundle=engine.bundle,
        clock=clock,
        ids=ids,
        audit=audit,
    )
    yield World(store, source, service, identity, users, audit, clock, engine)
    store.close()


@pytest.fixture
def admin(world: World) -> Principal:
    """A platform administrator (by flag), as the API would see it in tenant ``acme``."""
    user = world.user("root", TENANT, OTHER, platform_admin=True)
    principal = world.principal(user)
    assert PlatformRole.PLATFORM_ADMIN.value in principal.roles
    return principal
