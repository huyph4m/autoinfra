"""User and session stores: Protocols with in-memory and sqlite implementations.

Records are stored as JSON blobs next to the few columns that need uniqueness or lookup.
Nothing stored here contains a password or a bearer token, only their hashes.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.domain import ConflictError, NotFoundError, utc_iso
from cyberrange.identity.models import Credential, Session, TokenRecord, User


@runtime_checkable
class UserStore(Protocol):
    def add_user(self, user: User) -> None: ...
    def get_user(self, user_id: str) -> User: ...
    def find_by_login(self, login: str) -> User | None:
        """Query (not a failure signal): ``None`` means no such login."""
        ...

    def update_user(self, user: User) -> None: ...
    def list_users(self) -> tuple[User, ...]:
        """Every user, sorted by login. Tenant filtering is the service's job."""
        ...

    def get_credential(self, user_id: str) -> Credential | None: ...
    def set_credential(self, credential: Credential) -> None: ...
    def add_token(self, record: TokenRecord, superseded_at: datetime) -> None:
        """Store ``record`` and supersede every other outstanding token of that user."""
        ...

    def find_token(self, token_hash: str) -> TokenRecord | None: ...
    def consume_token(self, token_id: str, at: datetime) -> bool:
        """Atomically mark unused, unsuperseded token consumed; False if it was not."""
        ...

    def close(self) -> None: ...


@runtime_checkable
class SessionStore(Protocol):
    def add_session(self, session: Session) -> None: ...
    def find_by_hash(self, token_hash: str) -> Session | None: ...
    def get_session(self, session_id: str) -> Session: ...
    def update_session(self, session: Session) -> None: ...
    def touch(self, session_id: str, at: datetime) -> None:
        """Set only ``last_active_at``, and only if the session is not revoked."""
        ...

    def revoke(self, session_id: str, at: datetime) -> bool:
        """True if the session was live and is now revoked."""
        ...

    def revoke_user(self, user_id: str, at: datetime) -> int: ...
    def list_for_user(self, user_id: str) -> tuple[Session, ...]: ...
    def close(self) -> None: ...


def _dup_login() -> ConflictError:
    return ConflictError("login name is not available", code="login_unavailable")


class InMemoryUserStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, User] = {}
        self._creds: dict[str, Credential] = {}
        self._tokens: dict[str, TokenRecord] = {}

    def add_user(self, user: User) -> None:
        with self._lock:
            if user.id in self._users or any(u.login == user.login for u in self._users.values()):
                raise _dup_login()
            self._users[user.id] = user

    def get_user(self, user_id: str) -> User:
        with self._lock:
            if user_id not in self._users:
                raise NotFoundError("user not found")
            return self._users[user_id]

    def find_by_login(self, login: str) -> User | None:
        with self._lock:
            return next((u for u in self._users.values() if u.login == login), None)

    def update_user(self, user: User) -> None:
        with self._lock:
            if user.id not in self._users:
                raise NotFoundError("user not found")
            self._users[user.id] = user

    def list_users(self) -> tuple[User, ...]:
        with self._lock:
            return tuple(sorted(self._users.values(), key=lambda u: u.login))

    def get_credential(self, user_id: str) -> Credential | None:
        with self._lock:
            return self._creds.get(user_id)

    def set_credential(self, credential: Credential) -> None:
        with self._lock:
            self._creds[credential.user_id] = credential

    def add_token(self, record: TokenRecord, superseded_at: datetime) -> None:
        with self._lock:
            for tid, old in list(self._tokens.items()):
                if old.user_id == record.user_id and old.superseded_at is None:
                    self._tokens[tid] = old.evolve(superseded_at=superseded_at)
            self._tokens[record.id] = record

    def find_token(self, token_hash: str) -> TokenRecord | None:
        with self._lock:
            return next((t for t in self._tokens.values() if t.token_hash == token_hash), None)

    def consume_token(self, token_id: str, at: datetime) -> bool:
        with self._lock:
            rec = self._tokens.get(token_id)
            if rec is None or rec.consumed_at is not None or rec.superseded_at is not None:
                return False
            self._tokens[token_id] = rec.evolve(consumed_at=at)
            return True

    def close(self) -> None:
        return None


