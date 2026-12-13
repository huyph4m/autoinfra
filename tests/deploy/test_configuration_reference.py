"""T58 criterion 1: the configuration reference is generated from the catalog and complete."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import ModuleType

from cyberrange.api import settings as settings_module
from cyberrange.api.settings import Settings
from cyberrange.platform_settings import SETTINGS_CATALOG

from .conftest import DEPLOY, OPERATIONS, ROOT

_REFERENCE = OPERATIONS / "configuration.md"
_SECRET_MARKERS = ("BEGIN PRIVATE KEY", "BEGIN RSA PRIVATE KEY", "BEGIN OPENSSH PRIVATE KEY")


def test_the_checked_in_reference_is_exactly_the_generated_one(render_module: ModuleType) -> None:
    assert _REFERENCE.read_text(encoding="utf-8") == render_module.render(), (
        "docs/operations/configuration.md is stale: run python deploy/render_configuration.py"
    )
    assert render_module.main(["--check"]) == 0


def test_every_settings_field_has_a_catalog_entry_and_appears_in_the_reference() -> None:
    text = _REFERENCE.read_text(encoding="utf-8")
    covered = {e.settings_field for e in SETTINGS_CATALOG.values() if e.settings_field}
    missing = set(Settings.model_fields) - covered
    assert not missing, f"Settings fields without a catalog entry: {sorted(missing)}"
    for entry in SETTINGS_CATALOG.values():
        assert f"`{entry.key}`" in text, entry.key


def test_every_environment_variable_read_by_settings_is_in_the_reference() -> None:
    text = _REFERENCE.read_text(encoding="utf-8")
    source = Path(settings_module.__file__).read_text(encoding="utf-8")
    read = set(re.findall(r"CYBERRANGE_[A-Z0-9_]*[A-Z0-9]\b", source))
    undocumented = {name for name in read if f"`{name}`" not in text}
    assert not undocumented, f"environment variables missing from the reference: {undocumented}"
    for entry in SETTINGS_CATALOG.values():
        for name in entry.source_variables:
            assert f"`{name}`" in text, name


def test_the_reference_states_precedence_apply_class_and_secret_reference_columns() -> None:
    text = _REFERENCE.read_text(encoding="utf-8")
    for needle in (
        "Default",
        "Environment or launcher",
        "Settings",
        "D19",
        "Takes `secret://` reference",
        "Deployment-only items",
        "live",
        "restart",
        "deployment",
    ):
        assert needle in text, needle
    for key in ("signing_key_ref", "secret_store_key_ref", "bootstrap_admin"):
        row = next(line for line in text.splitlines() if line.startswith(f"| `{key}`"))
        assert "| yes |" in row, key


def _strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [str(k), *_strings(v)]]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def test_no_default_contains_a_real_secret(render_module: ModuleType) -> None:
    for entry in SETTINGS_CATALOG.values():
        default = render_module._plain(entry.default)
        for text in _strings(default):
            assert not any(marker in text for marker in _SECRET_MARKERS), entry.key
        rendered = json.dumps(default)
        if entry.value_type.value == "secret_ref":
            assert default is None or str(default).startswith("secret://"), entry.key
        if entry.sensitive:
            # sensitive items default to nothing or to a reference, never to a value
            assert default is None or "secret://" in rendered, entry.key
        assert "password" not in rendered.lower().replace("password_policy", ""), entry.key
    text = _REFERENCE.read_text(encoding="utf-8")
    assert not re.search(r"CR_SECRET_[A-Z0-9_<>]+=\S", text)
    assert not any(marker in text for marker in _SECRET_MARKERS)


def test_the_operations_docs_cover_deployment_backup_and_approver_recovery() -> None:
    backup = (OPERATIONS / "backup-restore.md").read_text(encoding="utf-8")
    for needle in ("Approver recovery", "bootstrap_assignments".upper(), "D17", "restart"):
        assert needle.lower() in backup.lower(), needle
    deployment = (OPERATIONS / "deployment.md").read_text(encoding="utf-8")
    for needle in ("read_only", "10001", "entrypoint.py", "CYBERRANGE_IDENTITY", "sign in"):
        assert needle.lower() in deployment.lower(), needle
    assert (DEPLOY / "render_configuration.py").is_file()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "CYBERRANGE_IDENTITY=test_headers" not in readme
    assert "docs/operations/configuration.md" in readme
