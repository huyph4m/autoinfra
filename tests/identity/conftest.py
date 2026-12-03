"""Identity fixtures: one harness parametrised over in-memory and sqlite stores."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import pytest

from cyberrange.domain import FixedClock, RecordingAuditSink, SequentialIdFactory
from cyberrange.identity import (
    IdentityConfig,
    IdentityService,
    InMemorySessionStore,
    InMemoryUserStore,
    PasswordPolicy,
    ScryptParams,
    SessionStore,
    SqliteSessionStore,
    SqliteUserStore,
    UserStore,
)

GOOD_PW = "Correct-Horse-9-Battery"
OTHER_PW = "Another-Strong-Pass-7"


class FakeTokenSource:
    """Deterministic tokens and salts."""

    def __init__(self) -> None:
        self._n = 0

    def _next(self) -> bytes:
        self._n += 1
        return hashlib.sha256(f"fake-{self._n}".encode()).digest()

    def new_token(self) -> str:
        return "tok" + self._next().hex()[:40]

    def random_bytes(self, count: int) -> bytes:
        return (self._next() * 3)[:count]


FAST = IdentityConfig(
    scrypt=ScryptParams(n=16, r=1, p=1),
    password_policy=PasswordPolicy(),
    max_failed_attempts=3,
    lockout_seconds=600,
    session_idle_seconds=1800,
    session_absolute_seconds=7200,
    activity_interval_seconds=60,
    invitation_ttl_seconds=86400,
    reset_ttl_seconds=3600,
)


@dataclass
class Harness:
    kind: str
    clock: FixedClock
    ids: SequentialIdFactory
    audit: RecordingAuditSink
    tokens: FakeTokenSource
    users: UserStore
    sessions: SessionStore
    service: IdentityService
    path: Path | None
    config: IdentityConfig
    admin_id: str = ""

    def build(self) -> IdentityService:
        return IdentityService(
            users=self.users,
            sessions=self.sessions,
            clock=self.clock,
            ids=self.ids,
            audit=self.audit,
            config=self.config,
            tokens=self.tokens,
        )

    def reopen(self) -> None:
        assert self.path is not None
        self.users.close()
        self.sessions.close()
        self.users = SqliteUserStore(self.path / "users.db")
        self.sessions = SqliteSessionStore(self.path / "sessions.db")
        self.service = self.build()

    def invite_active(
        self, login: str, tenants: tuple[str, ...] = ("acme",), *, password: str = GOOD_PW
    ):
        user, issued = self.service.invite(
            actor=self.admin_id,
            scope=None,
            login=login,
            display_name=login.title(),
            email=f"{login}@example.org",
            tenants=tenants,
        )
        self.service.accept_invitation(issued.token, password)
        return self.users.get_user(user.id)


@pytest.fixture(params=["memory", "sqlite"])
def h(request: pytest.FixtureRequest, tmp_path: Path) -> Harness:
    if request.param == "memory":
        users: UserStore = InMemoryUserStore()
        sessions: SessionStore = InMemorySessionStore()
        path = None
    else:
        users = SqliteUserStore(tmp_path / "users.db")
        sessions = SqliteSessionStore(tmp_path / "sessions.db")
        path = tmp_path
    harness = Harness(
        kind=request.param,
        clock=FixedClock(),
        ids=SequentialIdFactory(),
        audit=RecordingAuditSink(),
        tokens=FakeTokenSource(),
        users=users,
        sessions=sessions,
        service=None,  # type: ignore[arg-type]
        path=path,
        config=FAST,
    )
    harness.service = harness.build()
    res = harness.service.bootstrap_platform_admin(
        login="root",
        display_name="Root",
        tenant="platform",
        password_ref="secret://bootstrap/admin",
        resolver=lambda ref: GOOD_PW,
    )
    assert res.user is not None
    harness.admin_id = res.user.id
    return harness
