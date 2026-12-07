"""T71 acceptance tests (criteria 1-5): live application of SettingApply.LIVE settings without
restart, scheduler lifecycle & 100-toggle zero-thread-leak proof, live knowledge upload limits
with in-flight upload isolation, live tenant quotas without revoking existing reservations,
restart-class immutability until restart, and FixedClock determinism with zero sleep calls."""

from __future__ import annotations

import ast
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.api.settings import BootstrapAdminSettings
from cyberrange.domain import (
    DEFAULT_EPOCH,
    FixedClock,
    KnowledgeKind,
    PlatformRole,
    PolicyDeniedError,
    Principal,
    Role,
    SequentialIdFactory,
    SettingApply,
    TimeWindow,
)
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.instances import ExpirySweeper, LaunchRequest, SweeperThread
from cyberrange.integrations import HealthScheduler, SchedulerThread
from cyberrange.inventory import Capacity, ReservationRequest, ReservationState
from cyberrange.knowledge import (
    EntryMetadata,
    EntryNotFoundError,
    KnowledgeQuotaError,
    UploadRejectedError,
)
from cyberrange.knowledge.sniff import OOXML_PPTX_TYPE
from cyberrange.platform_settings import (
    CATALOG_ENTRIES,
    SettingChangeEvent,
    SettingSource,
)
from cyberrange.scenarios import Caller

API = "/api/v1"
BOOT_SECRET = "LiveSettingsAdminBoot#Pass9912!"
FAST_IDENTITY = IdentityConfig(
    scrypt=ScryptParams(n=16, r=1, p=1),
    session_idle_seconds=86_400,
    session_absolute_seconds=172_800,
)
MP4_HEAD = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom"
PDF_HEAD = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"

PLATFORM_ADMIN = Principal(
    id="usr_root",
    tenant="acme",
    roles=(
        PlatformRole.PLATFORM_ADMIN.value,
        Role.TENANT_ADMIN.value,
        Role.TEMPLATE_OWNER.value,
        Role.TRAINER.value,
    ),
)
ACME_CURATOR = Principal(
    id="usr_alice",
    tenant="acme",
    roles=(Role.TEMPLATE_OWNER.value, Role.TRAINER.value, Role.TENANT_ADMIN.value),
)


def _full_quota(vcpu: int) -> dict[str, int]:
    return {
        "vcpu": vcpu,
        "memory_mb": 65_536,
        "storage_gb": 1_000,
        "physical_duts": 4,
        "generator_ports": 4,
        "licenses": 4,
        "access_grants": 10,
    }


def _make_app(
    tmp_path: Path,
    *,
    extra_settings: dict[str, Any] | None = None,
) -> tuple[Any, FixedClock]:
    clock = FixedClock(DEFAULT_EPOCH)
    ids = SequentialIdFactory()
    env = {"CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD": BOOT_SECRET}
    settings = Settings(
        storage="sqlite",
        data_dir=tmp_path,
        job_executor="inline",
        identity_config=FAST_IDENTITY,
        bootstrap_admin=BootstrapAdminSettings(
            login="root",
            tenant="acme",
            password_ref="secret://bootstrap/admin",
        ),
        **(extra_settings or {}),
    )
    app = create_app(
        settings,
        clock=clock,
        ids=ids,
        environ=env,
    )
    return app, clock


def _admin_headers(client: TestClient) -> dict[str, str]:
    resp = client.post(
        f"{API}/auth/sign-in",
        json={"login": "root", "password": BOOT_SECRET, "delivery": "bearer"},
    )
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


# ------------------------------------------------ notifier & virtualization accessors


