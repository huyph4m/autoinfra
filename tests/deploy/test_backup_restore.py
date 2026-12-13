"""T58 criterion 5: backup then restore into a fresh installation reproduces the platform.

A SQLite deployment is populated through the real HTTP API (scenarios, a user, a Knowledge
Center entry with an uploaded asset, a stored setting), the platform is stopped, every
stateful directory is archived, the archive is unpacked into a brand-new installation
directory and a second app is started on it. Scenarios, node definitions, users, library
entries (and the asset bytes) must read back identical and the audit hash chain must verify.
"""

from __future__ import annotations

import tarfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from cyberrange.api import create_app
from cyberrange.api.settings import BootstrapAdminSettings, BootstrapAssignmentSettings, Settings
from cyberrange.identity import IdentityConfig, ScryptParams

API = "/api/v1"
ROOT_LOGIN = "root"
ROOT_PASSWORD = "Correct-Horse-9-Battery"
USER_PASSWORD = "Another-Strong-Pass-7"
ASSET = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n" + bytes(range(256)) * 64


def _settings(data_dir: Path, knowledge_dir: Path) -> Settings:
    return Settings(
        storage="sqlite",
        data_dir=data_dir,
        knowledge_dir=knowledge_dir,
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1)),
        bootstrap_assignments=(
            BootstrapAssignmentSettings(user=ROOT_LOGIN, role="template_owner", tenant="acme"),
        ),
        bootstrap_admin=BootstrapAdminSettings(
            login=ROOT_LOGIN, tenant="acme", password_ref="secret://bootstrap/admin"
        ),
    )


class Session:
    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}

    def call(self, method: str, path: str, **kw: Any) -> Any:
        headers = {**self.headers, **kw.pop("headers", {})}
        return self.client.request(method, f"{API}{path}", headers=headers, **kw)

    def ok(self, method: str, path: str, status: int = 200, **kw: Any) -> Any:
        response = self.call(method, path, **kw)
        assert response.status_code == status, f"{method} {path}: {response.text}"
        return response


def _sign_in(client: TestClient, login: str, password: str) -> Session:
    response = client.post(
        f"{API}/auth/sign-in", json={"login": login, "password": password, "delivery": "bearer"}
    )
    assert response.status_code == 200, response.text
    return Session(client, response.json()["token"])


@pytest.fixture(autouse=True)
def _bootstrap_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CR_SECRET_BOOTSTRAP_ADMIN_PASSWORD", ROOT_PASSWORD)


def _snapshot(session: Session) -> dict[str, Any]:
    """Everything the restore must reproduce, read through the API."""
    scenarios = session.ok("GET", "/scenarios").json()["items"]
    definitions = session.ok("GET", "/definitions").json()["items"]
    users = session.ok("GET", "/users").json()["items"]
    entries = session.ok("GET", "/knowledge/entries").json()["items"]
    detail = {e["id"]: session.ok("GET", f"/knowledge/entries/{e['id']}").json() for e in entries}
    setting = session.ok("GET", "/settings/job_workers").json()
    return {
        "scenarios": sorted((s["id"], s["title"], s["status"]) for s in scenarios),
        "definitions": sorted((d["id"], d["definition_id"], d["version"]) for d in definitions),
        "users": sorted((u["id"], u["login"], u["status"]) for u in users),
        "entries": detail,
        "setting": (setting["stored_value"], setting["revision"], setting["updated_by"]),
    }


def _archive(paths: dict[str, Path], target: Path) -> None:
    with tarfile.open(target, "w") as tar:
        for name, path in paths.items():
            tar.add(path, arcname=name)


def _unpack(archive: Path, destinations: dict[str, Path]) -> None:
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            top = member.name.split("/", 1)[0]
            rest = member.name[len(top) :].lstrip("/")
            dest = destinations[top] / rest
            assert destinations[top] in (dest, *dest.parents)  # no path escapes
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                dest.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                assert source is not None
                dest.write_bytes(source.read())


