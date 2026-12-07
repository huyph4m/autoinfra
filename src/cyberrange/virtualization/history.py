"""Utilization history stores, retention rollups, and top-5 chart queries (task T76; A4.4).

Records read-only utilization samples on every completed poll for each virtualization platform,
cluster, ESXi host (CPU %, memory %), and datastore (used %):

* **Raw samples** are retained for 24 hours (``RAW_RETENTION_HOURS = 24``) and power the ``1h``
  and ``24h`` chart ranges.
* **Hourly averages** are maintained incrementally per UTC hour bucket and retained for
  ``virtualization_history_days`` (live from Settings, 1..365 days, default 30), powering the
  ``7d`` and ``30d`` chart ranges.
* Pruning is driven strictly by the injected :class:`~cyberrange.domain.Clock` (no wall-clock
  calls) and enforces both time-window retention and hard per-platform row caps so storage is
  provably bounded. Deleting a platform purges both raw and hourly rows for that platform.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pydantic import Field, NonNegativeInt, PositiveInt, field_validator, model_validator
from pydantic_core import PydanticCustomError

from cyberrange.domain import (
    DomainModel,
    DomainValidationError,
    InvariantViolationError,
    UtcDatetime,
    VirtualizationPlatformId,
)
from cyberrange.providers.esxi import (
    MonitorCluster,
    MonitorDatastore,
    MonitorHost,
    compute_percent,
)
from cyberrange.virtualization.models import (
    PollCompletedEvent,
    VirtualizationPlatform,
    _check_safe_string,
)

RAW_RETENTION_HOURS = 24
DEFAULT_HISTORY_DAYS = 30
MIN_HISTORY_DAYS = 1
MAX_HISTORY_DAYS = 365
TOP_BUSIEST_SERIES_LIMIT = 5
DEFAULT_MAX_RAW_ROWS_PER_PLATFORM = 50_000
DEFAULT_MAX_HOURLY_ROWS_PER_PLATFORM = 100_000


def _to_ms(dt: datetime) -> int:
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return round(utc_dt.timestamp() * 1000)


def _hour_floor(dt: datetime) -> datetime:
    utc_dt = dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    return utc_dt.replace(minute=0, second=0, microsecond=0)


def _clamp_percent(value: float | None, field_name: str) -> float | None:
    if value is None:
        return None
    val = float(value)
    if val < 0.0 or val > 100.0:
        raise PydanticCustomError(
            "percent_out_of_range",
            "{field} must be between 0 and 100",
            {"field": field_name},
        )
    return round(val, 2)


def _clamp_history_days(days: int) -> int:
    return min(MAX_HISTORY_DAYS, max(MIN_HISTORY_DAYS, int(days)))


class UtilizationRange(StrEnum):
    """Supported utilization chart time windows (amendment A4.4)."""

    ONE_HOUR = "1h"
    TWENTY_FOUR_HOURS = "24h"
    SEVEN_DAYS = "7d"
    THIRTY_DAYS = "30d"

    @property
    def duration(self) -> timedelta:
        if self is UtilizationRange.ONE_HOUR:
            return timedelta(hours=1)
        if self is UtilizationRange.TWENTY_FOUR_HOURS:
            return timedelta(hours=24)
        if self is UtilizationRange.SEVEN_DAYS:
            return timedelta(days=7)
        return timedelta(days=30)

    @property
    def granularity(self) -> UtilizationGranularity:
        if self in (UtilizationRange.ONE_HOUR, UtilizationRange.TWENTY_FOUR_HOURS):
            return UtilizationGranularity.RAW
        return UtilizationGranularity.HOURLY


class UtilizationGranularity(StrEnum):
    """Sample resolution backing a utilization chart query."""

    RAW = "raw"
    HOURLY = "hourly"


class UtilizationSubjectKind(StrEnum):
    """Monitored entity kind of a utilization time series (amendment A4.4)."""

    PLATFORM = "platform"
    CLUSTER = "cluster"
    HOST = "host"
    DATASTORE = "datastore"


class UtilizationLevel(StrEnum):
    """Requested aggregation level for CPU / memory utilization series."""

    AUTO = "auto"
    CLUSTER = "cluster"
    HOST = "host"
    PLATFORM = "platform"


class UtilizationSample(DomainModel):
    """One raw utilization measurement recorded at poll completion."""

    platform_id: VirtualizationPlatformId
    subject_kind: UtilizationSubjectKind
    subject_key: str = Field(min_length=1, max_length=600)
    subject_name: str = Field(min_length=1, max_length=256)
    datacenter: str = Field(default="", max_length=256)
    cluster: str = Field(default="", max_length=256)
    clusters: tuple[str, ...] = ()
    sampled_at: UtcDatetime
    cpu_percent: float | None = None
    memory_percent: float | None = None
    used_percent: float | None = None

    @field_validator("subject_key")
    @classmethod
    def _safe_key(cls, value: str) -> str:
        return _check_safe_string(value, field_name="subject_key", max_length=600)

    @field_validator("subject_name", "datacenter", "cluster")
    @classmethod
    def _safe_names(cls, value: str) -> str:
        if not value:
            return value
        return _check_safe_string(value, field_name="subject_name", max_length=256)

    @field_validator("clusters")
    @classmethod
    def _safe_clusters(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            _check_safe_string(name, field_name="cluster", max_length=256)
        return tuple(sorted(set(value)))

    @field_validator("cpu_percent", "memory_percent", "used_percent")
    @classmethod
    def _valid_pct(cls, value: float | None) -> float | None:
        return _clamp_percent(value, "utilization_percent")

    @model_validator(mode="after")
    def _metrics_present(self) -> UtilizationSample:
        if self.subject_kind is UtilizationSubjectKind.DATASTORE:
            if self.used_percent is None:
                raise PydanticCustomError(
                    "missing_datastore_percent",
                    "datastore utilization sample requires used_percent",
                )
        elif self.cpu_percent is None or self.memory_percent is None:
            raise PydanticCustomError(
                "missing_compute_percent",
                "compute utilization sample requires cpu_percent and memory_percent",
            )
        return self


class HourlyUtilizationBucket(DomainModel):
    """One UTC-hour rollup bucket of utilization samples for a single subject."""

    platform_id: VirtualizationPlatformId
    subject_kind: UtilizationSubjectKind
    subject_key: str = Field(min_length=1, max_length=600)
    subject_name: str = Field(min_length=1, max_length=256)
    datacenter: str = Field(default="", max_length=256)
    cluster: str = Field(default="", max_length=256)
    clusters: tuple[str, ...] = ()
    bucket_start: UtcDatetime
    last_sampled_at: UtcDatetime
    sample_count: PositiveInt
    cpu_sum: float = Field(default=0.0, ge=0.0)
    memory_sum: float = Field(default=0.0, ge=0.0)
    used_sum: float = Field(default=0.0, ge=0.0)
    cpu_percent: float | None = None
    memory_percent: float | None = None
    used_percent: float | None = None

    @field_validator("subject_key")
    @classmethod
    def _safe_key(cls, value: str) -> str:
        return _check_safe_string(value, field_name="subject_key", max_length=600)

    @field_validator("subject_name", "datacenter", "cluster")
    @classmethod
    def _safe_names(cls, value: str) -> str:
        if not value:
            return value
        return _check_safe_string(value, field_name="subject_name", max_length=256)

    @field_validator("clusters")
    @classmethod
    def _safe_clusters(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for name in value:
            _check_safe_string(name, field_name="cluster", max_length=256)
        return tuple(sorted(set(value)))

    @field_validator("cpu_percent", "memory_percent", "used_percent")
    @classmethod
    def _valid_pct(cls, value: float | None) -> float | None:
        return _clamp_percent(value, "utilization_percent")


class UtilizationRowCounts(DomainModel):
    """Stored row count diagnostic for proving bounded history retention (T76 c2)."""

    raw_rows: NonNegativeInt
    hourly_rows: NonNegativeInt
    total_rows: NonNegativeInt


class UtilizationPoint(DomainModel):
    """One ``(at, value)`` data point on a utilization chart line."""

    at: UtcDatetime
    value: float

    @field_validator("value")
    @classmethod
    def _valid_val(cls, value: float) -> float:
        res = _clamp_percent(value, "value")
        assert res is not None
        return res


class UtilizationSeries(DomainModel):
    """One top-busiest utilization time series with legend summary stats."""

    id: str = Field(min_length=1, max_length=700)
    label: str = Field(min_length=1, max_length=380)
    platform_id: VirtualizationPlatformId
    platform_name: str = Field(min_length=1, max_length=100)
    simulated: bool
    subject_kind: UtilizationSubjectKind
    subject_name: str = Field(min_length=1, max_length=256)
    datacenter: str | None = None
    cluster: str | None = None
    unit: str = "%"
    latest_value: float | None = None
    average_value: float | None = None
    peak_value: float | None = None
    points: tuple[UtilizationPoint, ...] = ()


class UtilizationQueryResult(DomainModel):
    """Top-5 busiest CPU %, memory %, and datastore used % series for a selected scope."""

    range: UtilizationRange
    granularity: UtilizationGranularity
    history_days: int = Field(ge=MIN_HISTORY_DAYS, le=MAX_HISTORY_DAYS)
    window_start: UtcDatetime
    window_end: UtcDatetime
    subject_kind: UtilizationSubjectKind
    cpu_series: tuple[UtilizationSeries, ...] = ()
    memory_series: tuple[UtilizationSeries, ...] = ()
    datastore_series: tuple[UtilizationSeries, ...] = ()


# -- Store protocol & implementations -------------------------------------------------


@runtime_checkable
class UtilizationHistoryStore(Protocol):
    """Persistence contract for raw 24h utilization samples and hourly rollups."""

    def record_samples(
        self,
        samples: Sequence[UtilizationSample],
        *,
        now: datetime,
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> None:
        """Upsert raw samples and update hourly averages, then prune expired/excess rows."""
        ...

    def prune(
        self,
        *,
        now: datetime,
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> None:
        """Remove raw samples older than 24h and hourly rollups older than ``history_days``."""
        ...

    def list_raw(
        self,
        *,
        since: datetime,
        until: datetime,
        platform_ids: Iterable[str] | None = None,
        subject_kind: UtilizationSubjectKind | None = None,
    ) -> tuple[UtilizationSample, ...]:
        """Return raw samples in ``[since, until]`` sorted chronologically."""
        ...

    def list_hourly(
        self,
        *,
        since: datetime,
        until: datetime,
        platform_ids: Iterable[str] | None = None,
        subject_kind: UtilizationSubjectKind | None = None,
    ) -> tuple[HourlyUtilizationBucket, ...]:
        """Return hourly rollup buckets overlapping ``[since, until]`` sorted chronologically."""
        ...

    def delete_platform(self, platform_id: str) -> None:
        """Purge all raw and hourly utilization rows for ``platform_id`` (idempotent)."""
        ...

    def row_counts(self, *, platform_id: str | None = None) -> UtilizationRowCounts:
        """Count stored raw and hourly rows (for bounded-retention assertions)."""
        ...

    def close(self) -> None: ...


def _merge_bucket(
    existing: HourlyUtilizationBucket | None,
    sample: UtilizationSample,
    *,
    replaced_raw: UtilizationSample | None,
) -> HourlyUtilizationBucket:
    bucket_dt = _hour_floor(sample.sampled_at)
    has_compute = sample.cpu_percent is not None and sample.memory_percent is not None
    has_used = sample.used_percent is not None

    if existing is None:
        cpu_sum = float(sample.cpu_percent or 0.0)
        mem_sum = float(sample.memory_percent or 0.0)
        used_sum = float(sample.used_percent or 0.0)
        count = 1
        last_at = sample.sampled_at
    else:
        count = existing.sample_count
        cpu_sum = existing.cpu_sum
        mem_sum = existing.memory_sum
        used_sum = existing.used_sum
        if replaced_raw is not None and existing.sample_count >= 1:
            cpu_sum = max(0.0, cpu_sum - float(replaced_raw.cpu_percent or 0.0))
            mem_sum = max(0.0, mem_sum - float(replaced_raw.memory_percent or 0.0))
            used_sum = max(0.0, used_sum - float(replaced_raw.used_percent or 0.0))
        else:
            count += 1
        cpu_sum += float(sample.cpu_percent or 0.0)
        mem_sum += float(sample.memory_percent or 0.0)
        used_sum += float(sample.used_percent or 0.0)
        last_at = (
            sample.sampled_at
            if _to_ms(sample.sampled_at) >= _to_ms(existing.last_sampled_at)
            else existing.last_sampled_at
        )

    return HourlyUtilizationBucket(
        platform_id=sample.platform_id,
        subject_kind=sample.subject_kind,
        subject_key=sample.subject_key,
        subject_name=sample.subject_name,
        datacenter=sample.datacenter,
        cluster=sample.cluster,
        clusters=sample.clusters,
        bucket_start=bucket_dt,
        last_sampled_at=last_at,
        sample_count=count,
        cpu_sum=round(cpu_sum, 4),
        memory_sum=round(mem_sum, 4),
        used_sum=round(used_sum, 4),
        cpu_percent=round(min(100.0, max(0.0, cpu_sum / count)), 2) if has_compute else None,
        memory_percent=round(min(100.0, max(0.0, mem_sum / count)), 2) if has_compute else None,
        used_percent=round(min(100.0, max(0.0, used_sum / count)), 2) if has_used else None,
    )


class InMemoryUtilizationHistoryStore:
    """Thread-safe bounded in-memory :class:`UtilizationHistoryStore`."""

    def __init__(
        self,
        *,
        max_raw_rows_per_platform: int = DEFAULT_MAX_RAW_ROWS_PER_PLATFORM,
        max_hourly_rows_per_platform: int = DEFAULT_MAX_HOURLY_ROWS_PER_PLATFORM,
    ) -> None:
        if max_raw_rows_per_platform < 1 or max_hourly_rows_per_platform < 1:
            raise DomainValidationError(
                "history row limits must be positive",
                code="invalid_history_row_limit",
            )
        self._max_raw = int(max_raw_rows_per_platform)
        self._max_hourly = int(max_hourly_rows_per_platform)
        self._lock = threading.RLock()
        self._raw: dict[tuple[str, str, str, int], UtilizationSample] = {}
        self._hourly: dict[tuple[str, str, str, int], HourlyUtilizationBucket] = {}

    def record_samples(
        self,
        samples: Sequence[UtilizationSample],
        *,
        now: datetime,
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> None:
        with self._lock:
            for sample in samples:
                raw_key = (
                    sample.platform_id,
                    sample.subject_kind.value,
                    sample.subject_key,
                    _to_ms(sample.sampled_at),
                )
                replaced = self._raw.get(raw_key)
                self._raw[raw_key] = sample

                bucket_ms = _to_ms(_hour_floor(sample.sampled_at))
                hourly_key = (
                    sample.platform_id,
                    sample.subject_kind.value,
                    sample.subject_key,
                    bucket_ms,
                )
                existing_bucket = self._hourly.get(hourly_key)
                self._hourly[hourly_key] = _merge_bucket(
                    existing_bucket,
                    sample,
                    replaced_raw=replaced,
                )
            self._prune_locked(now=now, history_days=history_days)

    def prune(
        self,
        *,
        now: datetime,
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> None:
        with self._lock:
            self._prune_locked(now=now, history_days=history_days)

    def _prune_locked(self, *, now: datetime, history_days: int) -> None:
        days = _clamp_history_days(history_days)
        raw_cutoff_ms = _to_ms(now - timedelta(hours=RAW_RETENTION_HOURS))
        hourly_cutoff_ms = _to_ms(now - timedelta(days=days))

        for rk in [k for k in self._raw if k[3] < raw_cutoff_ms]:
            del self._raw[rk]
        for hk, bucket in list(self._hourly.items()):
            if _to_ms(bucket.last_sampled_at) < hourly_cutoff_ms:
                del self._hourly[hk]

        # Enforce hard per-platform row caps (oldest evicted first).
        raw_by_platform: dict[str, list[tuple[str, str, str, int]]] = {}
        for rk in self._raw:
            raw_by_platform.setdefault(rk[0], []).append(rk)
        for keys in raw_by_platform.values():
            if len(keys) > self._max_raw:
                keys.sort(key=lambda k: (k[3], k[1], k[2]))
                for victim in keys[: len(keys) - self._max_raw]:
                    del self._raw[victim]

        hourly_by_platform: dict[str, list[tuple[str, str, str, int]]] = {}
        for hk in self._hourly:
            hourly_by_platform.setdefault(hk[0], []).append(hk)
        for keys in hourly_by_platform.values():
            if len(keys) > self._max_hourly:
                keys.sort(key=lambda k: (k[3], k[1], k[2]))
                for victim in keys[: len(keys) - self._max_hourly]:
                    del self._hourly[victim]

    def list_raw(
        self,
        *,
        since: datetime,
        until: datetime,
        platform_ids: Iterable[str] | None = None,
        subject_kind: UtilizationSubjectKind | None = None,
    ) -> tuple[UtilizationSample, ...]:
        since_ms = _to_ms(since)
        until_ms = _to_ms(until)
        allowed = set(platform_ids) if platform_ids is not None else None
        kind_val = subject_kind.value if subject_kind is not None else None
        with self._lock:
            matched = [
                sample
                for (pid, skind, _skey, ts_ms), sample in self._raw.items()
                if since_ms <= ts_ms <= until_ms
                and (allowed is None or pid in allowed)
                and (kind_val is None or skind == kind_val)
            ]
        return tuple(
            sorted(
                matched,
                key=lambda s: (
                    _to_ms(s.sampled_at),
                    s.platform_id,
                    s.subject_kind.value,
                    s.subject_key,
                ),
            )
        )

    def list_hourly(
        self,
        *,
        since: datetime,
        until: datetime,
        platform_ids: Iterable[str] | None = None,
        subject_kind: UtilizationSubjectKind | None = None,
    ) -> tuple[HourlyUtilizationBucket, ...]:
        since_ms = _to_ms(since)
        until_ms = _to_ms(until)
        allowed = set(platform_ids) if platform_ids is not None else None
        kind_val = subject_kind.value if subject_kind is not None else None
        with self._lock:
            matched = [
                bucket
                for (pid, skind, _skey, bucket_ms), bucket in self._hourly.items()
                if _to_ms(bucket.last_sampled_at) >= since_ms
                and bucket_ms <= until_ms
                and (allowed is None or pid in allowed)
                and (kind_val is None or skind == kind_val)
            ]
        return tuple(
            sorted(
                matched,
                key=lambda b: (
                    _to_ms(b.bucket_start),
                    b.platform_id,
                    b.subject_kind.value,
                    b.subject_key,
                ),
            )
        )

    def delete_platform(self, platform_id: str) -> None:
        with self._lock:
            for rk in [k for k in self._raw if k[0] == platform_id]:
                del self._raw[rk]
            for hk in [k for k in self._hourly if k[0] == platform_id]:
                del self._hourly[hk]

    def row_counts(self, *, platform_id: str | None = None) -> UtilizationRowCounts:
        with self._lock:
            if platform_id is None:
                raw_count = len(self._raw)
                hourly_count = len(self._hourly)
            else:
                raw_count = sum(1 for k in self._raw if k[0] == platform_id)
                hourly_count = sum(1 for k in self._hourly if k[0] == platform_id)
        return UtilizationRowCounts(
            raw_rows=raw_count,
            hourly_rows=hourly_count,
            total_rows=raw_count + hourly_count,
        )

    def close(self) -> None:
        return None


_HISTORY_SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS virtualization_utilization_raw (
    platform_id TEXT NOT NULL,
    subject_kind TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    sampled_at_ms INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (platform_id, subject_kind, subject_key, sampled_at_ms)
);
CREATE INDEX IF NOT EXISTS virt_util_raw_time
    ON virtualization_utilization_raw (sampled_at_ms);
CREATE INDEX IF NOT EXISTS virt_util_raw_platform_time
    ON virtualization_utilization_raw (platform_id, sampled_at_ms);

CREATE TABLE IF NOT EXISTS virtualization_utilization_hourly (
    platform_id TEXT NOT NULL,
    subject_kind TEXT NOT NULL,
    subject_key TEXT NOT NULL,
    bucket_start_ms INTEGER NOT NULL,
    last_sampled_at_ms INTEGER NOT NULL,
    document TEXT NOT NULL,
    PRIMARY KEY (platform_id, subject_kind, subject_key, bucket_start_ms)
);
CREATE INDEX IF NOT EXISTS virt_util_hourly_time
    ON virtualization_utilization_hourly (last_sampled_at_ms, bucket_start_ms);
CREATE INDEX IF NOT EXISTS virt_util_hourly_platform_time
    ON virtualization_utilization_hourly (platform_id, bucket_start_ms);
"""


