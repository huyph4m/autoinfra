"""Persistence of access state behind one protocol: in-memory and sqlite implementations.

Grants, sessions, tunnels, teardown records and quarantine records are stored as their
frozen models' JSON. A live (active) grant is unique per ``(reservation, identity)`` and a
tunnel per ``(reservation, poc)``: the store enforces both, so concurrent issuance cannot
create a second grant for one identity (no shared accounts).
"""

from __future__ import annotations

import sqlite3
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Protocol, TypeVar

from cyberrange.access.models import AccessGrant, AccessSession, GrantStatus, QuarantineRecord
from cyberrange.access.tunnel_models import TeardownRecord, Tunnel
from cyberrange.domain import ConflictError, DomainModel, InvariantViolationError, NotFoundError

M = TypeVar("M", bound=DomainModel)

_GRANT, _SESSION, _TUNNEL, _TEARDOWN, _QUARANTINE = (
    "grant",
    "session",
    "tunnel",
    "teardown",
    "quarantine",
)


class AccessStore(Protocol):
    """What the access services persist."""

    def create_grant(self, grant: AccessGrant) -> None:
        """Add a new grant; ``ConflictError("grant_exists")`` if the identity already has a
        live grant in the reservation."""
        ...

    def update_grant(self, grant: AccessGrant) -> None: ...

    def get_grant(self, grant_id: str) -> AccessGrant: ...

    def grants_for(self, reservation_id: str) -> tuple[AccessGrant, ...]: ...

    def live_grant_for(self, reservation_id: str, identity: str) -> AccessGrant | None: ...

    def reservations_with_grants(self) -> tuple[str, ...]: ...

    def put_session(self, session: AccessSession) -> None: ...

    def get_session(self, session_id: str) -> AccessSession: ...

    def sessions_for(self, reservation_id: str) -> tuple[AccessSession, ...]: ...

    def create_tunnel(self, tunnel: Tunnel) -> None:
        """``ConflictError("tunnel_exists")`` if the POC already has a tunnel."""
        ...

    def update_tunnel(self, tunnel: Tunnel) -> None: ...

    def get_tunnel(self, tunnel_id: str) -> Tunnel: ...

    def tunnels_for(self, reservation_id: str) -> tuple[Tunnel, ...]: ...

    def find_tunnel(self, reservation_id: str, poc_id: str) -> Tunnel | None: ...

    def reservations_with_tunnels(self) -> tuple[str, ...]: ...

    def add_teardown_record(self, record: TeardownRecord) -> None: ...

    def teardown_records(self, tunnel_id: str) -> tuple[TeardownRecord, ...]: ...

    def set_quarantine(self, record: QuarantineRecord) -> None: ...

    def get_quarantine(self, reservation_id: str) -> QuarantineRecord | None: ...


