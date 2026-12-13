"""T58 criteria 3-4 (default gate): the Dockerfile and compose file enforce the hardening.

These run without a container runtime. The opt-in ``container`` suite proves the same on a
built, running image.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from .conftest import DEPLOY, OPERATIONS

DOCKERFILE = DEPLOY / "Dockerfile"
COMPOSE = DEPLOY / "compose.yml"
ENV_EXAMPLE = DEPLOY / ".env.example"
EXPECTED_VOLUMES = {
    "/var/lib/cyberrange",
    "/var/lib/cyberrange-knowledge",
    "/var/lib/cyberrange/iac-state",
}
_SECRET_NAME = re.compile(r"(PASSWORD|SECRET|TOKEN|PRIVATE|KEY)", re.IGNORECASE)


def _instructions() -> list[tuple[str, str]]:
    """Dockerfile instructions with continuation lines joined."""
    joined = DOCKERFILE.read_text(encoding="utf-8").replace("\\\n", " ")
    out = []
    for line in joined.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keyword, _, rest = line.partition(" ")
            out.append((keyword.upper(), rest.strip()))
    return out


def _compose() -> dict[str, Any]:
    loaded = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _service() -> dict[str, Any]:
    return _compose()["services"]["cyberrange"]


def _documented_variables() -> set[str]:
    text = (OPERATIONS / "configuration.md").read_text(encoding="utf-8")
    return set(re.findall(r"`((?:CYBERRANGE|CR_SECRET)_[A-Za-z0-9_<>]+)`", text))


def _is_documented(name: str, documented: set[str]) -> bool:
    if name in documented:
        return True
    # CR_SECRET_<REF>_PASSWORD, any reference
    return re.fullmatch(r"CR_SECRET_[A-Z0-9_]+_(USERNAME|PASSWORD|V\d+_PASSWORD)", name) is not None


def test_the_image_is_built_in_stages_with_a_frontend_bundle_and_python_runtime() -> None:
    froms = [rest for kw, rest in _instructions() if kw == "FROM"]
    assert len(froms) >= 2
    assert froms[0].lower().startswith("node:") and " as frontend" in froms[0].lower()
    assert froms[-1].lower().startswith("python:")
    assert not any(":latest" in f or ":" not in f.split()[0] for f in froms)  # pinned bases
    copies = [rest for kw, rest in _instructions() if kw == "COPY"]
    assert any(c.startswith("--from=frontend") for c in copies)


def test_the_runtime_stage_runs_as_a_non_root_numeric_user() -> None:
    instructions = _instructions()
    last_from = max(i for i, (kw, _) in enumerate(instructions) if kw == "FROM")
    users = [rest for kw, rest in instructions[last_from:] if kw == "USER"]
    assert users, "the runtime stage must set USER"
    uid, _, gid = users[-1].partition(":")
    assert uid.isdigit() and int(uid) != 0
    assert gid.isdigit() and int(gid) != 0
    # nothing after USER switches back to root
    after = instructions[[i for i, (kw, _) in enumerate(instructions) if kw == "USER"][-1] :]
    assert not any(kw == "USER" and rest.split(":")[0] in ("0", "root") for kw, rest in after)


def test_the_image_declares_exactly_the_writable_volumes() -> None:
    declared: set[str] = set()
    for kw, rest in _instructions():
        if kw == "VOLUME":
            declared |= set(yaml.safe_load(rest) if rest.startswith("[") else rest.split())
    assert declared == EXPECTED_VOLUMES
    assert any(kw == "HEALTHCHECK" for kw, _ in _instructions())


def test_the_dockerfile_bakes_in_no_secret() -> None:
    for kw, rest in _instructions():
        if kw in ("ENV", "ARG"):
            for pair in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=(\S*)", rest):
                name, value = pair
                if _SECRET_NAME.search(name) and name != "PIP_NO_CACHE_DIR":
                    assert value == "", f"{kw} {name} must not carry a value"
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "BEGIN PRIVATE KEY" not in text and "secret://" not in text


def test_compose_enforces_a_read_only_unprivileged_container() -> None:
    svc = _service()
    assert svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"] and not svc.get("cap_add")
    assert "no-new-privileges:true" in svc["security_opt"]
    uid, _, gid = str(svc["user"]).partition(":")
    assert uid.isdigit() and int(uid) != 0 and gid.isdigit() and int(gid) != 0
    assert not svc.get("privileged") and svc.get("network_mode") != "host"
    assert not svc.get("pid") and not svc.get("devices")
    assert svc["tmpfs"] == ["/tmp"]


def test_compose_mounts_only_the_declared_named_volumes() -> None:
    compose = _compose()
    mounts = _service()["volumes"]
    targets = set()
    for mount in mounts:
        source, target = str(mount).split(":")[:2]
        assert source in compose["volumes"], f"{source} must be a named volume, not a host path"
        targets.add(target)
    assert targets == EXPECTED_VOLUMES
    assert set(compose["volumes"]) == {m.split(":")[0] for m in mounts}


def test_compose_publishes_only_to_loopback() -> None:
    for port in _service()["ports"]:
        assert str(port).startswith("127.0.0.1:")


def test_compose_environment_uses_only_documented_variables_and_no_literal_secret() -> None:
    documented = _documented_variables()
    for name, value in _service()["environment"].items():
        assert _is_documented(name, documented), f"{name} is not in the configuration reference"
        if re.search(r"(PASSWORD|TOKEN)$", name) and not name.endswith("_REF"):
            assert str(value).startswith("${") and ":?" in str(value), (
                f"{name} must be a required interpolation, never a literal"
            )
    env = _service()["environment"]
    assert env["CYBERRANGE_STORAGE"] == "sqlite"
    assert "CYBERRANGE_IDENTITY" not in env
    assert env["CYBERRANGE_DATA_DIR"] in EXPECTED_VOLUMES
    assert env["CYBERRANGE_KNOWLEDGE_DIR"] in EXPECTED_VOLUMES


def test_the_env_template_documents_variables_and_ships_no_password() -> None:
    documented = _documented_variables()
    values: dict[str, str] = {}
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            values[name] = value
    assert values
    for name, value in values.items():
        assert _is_documented(name, documented), name
        if "PASSWORD" in name or _SECRET_NAME.search(name):
            assert value == "", f"{name} must ship empty"


@pytest.mark.parametrize("path", [DOCKERFILE, COMPOSE, ENV_EXAMPLE, DEPLOY / "backup.sh"])
def test_deploy_files_contain_no_private_key_material(path: Path) -> None:
    text = re.sub(r"secret://\S+", "", path.read_text(encoding="utf-8"))  # references are fine
    assert "PRIVATE KEY" not in text
    assert not re.search(r"(?i)(password|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9+/]{16,}", text)