class SqliteUtilizationHistoryStore:
    """Durable :class:`UtilizationHistoryStore` backed by stdlib ``sqlite3``."""

    def __init__(
        self,
        path: str | Path,
        *,
        max_raw_rows_per_platform: int = DEFAULT_MAX_RAW_ROWS_PER_PLATFORM,
        max_hourly_rows_per_platform: int = DEFAULT_MAX_HOURLY_ROWS_PER_PLATFORM,
    ) -> None:
        if max_raw_rows_per_platform < 1 or max_hourly_rows_per_platform < 1:
            raise DomainValidationError(
                "history row limits must be positive",
                code="invalid_history_row_limit",
            )
        self._path = Path(path)
        self._max_raw = int(max_raw_rows_per_platform)
        self._max_hourly = int(max_hourly_rows_per_platform)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self._path), isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA busy_timeout=30000")
            self._db.executescript(_HISTORY_SQLITE_SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _load_raw(row: tuple[Any, ...]) -> UtilizationSample:
        pid, skind, skey, ts_ms, document = row
        try:
            sample = UtilizationSample.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored utilization sample for {pid} is corrupt or tampered with",
                code="utilization_history_corrupt",
                details={"platform_id": pid},
            ) from exc
        if (
            sample.platform_id,
            sample.subject_kind.value,
            sample.subject_key,
            _to_ms(sample.sampled_at),
        ) != (pid, skind, skey, ts_ms):
            raise InvariantViolationError(
                f"stored utilization sample for {pid} does not match indexed columns",
                code="utilization_history_corrupt",
                details={"platform_id": pid},
            )
        return sample

    @staticmethod
    def _load_hourly(row: tuple[Any, ...]) -> HourlyUtilizationBucket:
        pid, skind, skey, bucket_ms, last_ms, document = row
        try:
            bucket = HourlyUtilizationBucket.from_json(document)
        except DomainValidationError as exc:
            raise InvariantViolationError(
                f"stored hourly utilization bucket for {pid} is corrupt or tampered with",
                code="utilization_history_corrupt",
                details={"platform_id": pid},
            ) from exc
        if (
            bucket.platform_id,
            bucket.subject_kind.value,
            bucket.subject_key,
            _to_ms(bucket.bucket_start),
            _to_ms(bucket.last_sampled_at),
        ) != (pid, skind, skey, bucket_ms, last_ms):
            raise InvariantViolationError(
                f"stored hourly utilization bucket for {pid} does not match indexed columns",
                code="utilization_history_corrupt",
                details={"platform_id": pid},
            )
        return bucket

    def record_samples(
        self,
        samples: Sequence[UtilizationSample],
        *,
        now: datetime,
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                touched_platforms: set[str] = set()
                for sample in samples:
                    touched_platforms.add(sample.platform_id)
                    ts_ms = _to_ms(sample.sampled_at)
                    existing_raw_row = self._db.execute(
                        "SELECT platform_id, subject_kind, subject_key, sampled_at_ms, document "
                        "FROM virtualization_utilization_raw "
                        "WHERE platform_id = ? AND subject_kind = ? AND subject_key = ? "
                        "AND sampled_at_ms = ?",
                        (
                            sample.platform_id,
                            sample.subject_kind.value,
                            sample.subject_key,
                            ts_ms,
                        ),
                    ).fetchone()
                    replaced_raw = (
                        self._load_raw(existing_raw_row) if existing_raw_row is not None else None
                    )
                    self._db.execute(
                        "INSERT INTO virtualization_utilization_raw "
                        "(platform_id, subject_kind, subject_key, sampled_at_ms, document) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(platform_id, subject_kind, subject_key, sampled_at_ms) "
                        "DO UPDATE SET document = excluded.document",
                        (
                            sample.platform_id,
                            sample.subject_kind.value,
                            sample.subject_key,
                            ts_ms,
                            sample.model_dump_json(),
                        ),
                    )

                    bucket_ms = _to_ms(_hour_floor(sample.sampled_at))
                    existing_bucket_row = self._db.execute(
                        "SELECT platform_id, subject_kind, subject_key, bucket_start_ms, "
                        "last_sampled_at_ms, document "
                        "FROM virtualization_utilization_hourly "
                        "WHERE platform_id = ? AND subject_kind = ? AND subject_key = ? "
                        "AND bucket_start_ms = ?",
                        (
                            sample.platform_id,
                            sample.subject_kind.value,
                            sample.subject_key,
                            bucket_ms,
                        ),
                    ).fetchone()
                    existing_bucket = (
                        self._load_hourly(existing_bucket_row)
                        if existing_bucket_row is not None
                        else None
                    )
                    merged = _merge_bucket(existing_bucket, sample, replaced_raw=replaced_raw)
                    self._db.execute(
                        "INSERT INTO virtualization_utilization_hourly "
                        "(platform_id, subject_kind, subject_key, bucket_start_ms, "
                        "last_sampled_at_ms, document) "
                        "VALUES (?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(platform_id, subject_kind, subject_key, bucket_start_ms) "
                        "DO UPDATE SET last_sampled_at_ms = excluded.last_sampled_at_ms, "
                        "document = excluded.document",
                        (
                            merged.platform_id,
                            merged.subject_kind.value,
                            merged.subject_key,
                            bucket_ms,
                            _to_ms(merged.last_sampled_at),
                            merged.model_dump_json(),
                        ),
                    )

                self._prune_tx(
                    now=now,
                    history_days=history_days,
                    platforms=touched_platforms or None,
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def prune(
        self,
        *,
        now: datetime,
        history_days: int = DEFAULT_HISTORY_DAYS,
    ) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._prune_tx(now=now, history_days=history_days, platforms=None)
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def _prune_tx(
        self,
        *,
        now: datetime,
        history_days: int,
        platforms: set[str] | None,
    ) -> None:
        days = _clamp_history_days(history_days)
        raw_cutoff_ms = _to_ms(now - timedelta(hours=RAW_RETENTION_HOURS))
        hourly_cutoff_ms = _to_ms(now - timedelta(days=days))

        self._db.execute(
            "DELETE FROM virtualization_utilization_raw WHERE sampled_at_ms < ?",
            (raw_cutoff_ms,),
        )
        self._db.execute(
            "DELETE FROM virtualization_utilization_hourly WHERE last_sampled_at_ms < ?",
            (hourly_cutoff_ms,),
        )

        if platforms is None:
            raw_pids = [
                str(r[0])
                for r in self._db.execute(
                    "SELECT DISTINCT platform_id FROM virtualization_utilization_raw"
                ).fetchall()
            ]
            hourly_pids = [
                str(r[0])
                for r in self._db.execute(
                    "SELECT DISTINCT platform_id FROM virtualization_utilization_hourly"
                ).fetchall()
            ]
        else:
            raw_pids = sorted(platforms)
            hourly_pids = sorted(platforms)

        for pid in raw_pids:
            count = int(
                self._db.execute(
                    "SELECT COUNT(*) FROM virtualization_utilization_raw WHERE platform_id = ?",
                    (pid,),
                ).fetchone()[0]
            )
            if count > self._max_raw:
                excess = count - self._max_raw
                self._db.execute(
                    "DELETE FROM virtualization_utilization_raw WHERE rowid IN ("
                    "SELECT rowid FROM virtualization_utilization_raw WHERE platform_id = ? "
                    "ORDER BY sampled_at_ms ASC, subject_kind ASC, subject_key ASC LIMIT ?"
                    ")",
                    (pid, excess),
                )

        for pid in hourly_pids:
            count = int(
                self._db.execute(
                    "SELECT COUNT(*) FROM virtualization_utilization_hourly WHERE platform_id = ?",
                    (pid,),
                ).fetchone()[0]
            )
            if count > self._max_hourly:
                excess = count - self._max_hourly
                self._db.execute(
                    "DELETE FROM virtualization_utilization_hourly WHERE rowid IN ("
                    "SELECT rowid FROM virtualization_utilization_hourly WHERE platform_id = ? "
                    "ORDER BY bucket_start_ms ASC, subject_kind ASC, subject_key ASC LIMIT ?"
                    ")",
                    (pid, excess),
                )

    def list_raw(
        self,
        *,
        since: datetime,
        until: datetime,
        platform_ids: Iterable[str] | None = None,
        subject_kind: UtilizationSubjectKind | None = None,
    ) -> tuple[UtilizationSample, ...]:
        clauses = ["sampled_at_ms >= ?", "sampled_at_ms <= ?"]
        params: list[Any] = [_to_ms(since), _to_ms(until)]
        if platform_ids is not None:
            pids = sorted(set(platform_ids))
            if not pids:
                return ()
            placeholders = ",".join("?" for _ in pids)
            clauses.append(f"platform_id IN ({placeholders})")
            params.extend(pids)
        if subject_kind is not None:
            clauses.append("subject_kind = ?")
            params.append(subject_kind.value)
        sql = (
            "SELECT platform_id, subject_kind, subject_key, sampled_at_ms, document "
            f"FROM virtualization_utilization_raw WHERE {' AND '.join(clauses)} "
            "ORDER BY sampled_at_ms ASC, platform_id ASC, subject_kind ASC, subject_key ASC"
        )
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return tuple(self._load_raw(r) for r in rows)

    def list_hourly(
        self,
        *,
        since: datetime,
        until: datetime,
        platform_ids: Iterable[str] | None = None,
        subject_kind: UtilizationSubjectKind | None = None,
    ) -> tuple[HourlyUtilizationBucket, ...]:
        clauses = ["last_sampled_at_ms >= ?", "bucket_start_ms <= ?"]
        params: list[Any] = [_to_ms(since), _to_ms(until)]
        if platform_ids is not None:
            pids = sorted(set(platform_ids))
            if not pids:
                return ()
            placeholders = ",".join("?" for _ in pids)
            clauses.append(f"platform_id IN ({placeholders})")
            params.extend(pids)
        if subject_kind is not None:
            clauses.append("subject_kind = ?")
            params.append(subject_kind.value)
        sql = (
            "SELECT platform_id, subject_kind, subject_key, bucket_start_ms, "
            "last_sampled_at_ms, document "
            f"FROM virtualization_utilization_hourly WHERE {' AND '.join(clauses)} "
            "ORDER BY bucket_start_ms ASC, platform_id ASC, subject_kind ASC, subject_key ASC"
        )
        with self._lock:
            rows = self._db.execute(sql, tuple(params)).fetchall()
        return tuple(self._load_hourly(r) for r in rows)

    def delete_platform(self, platform_id: str) -> None:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._db.execute(
                    "DELETE FROM virtualization_utilization_raw WHERE platform_id = ?",
                    (platform_id,),
                )
                self._db.execute(
                    "DELETE FROM virtualization_utilization_hourly WHERE platform_id = ?",
                    (platform_id,),
                )
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def row_counts(self, *, platform_id: str | None = None) -> UtilizationRowCounts:
        with self._lock:
            if platform_id is None:
                raw_count = int(
                    self._db.execute(
                        "SELECT COUNT(*) FROM virtualization_utilization_raw"
                    ).fetchone()[0]
                )
                hourly_count = int(
                    self._db.execute(
                        "SELECT COUNT(*) FROM virtualization_utilization_hourly"
                    ).fetchone()[0]
                )
            else:
                raw_count = int(
                    self._db.execute(
                        "SELECT COUNT(*) FROM virtualization_utilization_raw WHERE platform_id = ?",
                        (platform_id,),
                    ).fetchone()[0]
                )
                hourly_count = int(
                    self._db.execute(
                        "SELECT COUNT(*) FROM virtualization_utilization_hourly "
                        "WHERE platform_id = ?",
                        (platform_id,),
                    ).fetchone()[0]
                )
        return UtilizationRowCounts(
            raw_rows=raw_count,
            hourly_rows=hourly_count,
            total_rows=raw_count + hourly_count,
        )


# -- Sample extraction & top-5 query builder ------------------------------------------


def _cluster_cpu_pct(c: MonitorCluster) -> float:
    if c.cpu_usage_percent > 0.0 or c.cpu_capacity_mhz == 0:
        return round(float(c.cpu_usage_percent), 2)
    return compute_percent(c.cpu_used_mhz, c.cpu_capacity_mhz)


def _cluster_mem_pct(c: MonitorCluster) -> float:
    if c.memory_usage_percent > 0.0 or c.memory_capacity_mb == 0:
        return round(float(c.memory_usage_percent), 2)
    return compute_percent(c.memory_used_mb, c.memory_capacity_mb)


def _host_cpu_pct(h: MonitorHost) -> float:
    if h.cpu_usage_percent > 0.0 or h.cpu_capacity_mhz == 0:
        return round(float(h.cpu_usage_percent), 2)
    return compute_percent(h.cpu_used_mhz, h.cpu_capacity_mhz)


def _host_mem_pct(h: MonitorHost) -> float:
    if h.memory_usage_percent > 0.0 or h.memory_total_mb == 0:
        return round(float(h.memory_usage_percent), 2)
    return compute_percent(h.memory_used_mb, h.memory_total_mb)


def _datastore_used_pct(d: MonitorDatastore) -> float:
    if d.used_percent > 0.0 or d.capacity_bytes == 0:
        return round(float(d.used_percent), 2)
    return compute_percent(d.used_bytes, d.capacity_bytes)


def extract_poll_samples(event: PollCompletedEvent) -> tuple[UtilizationSample, ...]:
    """Extract platform, cluster, host, and datastore samples from a successful poll."""
    if (
        not event.succeeded
        or event.snapshot_record is None
        or not event.platform.metric_groups.utilization_history
    ):
        return ()

    platform = event.platform
    snap = event.snapshot_record.snapshot
    sampled_at = event.polled_at
    hosts = snap.hosts
    clusters = snap.clusters
    datastores = snap.datastores

    cpu_cap = (
        sum(h.cpu_capacity_mhz for h in hosts)
        if hosts
        else sum(c.cpu_capacity_mhz for c in clusters)
    )
    cpu_used = (
        sum(h.cpu_used_mhz for h in hosts) if hosts else sum(c.cpu_used_mhz for c in clusters)
    )
    if cpu_cap > 0:
        plat_cpu = compute_percent(cpu_used, cpu_cap)
    elif hosts:
        weights = [max(1, h.physical_cores) for h in hosts]
        plat_cpu = round(
            sum(_host_cpu_pct(h) * w for h, w in zip(hosts, weights, strict=True)) / sum(weights),
            2,
        )
    elif clusters:
        weights = [max(1, c.physical_cores) for c in clusters]
        plat_cpu = round(
            sum(_cluster_cpu_pct(c) * w for c, w in zip(clusters, weights, strict=True))
            / sum(weights),
            2,
        )
    else:
        plat_cpu = 0.0

    mem_cap = (
        sum(h.memory_total_mb for h in hosts)
        if hosts
        else sum(c.memory_capacity_mb for c in clusters)
    )
    mem_used = (
        sum(h.memory_used_mb for h in hosts) if hosts else sum(c.memory_used_mb for c in clusters)
    )
    if mem_cap > 0:
        plat_mem = compute_percent(mem_used, mem_cap)
    elif hosts:
        plat_mem = round(sum(_host_mem_pct(h) for h in hosts) / len(hosts), 2)
    elif clusters:
        plat_mem = round(sum(_cluster_mem_pct(c) for c in clusters) / len(clusters), 2)
    else:
        plat_mem = 0.0

    storage_cap = sum(d.capacity_bytes for d in datastores)
    storage_used = sum(d.used_bytes for d in datastores)
    if storage_cap > 0:
        plat_used: float | None = compute_percent(storage_used, storage_cap)
    elif datastores:
        plat_used = round(sum(_datastore_used_pct(d) for d in datastores) / len(datastores), 2)
    else:
        plat_used = 0.0

    samples: list[UtilizationSample] = [
        UtilizationSample(
            platform_id=platform.id,
            subject_kind=UtilizationSubjectKind.PLATFORM,
            subject_key=platform.id,
            subject_name=platform.name,
            sampled_at=sampled_at,
            cpu_percent=plat_cpu,
            memory_percent=plat_mem,
            used_percent=plat_used,
        )
    ]

    for c in clusters:
        samples.append(
            UtilizationSample(
                platform_id=platform.id,
                subject_kind=UtilizationSubjectKind.CLUSTER,
                subject_key=f"{c.datacenter}/{c.name}",
                subject_name=c.name,
                datacenter=c.datacenter,
                cluster=c.name,
                sampled_at=sampled_at,
                cpu_percent=_cluster_cpu_pct(c),
                memory_percent=_cluster_mem_pct(c),
            )
        )

    for h in hosts:
        samples.append(
            UtilizationSample(
                platform_id=platform.id,
                subject_kind=UtilizationSubjectKind.HOST,
                subject_key=f"{h.datacenter}/{h.cluster or '-'}/{h.name}",
                subject_name=h.name,
                datacenter=h.datacenter,
                cluster=h.cluster or "",
                sampled_at=sampled_at,
                cpu_percent=_host_cpu_pct(h),
                memory_percent=_host_mem_pct(h),
            )
        )

    for d in datastores:
        samples.append(
            UtilizationSample(
                platform_id=platform.id,
                subject_kind=UtilizationSubjectKind.DATASTORE,
                subject_key=f"{d.datacenter}/{d.name}",
                subject_name=d.name,
                datacenter=d.datacenter,
                clusters=d.clusters,
                sampled_at=sampled_at,
                used_percent=_datastore_used_pct(d),
            )
        )

    return tuple(samples)


def query_top_utilization(
    store: UtilizationHistoryStore,
    *,
    platforms_by_id: Mapping[str, VirtualizationPlatform],
    now: datetime,
    chart_range: UtilizationRange = UtilizationRange.TWENTY_FOUR_HOURS,
    history_days: int = DEFAULT_HISTORY_DAYS,
    datacenter: str | None = None,
    cluster: str | None = None,
    host: str | None = None,
    level: UtilizationLevel = UtilizationLevel.AUTO,
    top_n: int = TOP_BUSIEST_SERIES_LIMIT,
) -> UtilizationQueryResult:
    """Build top-5 busiest CPU %, memory %, and datastore used % chart series for a scope."""
    clamped_days = _clamp_history_days(history_days)
    granularity = chart_range.granularity
    raw_window = chart_range.duration
    if granularity is UtilizationGranularity.HOURLY:
        effective_window = min(raw_window, timedelta(days=clamped_days))
    else:
        effective_window = raw_window
    window_start = now - effective_window
    window_end = now

    if not platforms_by_id:
        default_kind = (
            UtilizationSubjectKind.HOST
            if (host is not None or cluster is not None or level is UtilizationLevel.HOST)
            else (
                UtilizationSubjectKind.PLATFORM
                if level is UtilizationLevel.PLATFORM
                else UtilizationSubjectKind.CLUSTER
            )
        )
        return UtilizationQueryResult(
            range=chart_range,
            granularity=granularity,
            history_days=clamped_days,
            window_start=window_start,
            window_end=window_end,
            subject_kind=default_kind,
        )

    pids = tuple(sorted(platforms_by_id))
    rows: Sequence[UtilizationSample | HourlyUtilizationBucket]
    if granularity is UtilizationGranularity.RAW:
        rows = store.list_raw(since=window_start, until=window_end, platform_ids=pids)
    else:
        rows = store.list_hourly(since=window_start, until=window_end, platform_ids=pids)

    def point_time(r: UtilizationSample | HourlyUtilizationBucket) -> datetime:
        return r.sampled_at if isinstance(r, UtilizationSample) else r.bucket_start

    def matches_compute_scope(
        r: UtilizationSample | HourlyUtilizationBucket, target_kind: UtilizationSubjectKind
    ) -> bool:
        if r.subject_kind is not target_kind:
            return False
        if target_kind is UtilizationSubjectKind.PLATFORM:
            return datacenter is None and cluster is None and host is None
        if datacenter is not None and r.datacenter != datacenter:
            return False
        if cluster is not None and r.cluster != cluster:
            return False
        return not (
            host is not None
            and (r.subject_kind is not UtilizationSubjectKind.HOST or r.subject_name != host)
        )

    def matches_datastore_scope(r: UtilizationSample | HourlyUtilizationBucket) -> bool:
        if r.subject_kind is not UtilizationSubjectKind.DATASTORE:
            return False
        if datacenter is not None and r.datacenter != datacenter:
            return False
        return not (cluster is not None and cluster not in r.clusters)

    # Resolve subject kind for compute (CPU / memory) charts.
    resolved_kind: UtilizationSubjectKind
    if level is UtilizationLevel.PLATFORM:
        resolved_kind = UtilizationSubjectKind.PLATFORM
    elif level is UtilizationLevel.CLUSTER:
        resolved_kind = UtilizationSubjectKind.CLUSTER
    elif level is UtilizationLevel.HOST or host is not None:
        resolved_kind = UtilizationSubjectKind.HOST
    elif cluster is not None:
        has_hosts = any(matches_compute_scope(r, UtilizationSubjectKind.HOST) for r in rows)
        resolved_kind = UtilizationSubjectKind.HOST if has_hosts else UtilizationSubjectKind.CLUSTER
    else:
        has_clusters = any(matches_compute_scope(r, UtilizationSubjectKind.CLUSTER) for r in rows)
        if has_clusters:
            resolved_kind = UtilizationSubjectKind.CLUSTER
        elif any(matches_compute_scope(r, UtilizationSubjectKind.HOST) for r in rows):
            resolved_kind = UtilizationSubjectKind.HOST
        else:
            resolved_kind = UtilizationSubjectKind.PLATFORM

    compute_rows = [r for r in rows if matches_compute_scope(r, resolved_kind)]
    datastore_rows = [r for r in rows if matches_datastore_scope(r)]
    multi_platform = len(platforms_by_id) > 1

    def build_ranked_series(
        source_rows: Sequence[UtilizationSample | HourlyUtilizationBucket],
        metric_attr: str,
    ) -> tuple[UtilizationSeries, ...]:
        grouped: dict[tuple[str, str], list[UtilizationSample | HourlyUtilizationBucket]] = {}
        for row in source_rows:
            val = getattr(row, metric_attr)
            if val is None:
                continue
            grouped.setdefault((row.platform_id, row.subject_key), []).append(row)

        built: list[UtilizationSeries] = []
        for (pid, skey), items in grouped.items():
            platform = platforms_by_id.get(pid)
            if platform is None:
                continue
            ordered = sorted(items, key=lambda x: _to_ms(point_time(x)))
            pts = tuple(
                UtilizationPoint(at=point_time(item), value=float(getattr(item, metric_attr)))
                for item in ordered
            )
            if not pts:
                continue
            last_row = ordered[-1]
            values = [p.value for p in pts]
            latest_val = values[-1]
            avg_val = round(sum(values) / len(values), 2)
            peak_val = round(max(values), 2)
            label = (
                f"{platform.name} / {last_row.subject_name}"
                if (multi_platform and last_row.subject_kind is not UtilizationSubjectKind.PLATFORM)
                else last_row.subject_name
            )
            built.append(
                UtilizationSeries(
                    id=f"{pid}:{last_row.subject_kind.value}:{skey}",
                    label=label,
                    platform_id=pid,
                    platform_name=platform.name,
                    simulated=platform.simulated,
                    subject_kind=last_row.subject_kind,
                    subject_name=last_row.subject_name,
                    datacenter=last_row.datacenter or None,
                    cluster=last_row.cluster or None,
                    unit="%",
                    latest_value=latest_val,
                    average_value=avg_val,
                    peak_value=peak_val,
                    points=pts,
                )
            )

        ranked = sorted(
            built,
            key=lambda s: (
                -(s.latest_value if s.latest_value is not None else -1.0),
                -(s.average_value if s.average_value is not None else -1.0),
                -(s.peak_value if s.peak_value is not None else -1.0),
                s.platform_name.lower(),
                s.subject_name.lower(),
                s.id,
            ),
        )
        return tuple(ranked[: max(1, int(top_n))])

    return UtilizationQueryResult(
        range=chart_range,
        granularity=granularity,
        history_days=clamped_days,
        window_start=window_start,
        window_end=window_end,
        subject_kind=resolved_kind,
        cpu_series=build_ranked_series(compute_rows, "cpu_percent"),
        memory_series=build_ranked_series(compute_rows, "memory_percent"),
        datastore_series=build_ranked_series(datastore_rows, "used_percent"),
    )
