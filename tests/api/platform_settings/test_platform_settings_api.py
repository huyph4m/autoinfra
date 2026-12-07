"""HTTP API tests for /api/v1/settings (T70 criteria 1-9)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import Settings, create_app
from cyberrange.domain import DEFAULT_EPOCH, FixedClock, SequentialIdFactory
from cyberrange.identity import IdentityConfig, ScryptParams
from cyberrange.platform_settings import SETTINGS_CATALOG

from ..core.harness import API, ROOT_LOGIN, USER_PASSWORD, Person
from ..core.test_list_conventions import check_contract

FAST_IDENTITY = IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1))
BOOT_MARKER = "ApiBootstrapMarker#Secret8821!"
CONN_MARKER = "ApiConnectionMarker#Secret7734!"


def _sign_in(client: TestClient, login: str, password: str, tenant: str = "acme") -> Person:
    resp = client.post(
        f"{API}/auth/sign-in",
        json={"login": login, "password": password, "delivery": "bearer"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return Person(login=login, id=body["user"]["id"], token=body["token"], tenant=tenant)


def _build_session_app(
    tmp_path: Path,
    *,
    extra_env: dict[str, str] | None = None,
    ids: SequentialIdFactory | None = None,
) -> tuple[TestClient, Person, dict[str, str]]:
    env = {
        "CYBERRANGE_STORAGE": "sqlite",
        "CYBERRANGE_DATA_DIR": str(tmp_path),
        "CYBERRANGE_JOB_EXECUTOR": "inline",
        "CYBERRANGE_BOOTSTRAP_ADMIN_LOGIN": ROOT_LOGIN,
        "CYBERRANGE_BOOTSTRAP_ADMIN_TENANT": "acme",
        "CYBERRANGE_BOOTSTRAP_ADMIN_PASSWORD_REF": "secret://bootstrap/platform-admin",
        "CR_SECRET_BOOTSTRAP_PLATFORM_ADMIN_PASSWORD": BOOT_MARKER,
        "CR_SECRET_TENANTS_ACME_VC_PASSWORD": CONN_MARKER,
        **(extra_env or {}),
    }
    base = Settings.from_env(env).model_copy(update={"identity_config": FAST_IDENTITY})
    base.with_env_provenance(Settings.from_env(env).env_variables_by_field)
    app = create_app(
        base,
        clock=FixedClock(DEFAULT_EPOCH),
        ids=ids or SequentialIdFactory(),
        environ=env,
    )
    client = TestClient(app)
    root = _sign_in(client, ROOT_LOGIN, BOOT_MARKER)
    return client, root, env


def test_settings_list_follows_list_conventions_and_groups_by_page(tmp_path: Path) -> None:
    client, root, _ = _build_session_app(tmp_path)

    class _SessionCaller:
        def get(self, path: str, who: Person, params: dict[str, Any] | None = None) -> Any:
            return client.get(f"{API}{path}", headers=who.headers(), params=params)

    with client:
        caller = _SessionCaller()
        body = check_contract(caller, root, "/settings", searchable=True)  # type: ignore[arg-type]
        assert body["total"] == len(SETTINGS_CATALOG) == 41
        assert body["pages"]
        grouped_keys = [item["key"] for page in body["pages"] for item in page["items"]]
        assert set(grouped_keys) == set(SETTINGS_CATALOG.keys())

        # Exact filters narrow results cleanly
        live_only = caller.get("/settings", root, params={"apply": "live"}).json()
        assert live_only["total"] > 0
        assert all(i["apply"] == "live" for i in live_only["items"])

        sched_only = caller.get("/settings", root, params={"page": "Schedulers"}).json()
        assert {i["key"] for i in sched_only["items"]} == {
            "health_scheduler",
            "health_period_seconds",
            "instance_sweeper",
            "instance_sweeper_period_seconds",
        }


def test_settings_api_put_get_delete_restart_status_cas_idempotency_and_audit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    shared_ids = SequentialIdFactory()
    client, root, _ = _build_session_app(
        tmp_path,
        extra_env={"CYBERRANGE_HEALTH_PERIOD_SECONDS": "12"},
        ids=shared_ids,
    )
    with client:
        # Initial read shows environment source for health_period_seconds
        before = client.get(f"{API}/settings/health_period_seconds", headers=root.headers())
        assert before.status_code == 200
        assert before.json()["effective_value"] == 12.0
        assert before.json()["source"] == "environment"
        assert before.json()["revision"] == 0

        # Idempotent PUT with CAS revision=0
        put1 = client.put(
            f"{API}/settings/health_period_seconds",
            headers=root.headers(**{"Idempotency-Key": "put-hp-1"}),
            json={"value": 25.0, "revision": 0},
        )
        assert put1.status_code == 200, put1.text
        assert put1.headers["Idempotent-Replayed"] == "false"
        b1 = put1.json()
        assert b1["effective_value"] == 25.0  # SettingApply.LIVE applies immediately (T71)
        assert b1["source"] == "settings"
        assert b1["stored_value"] == 25.0
        assert b1["pending_value"] is None
        assert b1["pending_restart"] is False
        assert b1["revision"] == 1

        # Replay with same Idempotency-Key returns first response without conflict
        put_replay = client.put(
            f"{API}/settings/health_period_seconds",
            headers=root.headers(**{"Idempotency-Key": "put-hp-1"}),
            json={"value": 25.0, "revision": 0},
        )
        assert put_replay.status_code == 200
        assert put_replay.headers["Idempotent-Replayed"] == "true"
        assert put_replay.json()["revision"] == 1

        # Different payload with same Idempotency-Key -> 409 idempotency_conflict
        put_idem_clash = client.put(
            f"{API}/settings/health_period_seconds",
            headers=root.headers(**{"Idempotency-Key": "put-hp-1"}),
            json={"value": 30.0, "revision": 0},
        )
        assert put_idem_clash.status_code == 409
        assert put_idem_clash.json()["code"] == "idempotency_conflict"

        # Stale revision without idempotency key -> 409 revision_conflict
        put_stale = client.put(
            f"{API}/settings/health_period_seconds",
            headers=root.headers(),
            json={"value": 30.0, "revision": 0},
        )
        assert put_stale.status_code == 409
        assert put_stale.json()["code"] == "revision_conflict"

        # Restart-class setting stays pending restart while live setting does not (T71)
        put_restart = client.put(
            f"{API}/settings/job_workers",
            headers=root.headers(),
            json={"value": 8, "revision": 0},
        )
        assert put_restart.status_code == 200
        assert put_restart.json()["effective_value"] == 4
        assert put_restart.json()["pending_value"] == 8
        assert put_restart.json()["pending_restart"] is True

        # Status lists only restart-class items in pending_restarts
        st1 = client.get(f"{API}/settings/status", headers=root.headers()).json()
        assert [p["key"] for p in st1["pending_restarts"]] == ["job_workers"]

        # Read-only / deployment setting refuses write with setting_not_editable
        ro = client.put(
            f"{API}/settings/storage",
            headers=root.headers(),
            json={"value": "memory"},
        )
        assert ro.status_code == 422 and ro.json()["code"] == "setting_not_editable"

        esxi_ro = client.put(
            f"{API}/settings/esxi_sites",
            headers=root.headers(),
            json={"value": {}},
        )
        assert esxi_ro.status_code == 422 and esxi_ro.json()["code"] == "setting_not_editable"

    # Restart app: stored value 25.0 overrides CYBERRANGE_HEALTH_PERIOD_SECONDS=12
    caplog.clear()
    client2, root2, _ = _build_session_app(
        tmp_path,
        extra_env={"CYBERRANGE_HEALTH_PERIOD_SECONDS": "12"},
        ids=shared_ids,
    )
    with client2:
        after_restart = client2.get(
            f"{API}/settings/health_period_seconds", headers=root2.headers()
        ).json()
        assert after_restart["effective_value"] == 25.0
        assert after_restart["source"] == "settings"
        assert after_restart["pending_restart"] is False

        # Create a connection carrying a secret:// ref and inspect GET /settings/status
        created_conn = client2.post(
            f"{API}/connections",
            headers=root2.headers(),
            json={
                "name": "acme-vcenter",
                "connection_type": "vcenter",
                "scope": "tenant",
                "endpoint": "vc.acme.internal:443",
                "settings": {"username": "svc-vcenter"},
                "credential_ref": "secret://tenants/acme/vc",
            },
        )
        assert created_conn.status_code == 201, created_conn.text

        status_resp = client2.get(f"{API}/settings/status", headers=root2.headers())
        assert status_resp.status_code == 200
        status = status_resp.json()
        assert status["overridden_env_vars"] == [
            {
                "key": "health_period_seconds",
                "variable": "CYBERRANGE_HEALTH_PERIOD_SECONDS",
                "environment_value": 12.0,
                "effective_value": 25.0,
            }
        ]
        assert status["bootstrap"]["configured"] is True
        assert status["bootstrap"]["login"] == ROOT_LOGIN
        assert status["bootstrap"]["password_ref"] == "secret://bootstrap/platform-admin"
        assert status["bootstrap"]["password_ref_resolved"] is True
        assert status["bootstrap"]["platform_admin_exists"] is True

        refs = {r["ref"]: r for r in status["secret_references"]}
        assert refs["secret://bootstrap/platform-admin"]["resolved"] is True
        assert refs["secret://tenants/acme/vc"]["resolved"] is True

        # Reset DELETE /settings/health_period_seconds (live) restores env value immediately
        deleted = client2.delete(
            f"{API}/settings/health_period_seconds",
            headers=root2.headers(),
            params={"revision": 1},
        )
        assert deleted.status_code == 200
        assert deleted.json()["has_stored_value"] is False
        assert deleted.json()["effective_value"] == 12.0
        assert deleted.json()["source"] == "environment"
        assert deleted.json()["pending_restart"] is False
        assert deleted.json()["pending_value"] is None

        # Reset DELETE /settings/job_workers (restart) waits for next restart
        deleted_restart = client2.delete(
            f"{API}/settings/job_workers",
            headers=root2.headers(),
            params={"revision": 1},
        )
        assert deleted_restart.status_code == 200
        assert deleted_restart.json()["effective_value"] == 8
        assert deleted_restart.json()["pending_restart"] is True
        assert deleted_restart.json()["pending_value"] == 4

        # Audit check & marker secret scan across every response, audit record and log line
        audit_resp = client2.get(f"{API}/audit", headers=root2.headers(), params={"limit": 500})
        assert audit_resp.status_code == 200
        setting_events = [
            i["event"]
            for i in audit_resp.json()["items"]
            if i["event"]["action"] in ("settings.update", "settings.reset")
        ]
        assert {e["action"] for e in setting_events} == {"settings.update", "settings.reset"}

        full_dump = (
            client2.get(f"{API}/settings", headers=root2.headers()).text
            + status_resp.text
            + deleted.text
            + audit_resp.text
            + "\n".join(r.getMessage() for r in caplog.records)
        )
        assert BOOT_MARKER not in full_dump
        assert CONN_MARKER not in full_dump


def test_rbac_session_flow_with_real_rbac_role_source(tmp_path: Path) -> None:
    client, root, _ = _build_session_app(tmp_path)
    with client:
        # settings.manage is rejected in a custom role
        bad = client.post(
            f"{API}/rbac/roles",
            headers=root.headers(),
            json={"id": "acme.cannot_manage", "permissions": ["settings.manage"]},
        )
        assert bad.status_code == 422 and bad.json()["code"] == "restricted_permission"

        # settings.view is allowed in a custom role
        made_role = client.post(
            f"{API}/rbac/roles",
            headers=root.headers(),
            json={"id": "acme.settings_viewer", "permissions": ["settings.view"]},
        )
        assert made_role.status_code == 201, made_role.text

        inv = client.post(
            f"{API}/users",
            headers=root.headers(),
            json={"login": "dana", "display_name": "Dana", "tenants": ["acme"]},
        )
        assert inv.status_code == 201
        dana_id = inv.json()["user"]["id"]
        token = inv.json()["invitation"]["token"]
        assert (
            client.post(
                f"{API}/auth/accept-invitation",
                json={"token": token, "password": USER_PASSWORD},
            ).status_code
            == 200
        )
        dana = _sign_in(client, "dana", USER_PASSWORD)

        # Assign viewer role first: lacks settings.view -> 403 policy_denied and audited
        assert (
            client.post(
                f"{API}/rbac/assignments",
                headers=root.headers(),
                json={"user_id": dana_id, "role": "viewer"},
            ).status_code
            == 201
        )
        denied_read = client.get(f"{API}/settings", headers=dana.headers())
        assert denied_read.status_code == 403 and denied_read.json()["code"] == "policy_denied"

        # Assign custom role with settings.view
        assert (
            client.post(
                f"{API}/rbac/assignments",
                headers=root.headers(),
                json={"user_id": dana_id, "role": "acme.settings_viewer"},
            ).status_code
            == 201
        )
        ok_read = client.get(f"{API}/settings", headers=dana.headers())
        assert ok_read.status_code == 200
        assert all(i["can_edit"] is False for i in ok_read.json()["items"])

        # Write and reset remain 403 and audited
        denied_write = client.put(
            f"{API}/settings/job_workers",
            headers=dana.headers(),
            json={"value": 8},
        )
        assert denied_write.status_code == 403 and denied_write.json()["code"] == "policy_denied"
        denied_reset = client.delete(
            f"{API}/settings/job_workers",
            headers=dana.headers(),
        )
        assert denied_reset.status_code == 403 and denied_reset.json()["code"] == "policy_denied"
