"""Persistence protocol and in-memory / sqlite stores for Virtualization IPAM."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Protocol, runtime_checkable

from cyberrange.domain import ConflictError, NotFoundError, load_json
from cyberrange.ipam.models import IpamAddress, IpamConflict, IpamScanRun, IpamSubnet


def _subnet_sort_key(sub: IpamSubnet) -> tuple[str, str, str]:
    return (sub.tenant or "", sub.cidr, sub.id)


def _address_sort_key(addr: IpamAddress) -> tuple[str, str]:
    return (addr.ip, addr.id)


def _conflict_sort_key(c: IpamConflict) -> tuple[float, str]:
    return (-c.detected_at.timestamp(), c.id)


def _scan_sort_key(scan: IpamScanRun) -> tuple[float, str]:
    return (-scan.completed_at.timestamp(), scan.id)


@runtime_checkable
class IpamStore(Protocol):
    """Durable store for IPAM subnets, tracked addresses, conflicts, and scans."""

    def get_subnet(self, subnet_id: str) -> IpamSubnet: ...
    def find_subnet(self, subnet_id: str) -> IpamSubnet | None: ...
    def list_subnets(self) -> tuple[IpamSubnet, ...]: ...
    def put_subnet(self, subnet: IpamSubnet) -> IpamSubnet: ...
    def delete_subnet(self, subnet_id: str) -> None: ...

    def get_address(self, address_id: str) -> IpamAddress: ...
    def find_address_by_ip(
        self, ip: str, *, platform_id: str | None = None
    ) -> IpamAddress | None: ...
    def list_addresses(self) -> tuple[IpamAddress, ...]: ...
    def put_address(self, address: IpamAddress) -> IpamAddress: ...
    def delete_address(self, address_id: str) -> None: ...

    def get_conflict(self, conflict_id: str) -> IpamConflict: ...
    def list_conflicts(self) -> tuple[IpamConflict, ...]: ...
    def put_conflict(self, conflict: IpamConflict) -> IpamConflict: ...

    def put_scan(self, scan: IpamScanRun) -> IpamScanRun: ...
    def list_scans(self, *, limit: int = 20) -> tuple[IpamScanRun, ...]: ...

    def close(self) -> None: ...


class InMemoryIpamStore:
    """Thread-safe in-memory :class:`IpamStore`."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._subnets: dict[str, IpamSubnet] = {}
        self._addresses: dict[str, IpamAddress] = {}
        self._conflicts: dict[str, IpamConflict] = {}
        self._scans: dict[str, IpamScanRun] = {}

    def get_subnet(self, subnet_id: str) -> IpamSubnet:
        with self._lock:
            found = self._subnets.get(subnet_id)
        if found is None:
            raise NotFoundError(f"IPAM subnet {subnet_id!r} not found", code="subnet_not_found")
        return found

    def find_subnet(self, subnet_id: str) -> IpamSubnet | None:
        with self._lock:
            return self._subnets.get(subnet_id)

    def list_subnets(self) -> tuple[IpamSubnet, ...]:
        with self._lock:
            return tuple(sorted(self._subnets.values(), key=_subnet_sort_key))

    def put_subnet(self, subnet: IpamSubnet) -> IpamSubnet:
        with self._lock:
            self._subnets[subnet.id] = subnet
            return subnet

    def delete_subnet(self, subnet_id: str) -> None:
        with self._lock:
            if subnet_id not in self._subnets:
                raise NotFoundError(f"IPAM subnet {subnet_id!r} not found", code="subnet_not_found")
            if any(s.parent_id == subnet_id for s in self._subnets.values()):
                raise ConflictError(
                    "cannot delete supernet while child subnets reference it",
                    code="subnet_has_children",
                )
            del self._subnets[subnet_id]

    def get_address(self, address_id: str) -> IpamAddress:
        with self._lock:
            found = self._addresses.get(address_id)
        if found is None:
            raise NotFoundError(f"IPAM address {address_id!r} not found", code="address_not_found")
        return found

    def find_address_by_ip(self, ip: str, *, platform_id: str | None = None) -> IpamAddress | None:
        with self._lock:
            for rec in self._addresses.values():
                if rec.ip == ip and (platform_id is None or rec.platform_id == platform_id):
                    return rec
            return None

    def list_addresses(self) -> tuple[IpamAddress, ...]:
        with self._lock:
            return tuple(sorted(self._addresses.values(), key=_address_sort_key))

    def put_address(self, address: IpamAddress) -> IpamAddress:
        with self._lock:
            self._addresses[address.id] = address
            return address

    def delete_address(self, address_id: str) -> None:
        with self._lock:
            if address_id not in self._addresses:
                raise NotFoundError(
                    f"IPAM address {address_id!r} not found", code="address_not_found"
                )
            del self._addresses[address_id]

    def get_conflict(self, conflict_id: str) -> IpamConflict:
        with self._lock:
            found = self._conflicts.get(conflict_id)
        if found is None:
            raise NotFoundError(
                f"IPAM conflict {conflict_id!r} not found", code="conflict_not_found"
            )
        return found

    def list_conflicts(self) -> tuple[IpamConflict, ...]:
        with self._lock:
            return tuple(sorted(self._conflicts.values(), key=_conflict_sort_key))

    def put_conflict(self, conflict: IpamConflict) -> IpamConflict:
        with self._lock:
            self._conflicts[conflict.id] = conflict
            return conflict

    def put_scan(self, scan: IpamScanRun) -> IpamScanRun:
        with self._lock:
            self._scans[scan.id] = scan
            return scan

    def list_scans(self, *, limit: int = 20) -> tuple[IpamScanRun, ...]:
        with self._lock:
            ordered = sorted(self._scans.values(), key=_scan_sort_key)
            return tuple(ordered[: max(1, limit)])

    def close(self) -> None:
        return None