def test_live_notifier_subscriptions_filtering_isolation_and_virtualization_accessors(
    tmp_path: Path,
) -> None:
    app, clock = _make_app(tmp_path)
    svc = app.state.services.platform_settings
    live = svc.live

    all_events: list[SettingChangeEvent] = []
    virt_events: list[SettingChangeEvent] = []
    secret_marker = "SubscriberFailureSecretMarker#9941!"

    def broken_listener(_evt: SettingChangeEvent) -> None:
        raise RuntimeError(f"listener crash carrying {secret_marker}")

    unsub_all = live.subscribe(all_events.append)
    unsub_broken = live.subscribe(broken_listener, keys=("virtualization_poll_seconds",))
    unsub_virt = live.subscribe(
        virt_events.append,
        keys=(
            "virtualization_monitor",
            "virtualization_poll_seconds",
            "virtualization_poll_timeout_seconds",
            "virtualization_history_days",
            "virtualization_issue_thresholds",
        ),
    )

    try:
        # Restart-class change NEVER triggers live notifier and NEVER updates effective value
        restart_state, _ = svc.set_setting(PLATFORM_ADMIN, "job_workers", 16)
        assert restart_state.effective_value == 4
        assert restart_state.pending_restart is True
        assert all_events == [] and virt_events == []

        # Virtualization live settings update immediately and notify subscribers
        clock.advance(delta=timedelta(seconds=10))
        svc.set_setting(PLATFORM_ADMIN, "virtualization_monitor", True)
        assert live.virtualization_monitor_enabled() is True

        svc.set_setting(
            PLATFORM_ADMIN,
            "virtualization_poll_seconds",
            120,
            idempotency_key="idem-vpoll-1",
        )
        assert live.virtualization_poll_seconds() == 120
        # Broken subscriber was isolated without leaking its exception text or blocking virt_events
        assert svc.notifier.last_error == "RuntimeError"
        assert secret_marker not in repr(svc.notifier.last_error)

        # Idempotent replay does NOT emit a duplicate live notification
        _, replayed = svc.set_setting(
            PLATFORM_ADMIN,
            "virtualization_poll_seconds",
            120,
            idempotency_key="idem-vpoll-1",
        )
        assert replayed is True
        assert [e.key for e in virt_events] == [
            "virtualization_monitor",
            "virtualization_poll_seconds",
        ]

        svc.set_setting(PLATFORM_ADMIN, "virtualization_poll_timeout_seconds", 45)
        svc.set_setting(PLATFORM_ADMIN, "virtualization_history_days", 90)
        svc.set_setting(
            PLATFORM_ADMIN,
            "virtualization_issue_thresholds",
            {
                "host_cpu_percent": 80,
                "host_memory_percent": 82,
                "datastore_used_percent": 75,
            },
        )
        assert live.virtualization_poll_timeout_seconds() == 45
        assert live.virtualization_history_days() == 90
        thresholds = live.virtualization_issue_thresholds()
        assert (
            thresholds.host_cpu_percent,
            thresholds.host_memory_percent,
            thresholds.datastore_used_percent,
        ) == (80, 82, 75)

        # Unsubscribing stops delivery to that listener
        unsub_virt()
        count_before_reset = len(virt_events)
        reset_state = svc.reset_setting(PLATFORM_ADMIN, "virtualization_poll_seconds")
        assert reset_state.effective_value == 300
        assert reset_state.source is SettingSource.DEFAULT
        assert reset_state.pending_restart is False
        assert live.virtualization_poll_seconds() == 300
        assert len(virt_events) == count_before_reset
        assert all_events[-1].key == "virtualization_poll_seconds"
        assert (all_events[-1].old_value, all_events[-1].new_value) == (120, 300)
    finally:
        unsub_broken()
        unsub_all()
        app.state.services.close()


# --------------------------- c1: schedulers start/stop, periods & 100-switch proof