class _DocStore(ABC):
    """Typed methods over four storage primitives; the two backends implement those."""

    @abstractmethod
    def _insert(
        self, kind: str, doc_id: str, reservation_id: str, ukey: str | None, body: str
    ) -> bool:
        """Insert; False if ``doc_id`` exists or the unique key is taken."""

    @abstractmethod
    def _replace(self, kind: str, doc_id: str, ukey: str | None, body: str) -> bool:
        """Replace an existing document; False if it does not exist."""

    @abstractmethod
    def _fetch(self, kind: str, doc_id: str) -> str | None: ...

    @abstractmethod
    def _list(self, kind: str, reservation_id: str | None) -> list[str]:
        """Bodies in insertion order."""

    @abstractmethod
    def _by_ukey(self, kind: str, reservation_id: str, ukey: str) -> str | None: ...

    # -- grants ---------------------------------------------------------------------

    @staticmethod
    def _grant_ukey(grant: AccessGrant) -> str | None:
        return grant.identity if grant.status is GrantStatus.ACTIVE else None

    def create_grant(self, grant: AccessGrant) -> None:
        if not self._insert(
            _GRANT, grant.id, grant.reservation_id, self._grant_ukey(grant), grant.to_json()
        ):
            raise ConflictError(
                "the identity already has a live grant in this reservation (no shared accounts)",
                code="grant_exists",
                details={"reservation_id": grant.reservation_id},
            )

    def update_grant(self, grant: AccessGrant) -> None:
        if not self._replace(_GRANT, grant.id, self._grant_ukey(grant), grant.to_json()):
            raise NotFoundError("no such access grant", code="grant_not_found")

    def get_grant(self, grant_id: str) -> AccessGrant:
        body = self._fetch(_GRANT, grant_id)
        if body is None:
            raise NotFoundError(
                "no such access grant", code="grant_not_found", details={"grant_id": grant_id}
            )
        return AccessGrant.from_json(body)

    def grants_for(self, reservation_id: str) -> tuple[AccessGrant, ...]:
        grants = (AccessGrant.from_json(b) for b in self._list(_GRANT, reservation_id))
        return tuple(sorted(grants, key=lambda g: g.id))

    def live_grant_for(self, reservation_id: str, identity: str) -> AccessGrant | None:
        body = self._by_ukey(_GRANT, reservation_id, identity)
        return None if body is None else AccessGrant.from_json(body)

    def reservations_with_grants(self) -> tuple[str, ...]:
        return tuple(
            sorted({AccessGrant.from_json(b).reservation_id for b in self._list(_GRANT, None)})
        )

    # -- sessions -------------------------------------------------------------------

    def put_session(self, session: AccessSession) -> None:
        if not self._replace(_SESSION, session.id, None, session.to_json()):
            self._insert(_SESSION, session.id, session.reservation_id, None, session.to_json())

    def get_session(self, session_id: str) -> AccessSession:
        body = self._fetch(_SESSION, session_id)
        if body is None:
            raise NotFoundError(
                "no such access session",
                code="session_not_found",
                details={"session_id": session_id},
            )
        return AccessSession.from_json(body)

    def sessions_for(self, reservation_id: str) -> tuple[AccessSession, ...]:
        sessions = (AccessSession.from_json(b) for b in self._list(_SESSION, reservation_id))
        return tuple(sorted(sessions, key=lambda s: s.id))

    # -- tunnels --------------------------------------------------------------------

    def create_tunnel(self, tunnel: Tunnel) -> None:
        if not self._insert(
            _TUNNEL, tunnel.id, tunnel.reservation_id, tunnel.poc_id, tunnel.to_json()
        ):
            raise ConflictError(
                "this POC already has a tunnel in the reservation",
                code="tunnel_exists",
                details={"reservation_id": tunnel.reservation_id, "poc_id": tunnel.poc_id},
            )

    def update_tunnel(self, tunnel: Tunnel) -> None:
        if not self._replace(_TUNNEL, tunnel.id, tunnel.poc_id, tunnel.to_json()):
            raise NotFoundError("no such tunnel", code="tunnel_not_found")

    def get_tunnel(self, tunnel_id: str) -> Tunnel:
        body = self._fetch(_TUNNEL, tunnel_id)
        if body is None:
            raise NotFoundError(
                "no such tunnel", code="tunnel_not_found", details={"tunnel_id": tunnel_id}
            )
        return Tunnel.from_json(body)

    def tunnels_for(self, reservation_id: str) -> tuple[Tunnel, ...]:
        tunnels = (Tunnel.from_json(b) for b in self._list(_TUNNEL, reservation_id))
        return tuple(sorted(tunnels, key=lambda t: t.id))

    def find_tunnel(self, reservation_id: str, poc_id: str) -> Tunnel | None:
        body = self._by_ukey(_TUNNEL, reservation_id, poc_id)
        return None if body is None else Tunnel.from_json(body)

    def reservations_with_tunnels(self) -> tuple[str, ...]:
        return tuple(
            sorted({Tunnel.from_json(b).reservation_id for b in self._list(_TUNNEL, None)})
        )

    # -- teardown records (append only) -----------------------------------------------

    def add_teardown_record(self, record: TeardownRecord) -> None:
        if not self._insert(_TEARDOWN, record.id, record.reservation_id, None, record.to_json()):
            raise InvariantViolationError(
                "teardown records are append-only", code="teardown_record_exists"
            )

    def teardown_records(self, tunnel_id: str) -> tuple[TeardownRecord, ...]:
        records = [TeardownRecord.from_json(b) for b in self._list(_TEARDOWN, None)]
        return tuple(r for r in records if r.tunnel_id == tunnel_id)

    # -- quarantine -----------------------------------------------------------------

    def set_quarantine(self, record: QuarantineRecord) -> None:
        if not self._replace(_QUARANTINE, record.reservation_id, None, record.to_json()):
            self._insert(
                _QUARANTINE, record.reservation_id, record.reservation_id, None, record.to_json()
            )

    def get_quarantine(self, reservation_id: str) -> QuarantineRecord | None:
        body = self._fetch(_QUARANTINE, reservation_id)
        return None if body is None else QuarantineRecord.from_json(body)


