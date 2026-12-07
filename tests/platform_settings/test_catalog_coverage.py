"""T70 acceptance 1: complete bidirectional coverage between Settings, Settings.from_env,
amendment A4.2 (both tables) and SETTINGS_CATALOG."""

from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from cyberrange.api.settings import Settings
from cyberrange.domain import SettingApply
from cyberrange.identity import IdentityConfig
from cyberrange.platform_settings import (
    ALLOW_EDIT_ESXI_SITES,
    CATALOG_ENTRIES,
    SETTINGS_CATALOG,
    CatalogEntry,
    SettingBounds,
    SettingValueType,
    extract_entry_value,
)


def _env_variables_read_by_from_env() -> set[str]:
    source = textwrap.dedent(inspect.getsource(Settings.from_env))
    tree = ast.parse(source)
    fn = tree.body[0]
    assert isinstance(fn, ast.FunctionDef)
    # Skip docstring expression so shorthand prose never masks real code string literals.
    body_nodes = (
        fn.body[1:]
        if (
            fn.body
            and isinstance(fn.body[0], ast.Expr)
            and isinstance(fn.body[0].value, ast.Constant)
        )
        else fn.body
    )
    found: set[str] = set()
    for stmt in body_nodes:
        for node in ast.walk(stmt):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.startswith("CYBERRANGE_")
                and node.value.replace("_", "").isalnum()
                and node.value.isupper()
            ):
                found.add(node.value)
    return found


def test_every_settings_field_and_env_var_is_in_catalog_and_vice_versa() -> None:
    settings_fields = set(Settings.model_fields.keys())
    catalog_fields = {e.settings_field for e in CATALOG_ENTRIES if e.settings_field is not None}
    # Every Settings field has a catalog entry, and no catalog entry names a missing field.
    assert catalog_fields == settings_fields

    # The only catalog entry without a Settings field is the A4.2 secret_values status row.
    fieldless = [e.key for e in CATALOG_ENTRIES if e.settings_field is None]
    assert fieldless == ["secret_values"]

    # The five identity_config.* catalog entries partition IdentityConfig fields completely.
    ic_entries = [e for e in CATALOG_ENTRIES if e.settings_field == "identity_config"]
    assert len(ic_entries) == 5
    covered_subfields = [sub for e in ic_entries for sub in e.sub_fields]
    assert len(covered_subfields) == len(set(covered_subfields))
    assert set(covered_subfields) == set(IdentityConfig.model_fields.keys())

    # Every CYBERRANGE_* variable read by Settings.from_env is declared in the catalog,
    # and every CYBERRANGE_* variable in the catalog is read by Settings.from_env.
    from_env_vars = _env_variables_read_by_from_env()
    catalog_cyberrange_vars = {
        var for e in CATALOG_ENTRIES for var in e.source_variables if var.startswith("CYBERRANGE_")
    }
    assert catalog_cyberrange_vars == from_env_vars


def test_drift_detector_fails_on_unmapped_field_or_unknown_catalog_field() -> None:
    """Prove the bidirectional guard catches both a missing field and a bogus catalog field."""
    settings_fields = set(Settings.model_fields.keys())
    bogus = CatalogEntry(
        key="nonexistent_field",
        settings_field="nonexistent_field",
        section="PLATFORM CONFIGURATION",
        page="Advanced",
        page_id="advanced",
        label="Bogus",
        description="Bogus",
        value_type=SettingValueType.INTEGER,
        bounds=SettingBounds(summary="any"),
        default=1,
        apply=SettingApply.RESTART,
        editable=True,
    )
    extended_fields = {
        e.settings_field for e in (*CATALOG_ENTRIES, bogus) if e.settings_field is not None
    }
    assert extended_fields - settings_fields == {"nonexistent_field"}
    shrunk_fields = {
        e.settings_field
        for e in CATALOG_ENTRIES
        if e.settings_field is not None and e.key != "probe_seed"
    }
    assert settings_fields - shrunk_fields == {"probe_seed"}