def test_health_scheduler_and_instance_sweeper_start_stop_period_and_100_toggles_without_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, clock = _make_app(
        tmp_path,
        extra_settings={
            "tenant_quotas": {"acme": _full_quota(32)},
        },
    )
    services = app.state.services

    health_tick_event = threading.Event()
    health_tick_count = {"n": 0}
    health_periods_seen: list[float] = []
    health_period_changed = threading.Event()

    sweeper_tick_event = threading.Event()
    sweeper_tick_count = {"n": 0}
    sweeper_periods_seen: list[float] = []
    sweeper_period_changed = threading.Event()

    real_health_tick = HealthScheduler.tick
    real_sweeper_tick = ExpirySweeper.tick
    real_health_wait = SchedulerThread._wait
    real_sweeper_wait = SweeperThread._wait

    def spy_health_tick(self: HealthScheduler) -> Any:
        report = real_health_tick(self)
        health_tick_count["n"] += 1
        health_tick_event.set()
        return report

    def spy_sweeper_tick(self: ExpirySweeper) -> Any:
        report = real_sweeper_tick(self)
        sweeper_tick_count["n"] += 1
        sweeper_tick_event.set()
        return report

    def spy_health_wait(self: SchedulerThread, seconds: float) -> None:
        health_periods_seen.append(seconds)
        if seconds == 19.5:
            health_period_changed.set()
        real_health_wait(self, seconds)

    def spy_sweeper_wait(self: SweeperThread, seconds: float) -> None:
        sweeper_periods_seen.append(seconds)
        if seconds == 42.0:
            sweeper_period_changed.set()
        real_sweeper_wait(self, seconds)

    monkeypatch.setattr(HealthScheduler, "tick", spy_health_tick)
    monkeypatch.setattr(ExpirySweeper, "tick", spy_sweeper_tick)
    monkeypatch.setattr(SchedulerThread, "_wait", spy_health_wait)
    monkeypatch.setattr(SweeperThread, "_wait", spy_sweeper_wait)

    with TestClient(app) as client:
        admin_hdrs = _admin_headers(client)
        assert not hasattr(app.state, "health_thread")
        assert not hasattr(app.state, "instance_sweeper_thread")

        # Seed a simulated connection and an active instance whose expiry window will pass
        conn_resp = client.post(
            f"{API}/connections",
            headers=admin_hdrs,
            json={"name": "sim-probe", "connection_type": "simulated"},
        )
        assert conn_resp.status_code == 201, conn_resp.text
        conn_id = conn_resp.json()["id"]

        caller = Caller.of(ACME_CURATOR)
        scenario = services.scenarios.create_from_template(caller, template_id="inline-dut")
        services.scenarios.submit(caller, scenario.id)
        services.scenarios.approve(caller, scenario.id)
        win1 = TimeWindow(start=DEFAULT_EPOCH, end=DEFAULT_EPOCH + timedelta(hours=1))
        ticket1 = services.instances.launch(
            ACME_CURATOR,
            LaunchRequest(scenario_id=scenario.id, window=win1),
        )
        inst1_id = ticket1.instance.id
        services.instances.run_launch("acme", inst1_id, actor=ACME_CURATOR.id)

        # Advance FixedClock past inst1's window + grace; with both schedulers OFF, nothing runs
        clock.advance(delta=timedelta(hours=3))
        assert services.integration_health.store.find(conn_id) is None
        assert (
            services.reservations.get(ticket1.instance.reservation_id).state
            is ReservationState.HELD
        )
        assert health_tick_count["n"] == 0
        assert sweeper_tick_count["n"] == 0

        # 1. Switch health_scheduler ON via HTTP API -> starts checks within one period
        on_health = client.put(
            f"{API}/settings/health_scheduler",
            headers=admin_hdrs,
            json={"value": True},
        )
        assert on_health.status_code == 200
        assert on_health.json()["effective_value"] is True
        assert on_health.json()["pending_restart"] is False
        assert health_tick_event.wait(5.0)
        health_runner = app.state.health_thread
        assert health_runner.alive is True
        checked_state = services.integration_health.store.find(conn_id)
        assert checked_state is not None and checked_state.checks_total >= 1

        # Adjust health_period_seconds live -> wakes running thread and applies new period
        upd_h_period = client.put(
            f"{API}/settings/health_period_seconds",
            headers=admin_hdrs,
            json={"value": 19.5},
        )
        assert upd_h_period.status_code == 200
        assert health_period_changed.wait(5.0)
        assert 19.5 in health_periods_seen

        # Switch health_scheduler OFF via HTTP API -> stops cleanly without restart
        off_health = client.put(
            f"{API}/settings/health_scheduler",
            headers=admin_hdrs,
            json={"value": False},
        )
        assert off_health.status_code == 200
        assert health_runner.alive is False
        assert not hasattr(app.state, "health_thread")
        ticks_after_off = health_tick_count["n"]

        conn2 = client.post(
            f"{API}/connections",
            headers=admin_hdrs,
            json={"name": "sim-probe-2", "connection_type": "simulated"},
        )
        assert conn2.status_code == 201
        clock.advance(delta=timedelta(minutes=30))
        assert health_tick_count["n"] == ticks_after_off
        assert services.integration_health.store.find(conn2.json()["id"]) is None

        # 2. Switch instance_sweeper ON via HTTP API -> sweeps expired inst1 within one period
        on_sweeper = client.put(
            f"{API}/settings/instance_sweeper",
            headers=admin_hdrs,
            json={"value": True},
        )
        assert on_sweeper.status_code == 200
        assert on_sweeper.json()["effective_value"] is True
        assert on_sweeper.json()["pending_restart"] is False
        assert sweeper_tick_event.wait(5.0)
        sweeper_runner = app.state.instance_sweeper_thread
        assert sweeper_runner.alive is True
        assert (
            services.reservations.get(ticket1.instance.reservation_id).state
            is ReservationState.EXPIRED
        )
        del inst1_id

        # Adjust instance_sweeper_period_seconds live -> wakes running sweeper with new period
        upd_s_period = client.put(
            f"{API}/settings/instance_sweeper_period_seconds",
            headers=admin_hdrs,
            json={"value": 42.0},
        )
        assert upd_s_period.status_code == 200
        assert sweeper_period_changed.wait(5.0)
        assert 42.0 in sweeper_periods_seen

        # Switch instance_sweeper OFF via HTTP API -> stops cleanly without restart
        off_sweeper = client.put(
            f"{API}/settings/instance_sweeper",
            headers=admin_hdrs,
            json={"value": False},
        )
        assert off_sweeper.status_code == 200
        assert sweeper_runner.alive is False
        assert not hasattr(app.state, "instance_sweeper_thread")
        sweeps_after_off = sweeper_tick_count["n"]

        now = clock.now()
        win2 = TimeWindow(start=now, end=now + timedelta(hours=1))
        ticket2 = services.instances.launch(
            ACME_CURATOR,
            LaunchRequest(scenario_id=scenario.id, window=win2),
        )
        services.instances.run_launch("acme", ticket2.instance.id, actor=ACME_CURATOR.id)
        clock.advance(delta=timedelta(hours=3))
        assert sweeper_tick_count["n"] == sweeps_after_off
        assert (
            services.reservations.get(ticket2.instance.reservation_id).state
            is ReservationState.HELD
        )

        # 3. 100 switches through the API: thread count at end equals thread count at start!
        baseline_thread_count = threading.active_count()
        for idx in range(100):
            enabled = idx % 2 == 0  # 50 ON + 50 OFF = 100 switches, ending OFF (same as baseline)
            r_h = client.put(
                f"{API}/settings/health_scheduler",
                headers=admin_hdrs,
                json={"value": enabled},
            )
            assert r_h.status_code == 200
            r_s = client.put(
                f"{API}/settings/instance_sweeper",
                headers=admin_hdrs,
                json={"value": enabled},
            )
            assert r_s.status_code == 200

        assert threading.active_count() == baseline_thread_count