class InMemorySessionStore:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sessions: dict[str, Session] = {}

    def add_session(self, session: Session) -> None:
        with self._lock:
            if session.id in self._sessions:
                raise ConflictError("session exists", code="session_exists")
            self._sessions[session.id] = session

    def find_by_hash(self, token_hash: str) -> Session | None:
        with self._lock:
            return next((s for s in self._sessions.values() if s.token_hash == token_hash), None)

    def get_session(self, session_id: str) -> Session:
        with self._lock:
            if session_id not in self._sessions:
                raise NotFoundError("session not found")
            return self._sessions[session_id]

    def update_session(self, session: Session) -> None:
        with self._lock:
            if session.id not in self._sessions:
                raise NotFoundError("session not found")
            self._sessions[session.id] = session

    def touch(self, session_id: str, at: datetime) -> None:
        with self._lock:
            s = self._sessions.get(session_id)
            if s is not None and s.revoked_at is None:
                self._sessions[session_id] = s.evolve(last_active_at=at)

    def revoke(self, session_id: str, at: datetime) -> bool:
        with self._lock:
            s = self._sessions.get(session_id)
            if s is None or s.revoked_at is not None:
                return False
            self._sessions[session_id] = s.evolve(revoked_at=at)
            return True

    def revoke_user(self, user_id: str, at: datetime) -> int:
        with self._lock:
            count = 0
            for sid, s in list(self._sessions.items()):
                if s.user_id == user_id and s.revoked_at is None:
                    self._sessions[sid] = s.evolve(revoked_at=at)
                    count += 1
            return count

    def list_for_user(self, user_id: str) -> tuple[Session, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (s for s in self._sessions.values() if s.user_id == user_id), key=lambda s: s.id
                )
            )

    def close(self) -> None:
        return None


class _Sqlite:
    schema: str = ""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(self.schema)

    def close(self) -> None:
        with self._lock:
            self._db.close()


class SqliteUserStore(_Sqlite):
    schema = """
    CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, login TEXT NOT NULL UNIQUE,
        data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS credentials (user_id TEXT PRIMARY KEY, data TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS tokens (id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
        user_id TEXT NOT NULL, data TEXT NOT NULL);
    """

    def add_user(self, user: User) -> None:
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO users (id, login, data) VALUES (?, ?, ?)",
                    (user.id, user.login, user.to_json()),
                )
            except sqlite3.IntegrityError:
                raise _dup_login() from None

    def get_user(self, user_id: str) -> User:
        with self._lock:
            row = self._db.execute("SELECT data FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise NotFoundError("user not found")
        return User.from_json(row[0])

    def find_by_login(self, login: str) -> User | None:
        with self._lock:
            row = self._db.execute("SELECT data FROM users WHERE login = ?", (login,)).fetchone()
        return None if row is None else User.from_json(row[0])

    def update_user(self, user: User) -> None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE users SET data = ? WHERE id = ?", (user.to_json(), user.id)
            )
            if cur.rowcount == 0:
                raise NotFoundError("user not found")

    def list_users(self) -> tuple[User, ...]:
        with self._lock:
            rows = self._db.execute("SELECT data FROM users ORDER BY login").fetchall()
        return tuple(User.from_json(r[0]) for r in rows)

    def get_credential(self, user_id: str) -> Credential | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM credentials WHERE user_id = ?", (user_id,)
            ).fetchone()
        return None if row is None else Credential.from_json(row[0])

    def set_credential(self, credential: Credential) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO credentials (user_id, data) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET data = excluded.data",
                (credential.user_id, credential.to_json()),
            )

    def add_token(self, record: TokenRecord, superseded_at: datetime) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                rows = self._db.execute(
                    "SELECT id, data FROM tokens WHERE user_id = ?", (record.user_id,)
                ).fetchall()
                for tid, data in rows:
                    old = TokenRecord.from_json(data)
                    if old.superseded_at is None:
                        self._db.execute(
                            "UPDATE tokens SET data = ? WHERE id = ?",
                            (old.evolve(superseded_at=superseded_at).to_json(), tid),
                        )
                self._db.execute(
                    "INSERT INTO tokens (id, token_hash, user_id, data) VALUES (?, ?, ?, ?)",
                    (record.id, record.token_hash, record.user_id, record.to_json()),
                )
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def find_token(self, token_hash: str) -> TokenRecord | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM tokens WHERE token_hash = ?", (token_hash,)
            ).fetchone()
        return None if row is None else TokenRecord.from_json(row[0])

    def consume_token(self, token_id: str, at: datetime) -> bool:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                row = self._db.execute(
                    "SELECT data FROM tokens WHERE id = ?", (token_id,)
                ).fetchone()
                ok = False
                if row is not None:
                    rec = TokenRecord.from_json(row[0])
                    if rec.consumed_at is None and rec.superseded_at is None:
                        self._db.execute(
                            "UPDATE tokens SET data = ? WHERE id = ?",
                            (rec.evolve(consumed_at=at).to_json(), token_id),
                        )
                        ok = True
                self._db.execute("COMMIT")
                return ok
            except BaseException:
                self._db.execute("ROLLBACK")
                raise