class InMemoryAccessStore(_DocStore):
    def __init__(self) -> None:
        self._docs: dict[tuple[str, str], tuple[str, str | None, str]] = {}
        self._lock = threading.RLock()

    def _insert(
        self, kind: str, doc_id: str, reservation_id: str, ukey: str | None, body: str
    ) -> bool:
        with self._lock:
            if (kind, doc_id) in self._docs:
                return False
            if ukey is not None and self._by_ukey(kind, reservation_id, ukey) is not None:
                return False
            self._docs[(kind, doc_id)] = (reservation_id, ukey, body)
            return True

    def _replace(self, kind: str, doc_id: str, ukey: str | None, body: str) -> bool:
        with self._lock:
            current = self._docs.get((kind, doc_id))
            if current is None:
                return False
            reservation_id = current[0]
            if ukey is not None:
                holder = self._by_ukey_id(kind, reservation_id, ukey)
                if holder is not None and holder != doc_id:
                    raise ConflictError("unique key already held", code="access_unique_conflict")
            self._docs[(kind, doc_id)] = (reservation_id, ukey, body)
            return True

    def _by_ukey_id(self, kind: str, reservation_id: str, ukey: str) -> str | None:
        for (k, doc_id), (res, uk, _) in self._docs.items():
            if k == kind and res == reservation_id and uk == ukey:
                return doc_id
        return None

    def _fetch(self, kind: str, doc_id: str) -> str | None:
        with self._lock:
            found = self._docs.get((kind, doc_id))
        return None if found is None else found[2]

    def _list(self, kind: str, reservation_id: str | None) -> list[str]:
        with self._lock:
            return [
                body
                for (k, _), (res, _, body) in self._docs.items()
                if k == kind and (reservation_id is None or res == reservation_id)
            ]

    def _by_ukey(self, kind: str, reservation_id: str, ukey: str) -> str | None:
        with self._lock:
            doc_id = self._by_ukey_id(kind, reservation_id, ukey)
            return None if doc_id is None else self._docs[(kind, doc_id)][2]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS access_docs (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    reservation_id TEXT NOT NULL,
    ukey TEXT,
    body TEXT NOT NULL,
    UNIQUE (kind, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS access_docs_ukey
    ON access_docs (kind, reservation_id, ukey) WHERE ukey IS NOT NULL;
CREATE INDEX IF NOT EXISTS access_docs_res ON access_docs (kind, reservation_id);
"""


class SqliteAccessStore(_DocStore):
    """Durable store (stdlib ``sqlite3``); uniqueness is enforced by the database."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.executescript(_SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _insert(
        self, kind: str, doc_id: str, reservation_id: str, ukey: str | None, body: str
    ) -> bool:
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO access_docs (kind, id, reservation_id, ukey, body) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (kind, doc_id, reservation_id, ukey, body),
                )
            except sqlite3.IntegrityError:
                return False
            return True

    def _replace(self, kind: str, doc_id: str, ukey: str | None, body: str) -> bool:
        with self._lock:
            try:
                cur = self._conn.execute(
                    "UPDATE access_docs SET ukey = ?, body = ? WHERE kind = ? AND id = ?",
                    (ukey, body, kind, doc_id),
                )
            except sqlite3.IntegrityError:
                raise ConflictError(
                    "unique key already held", code="access_unique_conflict"
                ) from None
            return cur.rowcount > 0

    def _fetch(self, kind: str, doc_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM access_docs WHERE kind = ? AND id = ?", (kind, doc_id)
            ).fetchone()
        return None if row is None else str(row[0])

    def _list(self, kind: str, reservation_id: str | None) -> list[str]:
        with self._lock:
            if reservation_id is None:
                rows = self._conn.execute(
                    "SELECT body FROM access_docs WHERE kind = ? ORDER BY seq", (kind,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT body FROM access_docs WHERE kind = ? AND reservation_id = ? "
                    "ORDER BY seq",
                    (kind, reservation_id),
                ).fetchall()
        return [str(r[0]) for r in rows]

    def _by_ukey(self, kind: str, reservation_id: str, ukey: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM access_docs WHERE kind = ? AND reservation_id = ? AND ukey = ?",
                (kind, reservation_id, ukey),
            ).fetchone()
        return None if row is None else str(row[0])
