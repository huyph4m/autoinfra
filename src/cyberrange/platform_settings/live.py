"""Live settings change notifier and typed live-settings provider (task T71; amendment A4.2)."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import Field

from cyberrange.domain import (
    DomainModel,
    JsonData,
    QuotaRequest,
    SettingChangeId,
    UtcDatetime,
)
from cyberrange.platform_settings.models import SettingSource

if TYPE_CHECKING:
    from cyberrange.api.settings import VirtualizationIssueThresholds
    from cyberrange.platform_settings.service import PlatformSettingsService

LOG = logging.getLogger("cyberrange.platform_settings")


class SettingChangeEvent(DomainModel):
    """Immutable notification emitted when a ``SettingApply.LIVE`` setting changes or resets."""

    key: str
    old_value: JsonData
    new_value: JsonData
    source: SettingSource
    revision: int = Field(ge=0)
    change_id: SettingChangeId | None = None
    updated_at: UtcDatetime
    updated_by: str


SettingChangeCallback = Callable[[SettingChangeEvent], None]


class SettingsChangeNotifier:
    """Thread-safe subscription hub for ``SettingApply.LIVE`` changes.

    Subscribers are notified in deterministic registration order outside the subscription lock.
    An unexpected exception raised by one subscriber is isolated (class name recorded in
    ``last_error``, never its message) so remaining subscribers still run.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._next_id = 1
        self._subscribers: dict[int, tuple[frozenset[str] | None, SettingChangeCallback]] = {}
        self.last_error: str | None = None

    def subscribe(
        self,
        callback: SettingChangeCallback,
        *,
        keys: Iterable[str] | None = None,
    ) -> Callable[[], None]:
        """Register ``callback`` for live setting changes (filtered to ``keys`` when given).

        Returns an idempotent ``unsubscribe()`` callable.
        """
        key_filter = frozenset(keys) if keys is not None else None
        with self._lock:
            sub_id = self._next_id
            self._next_id += 1
            self._subscribers[sub_id] = (key_filter, callback)

        def unsubscribe() -> None:
            with self._lock:
                self._subscribers.pop(sub_id, None)

        return unsubscribe

    def notify(self, event: SettingChangeEvent) -> None:
        with self._lock:
            matching = [
                cb
                for sub_id in sorted(self._subscribers)
                for filt, cb in (self._subscribers[sub_id],)
                if filt is None or event.key in filt
            ]
        for callback in matching:
            try:
                callback(event)
            except Exception as exc:
                self.last_error = type(exc).__name__
                LOG.warning(
                    "live setting subscriber failed for key %r (%s)",
                    event.key,
                    type(exc).__name__,
                )


class LiveSettingsProvider:
    """Read-only live settings facade injected into services (T71, T75, T76)."""

    def __init__(self, service: PlatformSettingsService) -> None:
        self._service = service

    def subscribe(
        self,
        callback: SettingChangeCallback,
        *,
        keys: Iterable[str] | None = None,
    ) -> Callable[[], None]:
        return self._service.subscribe(callback, keys=keys)

    # -------------------------------------------------------------- schedulers

    def health_scheduler_enabled(self) -> bool:
        return self._service.health_scheduler_enabled()

    def health_period_seconds(self) -> float:
        return self._service.health_period_seconds()

    def instance_sweeper_enabled(self) -> bool:
        return self._service.instance_sweeper_enabled()

    def instance_sweeper_period_seconds(self) -> float:
        return self._service.instance_sweeper_period_seconds()

    # ----------------------------------------------------------- tenant quotas

    def tenant_quotas(self) -> Mapping[str, QuotaRequest]:
        return self._service.tenant_quotas()

    # -------------------------------------------------------- knowledge center

    def knowledge_max_video_bytes(self) -> int:
        return self._service.knowledge_max_video_bytes()

    def knowledge_max_attachment_bytes(self) -> int:
        return self._service.knowledge_max_attachment_bytes()

    def knowledge_max_presentation_bytes(self) -> int:
        return self._service.knowledge_max_presentation_bytes()

    def knowledge_max_document_bytes(self) -> int:
        return self._service.knowledge_max_document_bytes()

    def knowledge_tenant_quota_bytes(self) -> int:
        return self._service.knowledge_tenant_quota_bytes()

    def knowledge_upload_ttl_seconds(self) -> int:
        return self._service.knowledge_upload_ttl_seconds()

    def knowledge_max_uploads_per_tenant(self) -> int:
        return self._service.knowledge_max_uploads_per_tenant()

    # ---------------------------------------------- virtualization (T75 & T76)

    def virtualization_monitor_enabled(self) -> bool:
        return self._service.virtualization_monitor_enabled()

    def virtualization_poll_seconds(self) -> int:
        return self._service.virtualization_poll_seconds()

    def virtualization_poll_timeout_seconds(self) -> int:
        return self._service.virtualization_poll_timeout_seconds()

    def virtualization_history_days(self) -> int:
        return self._service.virtualization_history_days()

    def virtualization_issue_thresholds(self) -> VirtualizationIssueThresholds | Any:
        return self._service.virtualization_issue_thresholds()
