"""Credential resolution and redaction (supports AC8: no credential value ever leaks)."""

from __future__ import annotations

import pytest

from cyberrange.domain import SecretRef
from cyberrange.providers.esxi.credentials import (
    CredentialResolutionError,
    env_var_names,
    resolve_vcenter_credentials,
)

REF = SecretRef(ref="secret://sites/lab-east/vcenter-service-account")
# An obviously fake value: it must never surface anywhere.
FAKE_PASSWORD = "NOT-A-REAL-PASSWORD-123"


def test_env_var_names_are_deterministic() -> None:
    user_var, pass_var = env_var_names(REF)
    assert user_var == "CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_USERNAME"
    assert pass_var == "CR_SECRET_SITES_LAB_EAST_VCENTER_SERVICE_ACCOUNT_PASSWORD"


def test_resolve_reads_the_environment() -> None:
    user_var, pass_var = env_var_names(REF)
    creds = resolve_vcenter_credentials(REF, {user_var: "svc-cyberrange", pass_var: FAKE_PASSWORD})
    assert creds.username == "svc-cyberrange"
    assert creds.password == FAKE_PASSWORD


def test_repr_and_str_redact_the_password() -> None:
    user_var, pass_var = env_var_names(REF)
    creds = resolve_vcenter_credentials(REF, {user_var: "svc", pass_var: FAKE_PASSWORD})
    assert FAKE_PASSWORD not in repr(creds)
    assert FAKE_PASSWORD not in str(creds)
    assert "***" in repr(creds)


def test_missing_credentials_fail_closed_naming_the_variable_not_a_value() -> None:
    user_var, pass_var = env_var_names(REF)
    with pytest.raises(CredentialResolutionError) as exc:
        resolve_vcenter_credentials(REF, {user_var: "svc"})  # password missing
    assert exc.value.code == "credential_unresolved"
    assert pass_var in exc.value.details["expected_env"]
    assert FAKE_PASSWORD not in str(exc.value.details)