# -------------- c2: live knowledge limits & in-progress upload completion


def test_changed_knowledge_limits_apply_to_next_upload_while_in_progress_upload_finishes(
    tmp_path: Path,
) -> None:
    app, clock = _make_app(
        tmp_path,
        extra_settings={
            "knowledge_max_video_bytes": 8192,
            "knowledge_max_attachment_bytes": 4096,
            "knowledge_max_document_bytes": 4096,
            "knowledge_max_presentation_bytes": 8192,
            "knowledge_tenant_quota_bytes": 65536,
            "knowledge_upload_ttl_seconds": 3600,
            "knowledge_max_uploads_per_tenant": 5,
        },
    )
    kc = app.state.services.knowledge

    with TestClient(app) as client:
        admin_hdrs = _admin_headers(client)
        blog = kc.create_draft(
            ACME_CURATOR,
            kind=KnowledgeKind.BLOG,
            metadata=EntryMetadata(
                title="Live Limits Blog",
                summary="Testing live limits",
                category="training",
            ),
        )
        eid = blog.entry.id

        # 1. Video limit: start 4096-byte video upload, then lower max_video_bytes to 2048
        video_payload = MP4_HEAD + b"\x00" * (4096 - len(MP4_HEAD))
        up_video = kc.begin_upload(
            ACME_CURATOR,
            eid,
            kind="video",
            name="demo.mp4",
            declared_type="video/mp4",
            size=len(video_payload),
        )
        kc.append_chunk(ACME_CURATOR, up_video.id, 0, video_payload[:2048])

        resp = client.put(
            f"{API}/settings/knowledge_max_video_bytes",
            headers=admin_hdrs,
            json={"value": 2048},
        )
        assert resp.status_code == 200 and resp.json()["pending_restart"] is False

        # Next 4096-byte video upload is rejected under the new 2048-byte limit
        with pytest.raises(UploadRejectedError) as err_vid:
            kc.begin_upload(
                ACME_CURATOR,
                eid,
                kind="video",
                name="too-big.mp4",
                declared_type="video/mp4",
                size=4096,
            )
        assert err_vid.value.code == "upload_too_large"

        # In-progress 4096-byte video upload finishes cleanly under the 8192 limit it started with!
        kc.append_chunk(ACME_CURATOR, up_video.id, 2048, video_payload[2048:])
        done_video = kc.complete_upload(ACME_CURATOR, up_video.id)
        assert done_video.size == 4096

        # 2. Attachment & Document limits: start 3000-byte uploads, lower limits to 1024
        pdf_payload = PDF_HEAD + b"%" * (3000 - len(PDF_HEAD))
        up_att = kc.begin_upload(
            ACME_CURATOR,
            eid,
            kind="attachment",
            name="handout.pdf",
            declared_type="application/pdf",
            size=len(pdf_payload),
        )
        up_doc = kc.begin_upload(
            ACME_CURATOR,
            eid,
            kind="document",
            name="guide.pdf",
            declared_type="application/pdf",
            size=len(pdf_payload),
        )

        for key in ("knowledge_max_attachment_bytes", "knowledge_max_document_bytes"):
            r = client.put(
                f"{API}/settings/{key}",
                headers=admin_hdrs,
                json={"value": 1024},
            )
            assert r.status_code == 200

        with pytest.raises(UploadRejectedError) as err_att:
            kc.begin_upload(
                ACME_CURATOR,
                eid,
                kind="attachment",
                name="next.pdf",
                declared_type="application/pdf",
                size=2000,
            )
        assert err_att.value.code == "upload_too_large"

        with pytest.raises(UploadRejectedError) as err_doc:
            kc.begin_upload(
                ACME_CURATOR,
                eid,
                kind="document",
                name="next-doc.pdf",
                declared_type="application/pdf",
                size=2000,
            )
        assert err_doc.value.code == "upload_too_large"

        kc.append_chunk(ACME_CURATOR, up_att.id, 0, pdf_payload)
        kc.append_chunk(ACME_CURATOR, up_doc.id, 0, pdf_payload)
        assert kc.complete_upload(ACME_CURATOR, up_att.id).size == 3000
        assert kc.complete_upload(ACME_CURATOR, up_doc.id).size == 3000

        # Raise attachment limit back to 8192 so subsequent attachment uploads can be declared
        assert (
            client.put(
                f"{API}/settings/knowledge_max_attachment_bytes",
                headers=admin_hdrs,
                json={"value": 8192},
            ).status_code
            == 200
        )

        # 3. Presentation limit: lowering knowledge_max_presentation_bytes rejects oversize deck
        assert (
            client.put(
                f"{API}/settings/knowledge_max_presentation_bytes",
                headers=admin_hdrs,
                json={"value": 2048},
            ).status_code
            == 200
        )
        with pytest.raises(UploadRejectedError) as err_pres:
            kc.begin_upload(
                ACME_CURATOR,
                eid,
                kind="document",
                name="deck.pptx",
                declared_type=OOXML_PPTX_TYPE,
                size=4096,
            )
        assert err_pres.value.code == "upload_too_large"

        # 4. Concurrent uploads cap, TTL, and tenant storage quota for in-progress vs next uploads
        small_pdf = PDF_HEAD + b"%" * (1500 - len(PDF_HEAD))
        up_long_ttl = kc.begin_upload(
            ACME_CURATOR,
            eid,
            kind="attachment",
            name="long-ttl.pdf",
            declared_type="application/pdf",
            size=len(small_pdf),
        )
        up_second_active = kc.begin_upload(
            ACME_CURATOR,
            eid,
            kind="attachment",
            name="second-active.pdf",
            declared_type="application/pdf",
            size=len(small_pdf),
        )

        # Lower max_uploads_per_tenant to 1 while 2 uploads are already in progress
        assert (
            client.put(
                f"{API}/settings/knowledge_max_uploads_per_tenant",
                headers=admin_hdrs,
                json={"value": 1},
            ).status_code
            == 200
        )
        with pytest.raises(UploadRejectedError) as err_cap:
            kc.begin_upload(
                ACME_CURATOR,
                eid,
                kind="attachment",
                name="third.pdf",
                declared_type="application/pdf",
                size=len(small_pdf),
            )
        assert err_cap.value.code == "too_many_uploads"

        # Lower upload_ttl_seconds to 60s and knowledge_tenant_quota_bytes below current usage
        assert (
            client.put(
                f"{API}/settings/knowledge_upload_ttl_seconds",
                headers=admin_hdrs,
                json={"value": 60},
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"{API}/settings/knowledge_tenant_quota_bytes",
                headers=admin_hdrs,
                json={"value": 2048},
            ).status_code
            == 200
        )

        # Advance FixedClock by 120s: > new 60s TTL, but < 3600s TTL that up_long_ttl started with!
        clock.advance(delta=timedelta(seconds=120))
        kc.append_chunk(ACME_CURATOR, up_long_ttl.id, 0, small_pdf)
        kc.append_chunk(ACME_CURATOR, up_second_active.id, 0, small_pdf)
        assert kc.complete_upload(ACME_CURATOR, up_long_ttl.id).size == len(small_pdf)
        assert kc.complete_upload(ACME_CURATOR, up_second_active.id).size == len(small_pdf)

        # Next upload sees both the lowered tenant_quota_bytes and the new 60s TTL!
        with pytest.raises(KnowledgeQuotaError):
            kc.begin_upload(
                ACME_CURATOR,
                eid,
                kind="attachment",
                name="over-quota.pdf",
                declared_type="application/pdf",
                size=len(small_pdf),
            )

        assert (
            client.put(
                f"{API}/settings/knowledge_tenant_quota_bytes",
                headers=admin_hdrs,
                json={"value": 100_000},
            ).status_code
            == 200
        )
        up_short_ttl = kc.begin_upload(
            ACME_CURATOR,
            eid,
            kind="attachment",
            name="short-ttl.pdf",
            declared_type="application/pdf",
            size=len(small_pdf),
        )
        clock.advance(delta=timedelta(seconds=61))
        with pytest.raises(EntryNotFoundError):
            kc.append_chunk(ACME_CURATOR, up_short_ttl.id, 0, small_pdf)