# Exact specification of every item of Table 1 and Table 2 in Amendment A4.2:
# (key, page, apply, editable, sensitive)
EXPECTED_A4_2_ITEMS: tuple[tuple[str, str, SettingApply, bool, bool], ...] = (
    # Table 1: existing section 2.5 configuration items
    ("storage", "Storage & data", SettingApply.DEPLOYMENT, False, False),
    ("data_dir", "Storage & data", SettingApply.DEPLOYMENT, False, False),
    ("knowledge_dir", "Knowledge ▸ Storage & limits", SettingApply.DEPLOYMENT, False, False),
    ("job_executor", "API & jobs", SettingApply.RESTART, True, False),
    ("job_workers", "API & jobs", SettingApply.RESTART, True, False),
    ("max_request_bytes", "API & jobs", SettingApply.RESTART, True, False),
    ("health_scheduler", "Schedulers", SettingApply.LIVE, True, False),
    ("health_period_seconds", "Schedulers", SettingApply.LIVE, True, False),
    ("instance_sweeper", "Schedulers", SettingApply.LIVE, True, False),
    ("instance_sweeper_period_seconds", "Schedulers", SettingApply.LIVE, True, False),
    ("inventory_file", "Inventory sites", SettingApply.RESTART, True, False),
    ("esxi_sites", "Real vCenter opt-in", SettingApply.RESTART, False, False),
    ("access_client_pool", "VPN gateway", SettingApply.RESTART, True, False),
    ("access_gateway_endpoint", "VPN gateway", SettingApply.RESTART, True, False),
    ("access_gateway_public_key", "VPN gateway", SettingApply.RESTART, True, False),
    (
        "identity_config.password_policy",
        "Sign-in & session policy",
        SettingApply.RESTART,
        True,
        False,
    ),
    ("identity_config.lockout", "Sign-in & session policy", SettingApply.RESTART, True, False),
    ("identity_config.sessions", "Sign-in & session policy", SettingApply.RESTART, True, False),
    ("identity_config.tokens", "Sign-in & session policy", SettingApply.RESTART, True, False),
    ("identity_config.scrypt", "Sign-in & session policy", SettingApply.RESTART, False, False),
    ("tenant_quotas", "Tenant quotas", SettingApply.LIVE, True, False),
    (
        "knowledge_max_video_bytes",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    (
        "knowledge_max_attachment_bytes",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    (
        "knowledge_tenant_quota_bytes",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    (
        "knowledge_upload_ttl_seconds",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    (
        "knowledge_max_uploads_per_tenant",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    ("bootstrap_admin", "Bootstrap administrator", SettingApply.DEPLOYMENT, False, True),
    ("bootstrap_assignments", "Bootstrap administrator", SettingApply.DEPLOYMENT, False, False),
    ("signing_key_ref", "Run-manifest signing", SettingApply.RESTART, True, True),
    ("secret_values", "Secret references", SettingApply.DEPLOYMENT, False, True),
    ("audit_page_max", "Audit paging", SettingApply.RESTART, True, False),
    ("probe_seed", "Advanced", SettingApply.RESTART, True, False),
    ("identity", "Environment & restart status", SettingApply.DEPLOYMENT, False, False),
    # Table 2: Revision 3 additions
    ("virtualization_monitor", "Monitoring & polling", SettingApply.LIVE, True, False),
    ("virtualization_poll_seconds", "Monitoring & polling", SettingApply.LIVE, True, False),
    (
        "virtualization_poll_timeout_seconds",
        "Monitoring & polling",
        SettingApply.LIVE,
        True,
        False,
    ),
    ("virtualization_history_days", "Monitoring & polling", SettingApply.LIVE, True, False),
    ("virtualization_issue_thresholds", "Monitoring & polling", SettingApply.LIVE, True, False),
    (
        "knowledge_max_presentation_bytes",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    (
        "knowledge_max_document_bytes",
        "Knowledge ▸ Storage & limits",
        SettingApply.LIVE,
        True,
        False,
    ),
    ("secret_store_key_ref", "Credential store", SettingApply.DEPLOYMENT, False, True),
)


@pytest.mark.parametrize(
    "key,expected_page,expected_apply,expected_editable,expected_sensitive",
    EXPECTED_A4_2_ITEMS,
    ids=[row[0] for row in EXPECTED_A4_2_ITEMS],
)
def test_every_a4_2_item_matches_page_apply_class_editability_and_default(
    key: str,
    expected_page: str,
    expected_apply: SettingApply,
    expected_editable: bool,
    expected_sensitive: bool,
) -> None:
    assert ALLOW_EDIT_ESXI_SITES is False  # decision D20(b)
    entry = SETTINGS_CATALOG[key]
    assert entry.page == expected_page
    assert entry.apply is expected_apply
    assert entry.editable is expected_editable
    assert entry.sensitive is expected_sensitive
    assert entry.label.strip() and entry.description.strip() and entry.bounds.summary.strip()
    if not entry.editable:
        assert entry.read_only_reason and entry.read_only_reason.strip()
    if entry.settings_field is not None:
        defaults = Settings()
        assert extract_entry_value(defaults, entry) == entry.default


def test_catalog_contains_no_unlisted_entries() -> None:
    assert set(SETTINGS_CATALOG.keys()) == {row[0] for row in EXPECTED_A4_2_ITEMS}
