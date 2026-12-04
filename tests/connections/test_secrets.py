"""T46 acceptance 6: env and file stores resolve; a failure names the reference, not a value."""

from __future__ import annotations

from pathlib import Path

import pytest

from cyberrange.connections import (
    ChainSecretStore,
    EnvSecretStore,
    FileSecretStore,
    InMemorySecretStore,
    SecretUnresolvedError,
    operator_secret_store,
    secret_variable,
)
from cyberrange.domain import SecretRef

REF = SecretRef.parse({"ref": "secret://tenants/acme/vc1"})
VAR = "CR_SECRET_TENANTS_ACME_VC1_PASSWORD"
VAR_V2 = "CR_SECRET_TENANTS_ACME_VC1_V2_PASSWORD"


def test_the_convention_matches_the_existing_one() -> None:
    assert secret_variable(REF) == VAR
    assert secret_variable(REF, 1) == VAR
    assert secret_variable(REF, 2) == VAR_V2


def test_env_store_resolves_each_version() -> None:
    store = EnvSecretStore({VAR: "v1-value", VAR_V2: "v2-value"})
    assert store.resolve(REF) == "v1-value"
    assert store.resolve(REF, 2) == "v2-value"


def test_env_store_reads_the_process_environment_at_call_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = EnvSecretStore()
    with pytest.raises(SecretUnresolvedError):
        store.resolve(REF)
    monkeypatch.setenv(VAR, "late")
    assert store.resolve(REF) == "late"


def test_file_store_resolves_and_strips_the_trailing_newline(tmp_path: Path) -> None:
    (tmp_path / VAR).write_text("from-file\n")
    (tmp_path / VAR_V2).write_text("second\r\n")
    store = FileSecretStore(tmp_path)
    assert store.resolve(REF) == "from-file"
    assert store.resolve(REF, 2) == "second"


@pytest.mark.parametrize("make", ["missing", "empty", "directory", "binary", "huge"])
def test_a_missing_or_unreadable_secret_is_a_structured_error(tmp_path: Path, make: str) -> None:
    path = tmp_path / VAR
    if make == "empty":
        path.write_text("")
    elif make == "directory":
        path.mkdir()
    elif make == "binary":
        path.write_bytes(b"\xff\xfe\x00\x80")
    elif make == "huge":
        path.write_bytes(b"x" * (70 * 1024))
    with pytest.raises(SecretUnresolvedError) as caught:
        FileSecretStore(tmp_path).resolve(REF)
    err = caught.value
    assert err.code == "secret_unresolved"
    assert err.details["ref"] == str(REF) and err.details["tried"] == [VAR]
    assert str(REF) in str(err) and "x" * 20 not in str(err)


def test_env_error_names_the_reference_and_variable_never_a_value() -> None:
    with pytest.raises(SecretUnresolvedError) as caught:
        EnvSecretStore({"OTHER": "hunter2-other"}).resolve(REF)
    assert caught.value.details["ref"] == str(REF)
    assert "hunter2" not in str(caught.value.to_dict())


def test_chain_takes_the_first_store_that_has_it_and_names_everything_tried(
    tmp_path: Path,
) -> None:
    (tmp_path / VAR).write_text("from-file")
    chain = ChainSecretStore(EnvSecretStore({}), FileSecretStore(tmp_path))
    assert chain.resolve(REF) == "from-file"
    first = ChainSecretStore(EnvSecretStore({VAR: "env"}), FileSecretStore(tmp_path))
    assert first.resolve(REF) == "env"
    with pytest.raises(SecretUnresolvedError) as caught:
        chain.resolve(REF, 3)
    assert caught.value.details["tried"] == ["CR_SECRET_TENANTS_ACME_VC1_V3_PASSWORD"]


def test_a_chain_needs_a_store() -> None:
    with pytest.raises(ValueError):
        ChainSecretStore()


def test_in_memory_store() -> None:
    store = InMemorySecretStore()
    with pytest.raises(SecretUnresolvedError):
        store.resolve(REF)
    store.put(str(REF), "m", 2)
    assert store.resolve(REF, 2) == "m"


def test_operator_store_adds_the_secret_directory(tmp_path: Path) -> None:
    (tmp_path / VAR).write_text("mounted")
    assert operator_secret_store({"CR_SECRET_DIR": str(tmp_path)}).resolve(REF) == "mounted"
    with pytest.raises(SecretUnresolvedError):
        operator_secret_store({}).resolve(REF)