class SqliteSessionStore(_Sqlite):
    schema = """
    CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
        user_id TEXT NOT NULL, data TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS sessions_user ON sessions (user_id);
    """

    def add_session(self, session: Session) -> None:
        with self._lock:
            try:
                self._db.execute(
                    "INSERT INTO sessions (id, token_hash, user_id, data) VALUES (?, ?, ?, ?)",
                    (session.id, session.token_hash, session.user_id, session.to_json()),
                )
            except sqlite3.IntegrityError:
                raise ConflictError("session exists", code="session_exists") from None

    def find_by_hash(self, token_hash: str) -> Session | None:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM sessions WHERE token_hash = ?", (token_hash,)
            ).fetchone()
        return None if row is None else Session.from_json(row[0])

    def get_session(self, session_id: str) -> Session:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError("session not found")
        return Session.from_json(row[0])

    def update_session(self, session: Session) -> None:
        with self._lock:
            cur = self._db.execute(
                "UPDATE sessions SET data = ? WHERE id = ?", (session.to_json(), session.id)
            )
            if cur.rowcount == 0:
                raise NotFoundError("session not found")

    def touch(self, session_id: str, at: datetime) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE sessions SET data = json_set(data, '$.last_active_at', ?) "
                "WHERE id = ? AND json_extract(data, '$.revoked_at') IS NULL",
                (utc_iso(at), session_id),
            )

    def revoke(self, session_id: str, at: datetime) -> bool:
        with self._lock:
            row = self._db.execute(
                "SELECT data FROM sessions WHERE id = ?", (session_id,)
            ).fetchone()
            if row is None:
                return False
            s = Session.from_json(row[0])
            if s.revoked_at is not None:
                return False
            self._db.execute(
                "UPDATE sessions SET data = ? WHERE id = ?",
                (s.evolve(revoked_at=at).to_json(), session_id),
            )
            return True

    def revoke_user(self, user_id: str, at: datetime) -> int:
        count = 0
        with self._lock:
            for s in self.list_for_user(user_id):
                if s.revoked_at is None:
                    self.revoke(s.id, at)
                    count += 1
        return count

    def list_for_user(self, user_id: str) -> tuple[Session, ...]:
        with self._lock:
            rows = self._db.execute(
                "SELECT data FROM sessions WHERE user_id = ? ORDER BY id", (user_id,)
            ).fetchall()
        return tuple(Session.from_json(r[0]) for r in rows)


__all__ = [
    "InMemorySessionStore",
    "InMemoryUserStore",
    "SessionStore",
    "SqliteSessionStore",
    "SqliteUserStore",
    "UserStore",
]