# ---------- c3: live tenant quotas, existing reservations & unlisted tenant


def test_changed_tenant_quota_applies_to_next_reservation_without_revoking_existing(
    tmp_path: Path,
) -> None:
    app, _clock = _make_app(tmp_path)
    reservations = app.state.services.reservations
    site_name = app.state.services.inventory.sites[0].name
    win = TimeWindow(
        start=DEFAULT_EPOCH + timedelta(hours=1),
        end=DEFAULT_EPOCH + timedelta(hours=3),
    )

    def _req(tenant: str, vcpu: int, key: str) -> ReservationRequest:
        return ReservationRequest(
            tenant=tenant,
            owner=f"user-{tenant}",
            site=site_name,
            window=win,
            compute=Capacity(vcpu=vcpu, memory_mb=1024, storage_gb=10),
            idempotency_key=key,
        )

    with TestClient(app) as client:
        admin_hdrs = _admin_headers(client)
        # Initially tenant_quotas is empty {} and default bundle has no tenant limits -> denied
        with pytest.raises(PolicyDeniedError) as init_err:
            reservations.reserve(_req("acme", 1, "a-0"), actor="user-acme")
        assert init_err.value.code == "quota_undefined"

        # Configure acme=6 vCPU live via API
        init_set = client.put(
            f"{API}/settings/tenant_quotas",
            headers=admin_hdrs,
            json={"value": {"acme": _full_quota(6)}},
        )
        assert init_set.status_code == 200 and init_set.json()["pending_restart"] is False

        # Unlisted tenant is denied (fail closed, invariant 1)
        with pytest.raises(PolicyDeniedError) as unlisted_err:
            reservations.reserve(_req("globex", 1, "g-1"), actor="user-globex")
        assert unlisted_err.value.code == "quota_undefined"

        # acme reserves 5 vCPU under initial 6 vCPU limit -> succeeds
        res1 = reservations.reserve(_req("acme", 5, "a-1"), actor="user-acme").record
        assert res1.state is ReservationState.HELD

        # Second overlapping 4 vCPU reservation exceeds 6 vCPU (5 + 4 > 6)
        with pytest.raises(PolicyDeniedError) as over_err:
            reservations.reserve(_req("acme", 4, "a-2-fail"), actor="user-acme")
        assert over_err.value.code == "quota_exceeded"

        # Raise acme's quota live to 12 vCPU -> next reservation succeeds immediately!
        raised = client.put(
            f"{API}/settings/tenant_quotas",
            headers=admin_hdrs,
            json={"value": {"acme": _full_quota(12)}},
        )
        assert raised.status_code == 200
        assert raised.json()["pending_restart"] is False

        res2 = reservations.reserve(_req("acme", 4, "a-2-ok"), actor="user-acme").record
        assert res2.state is ReservationState.HELD

        # Unlisted tenant globex is STILL denied
        with pytest.raises(PolicyDeniedError) as unlisted_err2:
            reservations.reserve(_req("globex", 1, "g-2"), actor="user-globex")
        assert unlisted_err2.value.code == "quota_undefined"

        # Lower acme's quota live to 2 vCPU (below the 9 vCPU already held by res1 + res2)
        lowered = client.put(
            f"{API}/settings/tenant_quotas",
            headers=admin_hdrs,
            json={"value": {"acme": _full_quota(2)}},
        )
        assert lowered.status_code == 200

        # Existing reservations res1 and res2 are NEVER revoked!
        assert reservations.get(res1.id).state is ReservationState.HELD
        assert reservations.get(res2.id).state is ReservationState.HELD

        # Next overlapping reservation (even 1 vCPU) is denied under the new 2 vCPU limit
        with pytest.raises(PolicyDeniedError) as lowered_err:
            reservations.reserve(_req("acme", 1, "a-3-denied"), actor="user-acme")
        assert lowered_err.value.code == "quota_exceeded"

        # Reset tenant_quotas to empty {}: default bundle defines no tenants -> denied,
        # while existing reservations remain held and intact
        deleted = client.delete(
            f"{API}/settings/tenant_quotas",
            headers=admin_hdrs,
        )
        assert deleted.status_code == 200 and deleted.json()["pending_restart"] is False
        with pytest.raises(PolicyDeniedError) as reset_err:
            reservations.reserve(_req("acme", 1, "a-4-undefined"), actor="user-acme")
        assert reset_err.value.code == "quota_undefined"
        assert reservations.get(res1.id).state is ReservationState.HELD
        assert reservations.get(res2.id).state is ReservationState.HELD


