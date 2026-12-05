"""Knowledge center API suites run on the header-identity harness of ``tests/api/conftest.py``."""

from __future__ import annotations

from typing import Any

from cyberrange.api import Settings
from cyberrange.domain import Role

from ..conftest import (
    ADMIN,
    AUDITOR,
    AUTHOR,
    BIG_QUOTA,
    OTHER_ADMIN,
    OTHER_TENANT,
    OTHER_TRAINER,
    TENANT,
    TRAINER,
    Api,
    Env,
    Who,
    instantiate,
)

PEER = Who("peer-1", (Role.TEMPLATE_OWNER, Role.TRAINER))
"""Another author of the same tenant (can copy and launch what it may use)."""

MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + bytes(range(256)) * 8
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
HTML = b"<!doctype html><html><script>alert(1)</script></html>"

METADATA: dict[str, Any] = {
    "title": "Inline IPS demo",
    "summary": "An inline sensor between two segments.",
    "category": "detection",
    "tags": ["ips", "inline"],
    "products": ["acme-ips"],
    "difficulty": "beginner",
    "estimated_duration_minutes": 45,
    "estimated_resources": {"vcpu": 4, "memory_mb": 8192, "storage_gb": 40},
    "change_note": "first",
}
SCRIPT = "# Demo\n\nStep one: open the console.\n\n- check the link\n- run the test\n"


def settings(**over: Any) -> Settings:
    from cyberrange.identity import IdentityConfig, ScryptParams

    return Settings(
        identity_config=IdentityConfig(scrypt=ScryptParams(n=16, r=1, p=1)),
        tenant_quotas={TENANT: BIG_QUOTA, OTHER_TENANT: BIG_QUOTA},
        **over,
    )


def approved_scenario(api: Api, who: Who = AUTHOR, title: str = "Lab") -> dict[str, str]:
    """An approved scenario owned by ``who``."""
    document = instantiate(api, "inline-dut", who)
    made = api.post("/scenarios", who, {"title": title, "topology": document})
    assert made.status_code == 201, made.text
    sid = made.json()["id"]
    assert api.post(f"/scenarios/{sid}/submit", who, {}).status_code == 200
    approved = api.post(f"/scenarios/{sid}/approve", who, {})
    assert approved.status_code == 200, approved.text
    return {"id": sid, "revision": approved.json()["latest_approved_revision_id"]}


def publish(
    api: Api,
    scenario: dict[str, str] | None = None,
    who: Who = AUTHOR,
    *,
    audience: str = "tenant",
    right: str = "use",
    users: list[str] | None = None,
    script: str | None = SCRIPT,
    **meta: Any,
) -> dict[str, Any]:
    """Publish (approving a scenario first when none is given); returns the entry view."""
    scenario = scenario or approved_scenario(api, who)
    body = {
        **METADATA,
        **meta,
        "scenario_id": scenario["id"],
        "sharing": {"audience": audience, "right": right, "users": users or []},
    }
    if script is not None:
        body["script"] = script
    made = api.post("/knowledge/entries", who, body)
    assert made.status_code == 201, made.text
    return made.json()


def share(api: Api, entry_id: str, who: Who = AUTHOR, **sharing: Any) -> dict[str, Any]:
    changed = api.put(f"/knowledge/entries/{entry_id}/sharing", who, sharing)
    assert changed.status_code == 200, changed.text
    return changed.json()


def upload_file(
    api: Api,
    who: Who,
    entry_id: str,
    data: bytes,
    *,
    kind: str = "attachment",
    name: str = "file.pdf",
    declared: str = "application/pdf",
    chunk: int = 1024,
) -> Any:
    """Declare, send and complete an upload; returns the ``complete`` response (or the first
    refusal)."""
    begun = api.post(
        f"/knowledge/entries/{entry_id}/uploads",
        who,
        {"kind": kind, "name": name, "declared_type": declared, "size": len(data)},
    )
    if begun.status_code != 201:
        return begun
    upload_id = begun.json()["id"]
    for offset in range(0, len(data), chunk):
        sent = api.call(
            "PUT",
            f"/knowledge/uploads/{upload_id}",
            who,
            content=data[offset : offset + chunk],
            params={"offset": offset},
            headers={"Content-Type": "application/octet-stream"},
        )
        if sent.status_code != 200:
            return sent
    return api.post(f"/knowledge/uploads/{upload_id}/complete", who, {})


def expect_ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


__all__ = [
    "ADMIN",
    "AUDITOR",
    "AUTHOR",
    "OTHER_ADMIN",
    "OTHER_TRAINER",
    "PEER",
    "TRAINER",
    "Api",
    "Env",
    "Who",
    "approved_scenario",
    "expect_ok",
    "publish",
    "settings",
    "share",
    "upload_file",
]