def test_backup_then_restore_into_a_fresh_installation_reproduces_the_platform(
    tmp_path: Path,
) -> None:
    old_data, old_knowledge = tmp_path / "old" / "data", tmp_path / "old" / "knowledge"
    with RunningApp(old_data, old_knowledge) as (client, services):
        root = _sign_in(client, ROOT_LOGIN, ROOT_PASSWORD)
        template = root.ok(
            "POST", "/catalog/templates/inline-dut/instantiate", json={"variables": {}}
        ).json()
        scenario = root.ok(
            "POST",
            "/scenarios",
            status=201,
            json={"title": "Lab", "topology": template["topology"]},
        ).json()
        root.ok("POST", f"/scenarios/{scenario['id']}/submit", json={})
        root.ok("POST", f"/scenarios/{scenario['id']}/approve", json={})
        invited = root.ok(
            "POST", "/users", status=201, json={"login": "nina", "display_name": "Nina"}
        ).json()
        client.post(
            f"{API}/auth/accept-invitation",
            json={"token": invited["invitation"]["token"], "password": USER_PASSWORD},
        ).raise_for_status()
        root.ok("PUT", "/settings/job_workers", json={"value": 7})
        entry = root.ok(
            "POST",
            "/knowledge/entries",
            status=201,
            json={
                "scenario_id": scenario["id"],
                "title": "Backup notes",
                "summary": "What a backup must hold.",
                "category": "detection",
                "tags": ["ops"],
                "products": [],
                "difficulty": "beginner",
                "estimated_duration_minutes": 5,
                "estimated_resources": {"vcpu": 1, "memory_mb": 512, "storage_gb": 1},
                "change_note": "first",
                "sharing": {"audience": "tenant", "right": "view", "users": []},
                "script": "# Backup notes\n\nA backup holds every stateful directory.\n",
            },
        ).json()
        upload = root.ok(
            "POST",
            f"/knowledge/entries/{entry['id']}/uploads",
            status=201,
            json={
                "kind": "attachment",
                "name": "guide.pdf",
                "declared_type": "application/pdf",
                "size": len(ASSET),
            },
        ).json()
        for offset in range(0, len(ASSET), 1024):
            root.ok(
                "PUT",
                f"/knowledge/uploads/{upload['id']}",
                params={"offset": offset},
                content=ASSET[offset : offset + 1024],
                headers={"Content-Type": "application/octet-stream"},
            )
        asset = root.ok(
            "POST", f"/knowledge/uploads/{upload['id']}/complete", status=201, json={}
        ).json()
        asset_id = asset["id"]
        before = _snapshot(root)
        assert any(s[1] == "Lab" for s in before["scenarios"]) and scenario["id"]
        assert len(before["definitions"]) >= 1 and len(before["users"]) == 2
        assert len(before["entries"]) == 1
        verified = services.audit.verify_chain()
        assert verified.ok and verified.checked > 0
        chain = (verified.checked, verified.head_hash)
    # the platform is stopped: archive every stateful directory together
    archive = tmp_path / "backup.tar"
    _archive({"data": old_data, "knowledge": old_knowledge}, archive)

    new_data, new_knowledge = tmp_path / "fresh" / "data", tmp_path / "fresh" / "knowledge"
    assert not new_data.exists()
    _unpack(archive, {"data": new_data, "knowledge": new_knowledge})
    with RunningApp(new_data, new_knowledge) as (client, services):
        root = _sign_in(client, ROOT_LOGIN, ROOT_PASSWORD)
        assert _snapshot(root) == before
        # a restart-class setting stored before the backup is now in force (D19: Settings wins)
        applied = root.ok("GET", "/settings/job_workers").json()
        assert (applied["effective_value"], applied["source"]) == (7, "settings")
        again = services.audit.verify_chain()
        assert again.ok
        # restore added only the start-up records of this process, never altered history
        assert again.checked >= chain[0]
        assert services.audit.verify_chain(expected_count=again.checked).ok
        nina = _sign_in(client, "nina", USER_PASSWORD)
        assert nina.ok("GET", "/auth/me").json()["user"]["login"] == "nina"
        downloaded = root.ok("GET", f"/knowledge/entries/{entry['id']}/assets/{asset_id}")
        assert downloaded.content == ASSET
    assert not (tmp_path / "old" / "data").samefile(new_data)


class RunningApp:
    """Start the app and shut it down cleanly (closing every SQLite file) on exit."""

    def __init__(self, data_dir: Path, knowledge_dir: Path) -> None:
        self._app = create_app(_settings(data_dir, knowledge_dir))
        self._client = TestClient(self._app, base_url="https://testserver")

    def __enter__(self) -> tuple[TestClient, Any]:
        self._client.__enter__()
        return self._client, self._app.state.services

    def __exit__(self, *exc: object) -> None:
        self._client.__exit__(*exc)  # type: ignore[arg-type]
        self._app.state.services.close()