class SqliteIpamStore:
    """Durable sqlite3 :class:`IpamStore`."""

    def __init__(self, path: str | Path) -> None:
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ipam_subnets (
                    id TEXT PRIMARY KEY,
                    cidr TEXT NOT NULL,
                    tenant TEXT,
                    assigned_user TEXT,
                    parent_id TEXT,
                    doc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ipam_subnets_user ON ipam_subnets(assigned_user);
                CREATE INDEX IF NOT EXISTS idx_ipam_subnets_tenant ON ipam_subnets(tenant);

                CREATE TABLE IF NOT EXISTS ipam_addresses (
                    id TEXT PRIMARY KEY,
                    ip TEXT NOT NULL,
                    platform_id TEXT,
                    reservation_id TEXT,
                    doc TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ipam_addr_ip ON ipam_addresses(ip);
                CREATE INDEX IF NOT EXISTS idx_ipam_addr_res ON ipam_addresses(reservation_id);

                CREATE TABLE IF NOT EXISTS ipam_conflicts (
                    id TEXT PRIMARY KEY,
                    ip TEXT NOT NULL,
                    status TEXT NOT NULL,
                    doc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ipam_scans (
                    id TEXT PRIMARY KEY,
                    completed_at TEXT NOT NULL,
                    doc TEXT NOT NULL
                );
                """
            )

    def get_subnet(self, subnet_id: str) -> IpamSubnet:
        found = self.find_subnet(subnet_id)
        if found is None:
            raise NotFoundError(f"IPAM subnet {subnet_id!r} not found", code="subnet_not_found")
        return found

    def find_subnet(self, subnet_id: str) -> IpamSubnet | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT doc FROM ipam_subnets WHERE id = ?", (subnet_id,)
            ).fetchone()
        return IpamSubnet.parse(load_json(row[0])) if row else None

    def list_subnets(self) -> tuple[IpamSubnet, ...]:
        with self._lock:
            rows = self._conn.execute("SELECT doc FROM ipam_subnets").fetchall()
        items = [IpamSubnet.parse(load_json(r[0])) for r in rows]
        return tuple(sorted(items, key=_subnet_sort_key))

    def put_subnet(self, subnet: IpamSubnet) -> IpamSubnet:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO ipam_subnets
                    (id, cidr, tenant, assigned_user, parent_id, doc)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    subnet.id,
                    subnet.cidr,
                    subnet.tenant,
                    subnet.assigned_user,
                    subnet.parent_id,
                    subnet.to_canonical_json(),
                ),
            )
        return subnet

    def delete_subnet(self, subnet_id: str) -> None:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT 1 FROM ipam_subnets WHERE id = ?", (subnet_id,)
            ).fetchone()
            if row is None:
                raise NotFoundError(f"IPAM subnet {subnet_id!r} not found", code="subnet_not_found")
            child = self._conn.execute(
                "SELECT 1 FROM ipam_subnets WHERE parent_id = ? LIMIT 1", (subnet_id,)
            ).fetchone()
            if child is not None:
                raise ConflictError(
                    "cannot delete supernet while child subnets reference it",
                    code="subnet_has_children",
                )
            self._conn.execute("DELETE FROM ipam_subnets WHERE id = ?", (subnet_id,))

    def get_address(self, address_id: str) -> IpamAddress:
        with self._lock:
            row = self._conn.execute(
                "SELECT doc FROM ipam_addresses WHERE id = ?", (address_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"IPAM address {address_id!r} not found", code="address_not_found")
        return IpamAddress.parse(load_json(row[0]))

    def find_address_by_ip(self, ip: str, *, platform_id: str | None = None) -> IpamAddress | None:
        with self._lock:
            if platform_id is None:
                row = self._conn.execute(
                    "SELECT doc FROM ipam_addresses WHERE ip = ? LIMIT 1", (ip,)
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT doc FROM ipam_addresses WHERE ip = ? AND platform_id = ? LIMIT 1",
                    (ip, platform_id),
                ).fetchone()
        return IpamAddress.parse(load_json(row[0])) if row else None

    def list_addresses(self) -> tuple[IpamAddress, ...]:
        with self._lock:
            rows = self._conn.execute("SELECT doc FROM ipam_addresses").fetchall()
        items = [IpamAddress.parse(load_json(r[0])) for r in rows]
        return tuple(sorted(items, key=_address_sort_key))

    def put_address(self, address: IpamAddress) -> IpamAddress:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO ipam_addresses (id, ip, platform_id, reservation_id, doc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    address.id,
                    address.ip,
                    address.platform_id,
                    address.reservation_id,
                    address.to_canonical_json(),
                ),
            )
        return address

    def delete_address(self, address_id: str) -> None:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM ipam_addresses WHERE id = ?", (address_id,))
            if cur.rowcount == 0:
                raise NotFoundError(
                    f"IPAM address {address_id!r} not found", code="address_not_found"
                )

    def get_conflict(self, conflict_id: str) -> IpamConflict:
        with self._lock:
            row = self._conn.execute(
                "SELECT doc FROM ipam_conflicts WHERE id = ?", (conflict_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(
                f"IPAM conflict {conflict_id!r} not found", code="conflict_not_found"
            )
        return IpamConflict.parse(load_json(row[0]))

    def list_conflicts(self) -> tuple[IpamConflict, ...]:
        with self._lock:
            rows = self._conn.execute("SELECT doc FROM ipam_conflicts").fetchall()
        items = [IpamConflict.parse(load_json(r[0])) for r in rows]
        return tuple(sorted(items, key=_conflict_sort_key))

    def put_conflict(self, conflict: IpamConflict) -> IpamConflict:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO ipam_conflicts (id, ip, status, doc)
                VALUES (?, ?, ?, ?)
                """,
                (
                    conflict.id,
                    conflict.ip,
                    conflict.status.value,
                    conflict.to_canonical_json(),
                ),
            )
        return conflict

    def put_scan(self, scan: IpamScanRun) -> IpamScanRun:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO ipam_scans (id, completed_at, doc) VALUES (?, ?, ?)",
                (scan.id, scan.completed_at.isoformat(), scan.to_canonical_json()),
            )
        return scan

    def list_scans(self, *, limit: int = 20) -> tuple[IpamScanRun, ...]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT doc FROM ipam_scans ORDER BY completed_at DESC LIMIT ?",
                (max(1, limit),),
            ).fetchall()
        items = [IpamScanRun.parse(load_json(r[0])) for r in rows]
        return tuple(sorted(items, key=_scan_sort_key))

    def close(self) -> None:
        with self._lock:
            self._conn.close()
