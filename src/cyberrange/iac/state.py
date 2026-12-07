"""Engine state and operation records, per tenant, instance and node (invariant 12).

Engine state is **secret material**: it can hold addresses, generated passwords and provider
tokens. A :class:`StateStore` therefore

* addresses every record by a full :class:`~cyberrange.iac.model.StateKey` (tenant, instance,
  node) - there is no call that reads or lists across tenants;
* never exposes state through a listing (``keys`` returns identifiers only) and has no
  method the API layer could call to return it: the runner is its only reader;
* keeps the non-secret receipts of operations beside the state, which is what makes an
  apply with a repeated idempotency key return the existing operation (invariant 4).

:class:`InMemoryStateStore` is for tests and the simulated engine. :class:`FilesystemStateStore`
keeps one directory per tenant and one file per node, with names derived from a hash of the key
(never from the key text, so no key can address a path), mode 0700/0600, written atomically.
At-rest encryption is the volume's job (see ``docs/runbooks/iac.md``).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import DomainValidationError, load_json
from cyberrange.iac.errors import StateIntegrityError
from cyberrange.iac.model import IacReceipt, StateKey

MAX_STATE_BYTES = 8 * 1024 * 1024


def _loads(text: str | bytes) -> Any:
    return load_json(text, max_bytes=MAX_STATE_BYTES)


@runtime_checkable
class StateStore(Protocol):
    def get(self, key: StateKey) -> bytes | None:
        """The recorded state of the node, or ``None`` when none is recorded."""
        ...

    def put(self, key: StateKey, data: bytes) -> None: ...

    def delete(self, key: StateKey) -> None:
        """Remove the node's state (idempotent). Receipts stay."""
        ...

    def keys(self, tenant: str) -> tuple[StateKey, ...]:
        """The keys with recorded state for ``tenant`` (identifiers only), sorted."""
        ...

    def get_receipt(self, key: StateKey, idempotency_key: str) -> IacReceipt | None: ...

    def put_receipt(self, receipt: IacReceipt) -> None: ...

    def receipts(self, key: StateKey) -> tuple[IacReceipt, ...]:
        """Every recorded receipt of the node, oldest first."""
        ...


def _check_size(data: bytes) -> None:
    if len(data) > MAX_STATE_BYTES:
        raise StateIntegrityError("engine state exceeds the size limit", code="state_too_large")


def _receipt_key(receipt: IacReceipt) -> StateKey:
    return StateKey(receipt.tenant, receipt.instance, receipt.node)


class InMemoryStateStore:
    def __init__(self) -> None:
        self._state: dict[StateKey, bytes] = {}
        self._receipts: dict[StateKey, dict[str, IacReceipt]] = {}
        self._lock = threading.RLock()

    def get(self, key: StateKey) -> bytes | None:
        with self._lock:
            return self._state.get(key)

    def put(self, key: StateKey, data: bytes) -> None:
        _check_size(data)
        with self._lock:
            self._state[key] = bytes(data)

    def delete(self, key: StateKey) -> None:
        with self._lock:
            self._state.pop(key, None)

    def keys(self, tenant: str) -> tuple[StateKey, ...]:
        with self._lock:
            return tuple(sorted(k for k in self._state if k.tenant == tenant))

    def get_receipt(self, key: StateKey, idempotency_key: str) -> IacReceipt | None:
        with self._lock:
            return self._receipts.get(key, {}).get(idempotency_key)

    def put_receipt(self, receipt: IacReceipt) -> None:
        with self._lock:
            self._receipts.setdefault(_receipt_key(receipt), {})[receipt.idempotency_key] = receipt

    def receipts(self, key: StateKey) -> tuple[IacReceipt, ...]:
        with self._lock:
            return tuple(
                sorted(
                    self._receipts.get(key, {}).values(),
                    key=lambda r: (r.finished_at, r.id),
                )
            )


def _fsync_directory(directory: Path) -> None:
    """Make a rename durable: fsync the directory that holds the renamed entry."""
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode("utf-8")).hexdigest()


class FilesystemStateStore:
    """State on disk under ``root``: ``<tenant digest>/<node digest>.state`` (0600),
    ``<node digest>.key`` (the key parts, not secret), ``<node digest>.receipts/<key digest>``."""

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self._root, 0o700)
        self._lock = threading.RLock()

    # -- paths ---------------------------------------------------------------------

    def _tenant_dir(self, tenant: str) -> Path:
        return self._root / _digest("tenant", tenant)[:32]

    def _base(self, key: StateKey) -> Path:
        return self._tenant_dir(key.tenant) / _digest("node", key.instance, key.node)[:48]

    def _write(self, path: Path, data: bytes) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            _fsync_directory(path.parent)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # -- state ---------------------------------------------------------------------

    def get(self, key: StateKey) -> bytes | None:
        path = self._base(key).with_suffix(".state")
        with self._lock:
            try:
                if path.stat().st_size > MAX_STATE_BYTES:
                    raise StateIntegrityError(
                        "engine state exceeds the size limit", code="state_too_large"
                    )
                return path.read_bytes()
            except FileNotFoundError:
                return None

    def put(self, key: StateKey, data: bytes) -> None:
        _check_size(data)
        base = self._base(key)
        meta = json.dumps(
            {"tenant": key.tenant, "instance": key.instance, "node": key.node}, sort_keys=True
        )
        with self._lock:
            self._write(base.with_suffix(".key"), meta.encode("utf-8"))
            self._write(base.with_suffix(".state"), data)

    def delete(self, key: StateKey) -> None:
        base = self._base(key)
        with self._lock:
            base.with_suffix(".state").unlink(missing_ok=True)
            base.with_suffix(".key").unlink(missing_ok=True)

    def keys(self, tenant: str) -> tuple[StateKey, ...]:
        directory = self._tenant_dir(tenant)
        found: list[StateKey] = []
        with self._lock:
            if not directory.is_dir():
                return ()
            for meta in sorted(directory.glob("*.key")):
                try:
                    data = _loads(meta.read_text("utf-8"))
                    key = StateKey(data["tenant"], data["instance"], data["node"])
                except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
                    raise StateIntegrityError(
                        "a state index record is unreadable", code="state_index_corrupt"
                    ) from exc
                if key.tenant == tenant and meta.with_suffix(".state").exists():
                    found.append(key)
        return tuple(sorted(found))

    # -- receipts ------------------------------------------------------------------

    def _receipt_path(self, key: StateKey, idempotency_key: str) -> Path:
        directory = self._base(key).with_suffix(".receipts")
        return directory / (_digest("receipt", idempotency_key)[:48] + ".json")

    def get_receipt(self, key: StateKey, idempotency_key: str) -> IacReceipt | None:
        path = self._receipt_path(key, idempotency_key)
        with self._lock:
            try:
                data = path.read_text("utf-8")
            except FileNotFoundError:
                return None
        return IacReceipt.from_json(data)

    def put_receipt(self, receipt: IacReceipt) -> None:
        key = _receipt_key(receipt)
        with self._lock:
            self._write(
                self._receipt_path(key, receipt.idempotency_key),
                receipt.to_json().encode("utf-8"),
            )

    def receipts(self, key: StateKey) -> tuple[IacReceipt, ...]:
        directory = self._base(key).with_suffix(".receipts")
        with self._lock:
            if not directory.is_dir():
                return ()
            items = [
                IacReceipt.from_json(p.read_text("utf-8")) for p in sorted(directory.glob("*.json"))
            ]
        return tuple(sorted(items, key=lambda r: (r.finished_at, r.id)))