# ------ c4: restart-class items never apply live & stay in pending_restarts


def test_restart_class_items_keep_old_effective_value_and_are_listed_in_pending_restarts(
    tmp_path: Path,
) -> None:
    app, _clock = _make_app(tmp_path)

    with TestClient(app) as client:
        admin_hdrs = _admin_headers(client)
        # Lower max_request_bytes (RESTART) to 1024 bytes; boot-time effective limit is 2 MiB
        r_bytes = client.put(
            f"{API}/settings/max_request_bytes",
            headers=admin_hdrs,
            json={"value": 1024},
        )
        assert r_bytes.status_code == 200
        b_bytes = r_bytes.json()
        assert b_bytes["apply"] == "restart"
        assert b_bytes["effective_value"] == 2 * 1024 * 1024
        assert b_bytes["stored_value"] == 1024
        assert b_bytes["pending_value"] == 1024
        assert b_bytes["pending_restart"] is True

        # Also change job_workers (RESTART), probe_seed (RESTART), and health_period_seconds (LIVE)
        assert (
            client.put(
                f"{API}/settings/job_workers",
                headers=admin_hdrs,
                json={"value": 12},
            ).status_code
            == 200
        )
        assert (
            client.put(
                f"{API}/settings/probe_seed",
                headers=admin_hdrs,
                json={"value": 99},
            ).status_code
            == 200
        )
        live_resp = client.put(
            f"{API}/settings/health_period_seconds",
            headers=admin_hdrs,
            json={"value": 22.0},
        )
        assert live_resp.status_code == 200
        assert live_resp.json()["effective_value"] == 22.0
        assert live_resp.json()["pending_restart"] is False

        # Request > 1024 bytes still succeeds: max_request_bytes (RESTART) is NOT applied live!
        large_quotas = {f"tenant-{i:02d}": _full_quota(8) for i in range(25)}
        r_large = client.put(
            f"{API}/settings/tenant_quotas",
            headers=admin_hdrs,
            json={"value": large_quotas},
        )
        assert r_large.status_code == 200

        # GET /settings/status lists ONLY the three RESTART items in pending_restarts
        status = client.get(f"{API}/settings/status", headers=admin_hdrs).json()
        pending_by_key = {item["key"]: item for item in status["pending_restarts"]}
        assert set(pending_by_key) == {"max_request_bytes", "job_workers", "probe_seed"}
        assert pending_by_key["max_request_bytes"]["effective_value"] == 2 * 1024 * 1024
        assert pending_by_key["max_request_bytes"]["pending_value"] == 1024
        assert pending_by_key["job_workers"]["effective_value"] == 4
        assert pending_by_key["job_workers"]["pending_value"] == 12
        assert pending_by_key["probe_seed"]["effective_value"] == 11
        assert pending_by_key["probe_seed"]["pending_value"] == 99

        # Every live catalog item in GET /settings has pending_restart == False
        all_items = client.get(f"{API}/settings", headers=admin_hdrs, params={"limit": 100}).json()[
            "items"
        ]
        live_catalog_keys = {e.key for e in CATALOG_ENTRIES if e.apply is SettingApply.LIVE}
        assert len(live_catalog_keys) == 17
        for item in all_items:
            if item["key"] in live_catalog_keys:
                assert item["pending_restart"] is False, item["key"]


# ----------------------- c5: static verification of zero sleep calls in tests


def test_platform_settings_tests_contain_no_sleep_calls() -> None:
    suite_dir = Path(__file__).resolve().parent
    offenders: list[str] = []
    for path in sorted(suite_dir.glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "sleep":
                    if isinstance(func.value, ast.Name) and func.value.id in ("time", "asyncio"):
                        offenders.append(f"{path.name}:{node.lineno}")
                elif isinstance(func, ast.Name) and func.id == "sleep":
                    for imp in ast.walk(tree):
                        if isinstance(imp, ast.ImportFrom) and any(
                            alias.name == "sleep" for alias in imp.names
                        ):
                            offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == []
