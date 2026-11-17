"""Errors, clocks, ID factories, loaders, immutable containers, and the secret guard."""

from __future__ import annotations

import copy
import pickle
import random
import threading
from datetime import UTC, datetime, timedelta

import pydantic
import pytest

from cyberrange.domain import (
    DEFAULT_EPOCH,
    MAX_SAFE_INTEGER,
    Clock,
    ConflictError,
    CyberRangeError,
    DomainModel,
    DomainValidationError,
    FixedClock,
    FrozenDict,
    FrozenMap,
    IdempotencyConflictError,
    IdFactory,
    IdPrefix,
    ImmutableError,
    InvalidTransitionError,
    InvariantViolationError,
    JsonData,
    NotFoundError,
    PolicyDeniedError,
    RandomIdFactory,
    RunId,
    SecretRef,
    SequentialIdFactory,
    SystemClock,
    UnauthenticatedError,
    UtcDatetime,
    find_forbidden_content,
    freeze,
    id_prefix,
    is_command_key,
    is_entity_id,
    is_secret_key,
    is_secret_ref,
    load_json,
    load_yaml,
    looks_like_secret_value,
)

# --------------------------------------------------------------------------- errors


@pytest.mark.parametrize(
    "cls,code",
    [
        (CyberRangeError, "cyberrange_error"),
        (DomainValidationError, "validation_error"),
        (NotFoundError, "not_found"),
        (ConflictError, "conflict"),
        (IdempotencyConflictError, "idempotency_conflict"),
        (PolicyDeniedError, "policy_denied"),
        (UnauthenticatedError, "unauthenticated"),
        (InvalidTransitionError, "invalid_transition"),
        (InvariantViolationError, "invariant_violation"),
        (ImmutableError, "immutable"),
    ],
)
def test_error_default_codes(cls: type[CyberRangeError], code: str) -> None:
    err = cls("boom", details={"k": "v"})
    assert isinstance(err, CyberRangeError)
    assert err.code == code
    assert err.to_dict() == {"code": code, "message": "boom", "details": {"k": "v"}}


def test_error_code_override_and_validation() -> None:
    err = ConflictError("held", code="lock_conflict", details={"holder": "res_1"})
    assert err.code == "lock_conflict" and isinstance(err, ConflictError)
    assert str(err) == "held"
    with pytest.raises(ValueError):
        CyberRangeError("x", code="Not Snake")


def test_immutable_error_is_also_type_error() -> None:
    assert issubclass(ImmutableError, TypeError)
    assert issubclass(ImmutableError, InvariantViolationError)


# --------------------------------------------------------------------------- clocks


def test_fixed_clock_advances_only_when_told() -> None:
    clock = FixedClock()
    assert clock.now() == DEFAULT_EPOCH == clock.now()
    assert clock.advance(30) == DEFAULT_EPOCH + timedelta(seconds=30)
    clock.advance(delta=timedelta(minutes=1))
    assert clock.now() == DEFAULT_EPOCH + timedelta(seconds=90)
    with pytest.raises(DomainValidationError):
        clock.advance(-1)


def test_fixed_clock_sleep_is_recorded_and_set_allows_drift() -> None:
    clock = FixedClock(datetime(2026, 3, 1, tzinfo=UTC))
    clock.sleep(1.5)
    clock.sleep(3)
    assert clock.sleeps == (1.5, 3.0)
    assert clock.now() == datetime(2026, 3, 1, 0, 0, 4, 500000, tzinfo=UTC)
    clock.set(datetime(2026, 2, 1, tzinfo=UTC))
    assert clock.now() == datetime(2026, 2, 1, tzinfo=UTC)
    with pytest.raises(DomainValidationError):
        clock.sleep(-1)


def test_clocks_reject_naive_and_are_utc() -> None:
    with pytest.raises(DomainValidationError):
        FixedClock(datetime(2026, 1, 1))
    now = SystemClock().now()
    assert now.tzinfo is UTC
    assert isinstance(SystemClock(), Clock) and isinstance(FixedClock(), Clock)


# --------------------------------------------------------------------------- ids


def test_sequential_ids_are_per_prefix_and_reproducible() -> None:
    a, b = SequentialIdFactory(), SequentialIdFactory()
    seq_a = [a.new_id(IdPrefix.RUN), a.new_id(IdPrefix.RUN), a.new_id(IdPrefix.RESERVATION)]
    seq_b = [b.new_id("run"), b.new_id("run"), b.new_id("res")]
    assert seq_a == seq_b == ["run_000001", "run_000002", "res_000001"]
    assert isinstance(a, IdFactory)


def test_sequential_ids_are_thread_safe() -> None:
    factory = SequentialIdFactory()
    out: list[str] = []
    lock = threading.Lock()

    def work() -> None:
        for _ in range(200):
            value = factory.new_id(IdPrefix.AUDIT_EVENT)
            with lock:
                out.append(value)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(out)) == 1600


def test_random_ids() -> None:
    factory = RandomIdFactory()
    values = {factory.new_id(IdPrefix.RUN) for _ in range(100)}
    assert len(values) == 100 and all(is_entity_id(v, "run") for v in values)
    seeded = [RandomIdFactory(random.Random(7)).new_id("run") for _ in range(2)]
    assert seeded[0] == seeded[1]
    assert isinstance(factory, IdFactory)


@pytest.mark.parametrize("prefix", ["", "R", "toolongprefix", "a1", "x"])
def test_bad_prefixes_rejected(prefix: str) -> None:
    with pytest.raises(DomainValidationError):
        SequentialIdFactory().new_id(prefix)
    with pytest.raises(DomainValidationError):
        RandomIdFactory().new_id(prefix)


def test_id_helpers() -> None:
    assert id_prefix("run_000001") == "run"
    assert is_entity_id("res_abc") and not is_entity_id("res_abc", "run")
    assert not is_entity_id("res-abc") and not is_entity_id("res_")
    with pytest.raises(DomainValidationError):
        id_prefix("nope")
    assert len({p.value for p in IdPrefix}) == len(IdPrefix)


class HasRunId(DomainModel):
    run_id: RunId
    at: UtcDatetime


def test_prefixed_id_and_utc_types() -> None:
    ok = HasRunId(run_id="run_1", at=datetime(2026, 1, 1, 2, tzinfo=UTC))
    assert ok.at.tzinfo is UTC
    with pytest.raises(pydantic.ValidationError):
        HasRunId(run_id="res_1", at=DEFAULT_EPOCH)
    with pytest.raises(pydantic.ValidationError):
        HasRunId(run_id="run_1", at=datetime(2026, 1, 1))  # naive


# --------------------------------------------------------------------------- loaders


def test_yaml_loader_rejects_duplicates_and_unsafe_tags() -> None:
    assert load_yaml("a: 1\nb: [x, y]\n") == {"a": 1, "b": ["x", "y"]}
    with pytest.raises(DomainValidationError) as info:
        load_yaml("a: 1\na: 2\n")
    assert info.value.code == "yaml_duplicate_key"
    with pytest.raises(DomainValidationError):
        load_yaml("!!python/object/apply:os.system ['true']")
    with pytest.raises(DomainValidationError) as info:
        load_yaml("a: [1,\n")
    assert info.value.code == "yaml_syntax"


def test_json_loader_rejects_duplicates_and_non_finite() -> None:
    assert load_json('{"a": [1, 2]}') == {"a": [1, 2]}
    for text, code in [
        ('{"a": 1, "a": 2}', "json_duplicate_key"),
        ('{"a": NaN}', "json_non_finite"),
        ("{", "json_syntax"),
    ]:
        with pytest.raises(DomainValidationError) as info:
            load_json(text)
        assert info.value.code == code


class Box(DomainModel):
    count: int
    data: FrozenMap[str, JsonData] = {}  # noqa: RUF012


def test_parse_translates_pydantic_errors_without_echoing_input() -> None:
    with pytest.raises(DomainValidationError) as info:
        Box.parse({"count": "s3cr3t-value", "unknown": 1})
    err = info.value
    assert err.code == "validation_error"
    assert {e["loc"] for e in err.details["errors"]} == {"count", "unknown"}
    assert "s3cr3t-value" not in str(err.to_dict())


def test_from_yaml_and_json_round_trip() -> None:
    box = Box(count=1, data={"a": [1, {"b": None}]})
    assert Box.from_yaml(box.to_yaml()) == box
    assert Box.from_json(box.to_json()) == box
    assert box.evolve(count=2).count == 2
    with pytest.raises(DomainValidationError):
        box.evolve(count="x")


# --------------------------------------------------------------------------- immutability


def test_frozen_dict_blocks_every_mutator() -> None:
    fd = FrozenDict({"a": 1})
    mutators = [
        lambda: fd.__setitem__("b", 2),
        lambda: fd.__delitem__("a"),
        lambda: fd.update({"b": 2}),
        lambda: fd.pop("a"),
        lambda: fd.popitem(),
        lambda: fd.clear(),
        lambda: fd.setdefault("b", 2),
    ]
    for mutate in mutators:
        with pytest.raises(ImmutableError):
            mutate()
    with pytest.raises(ImmutableError):
        fd |= {"b": 2}
    assert fd == {"a": 1} and isinstance(fd, dict)


def test_frozen_dict_copy_and_pickle() -> None:
    fd = freeze({"a": [1, {"b": 2}]})
    assert fd == {"a": (1, {"b": 2})}
    assert copy.copy(fd) is fd
    assert copy.deepcopy(fd) == fd and isinstance(copy.deepcopy(fd), FrozenDict)
    assert pickle.loads(pickle.dumps(fd)) == fd


def test_model_mapping_fields_are_deeply_frozen() -> None:
    box = Box(count=1, data={"a": {"b": [1]}})
    with pytest.raises(pydantic.ValidationError):
        box.count = 2  # type: ignore[misc]
    with pytest.raises(ImmutableError):
        box.data["x"] = 1  # type: ignore[index]
    with pytest.raises(ImmutableError):
        box.data["a"]["c"] = 1  # type: ignore[index]
    assert isinstance(box.data["a"]["b"], tuple)
    assert copy.deepcopy(box) == box and pickle.loads(pickle.dumps(box)) == box


# --------------------------------------------------------------------------- secrets


def test_secret_ref() -> None:
    ref = SecretRef(ref="secret://tenant-a/vpn/wg-key")
    assert str(ref) == "secret://tenant-a/vpn/wg-key"
    assert is_secret_ref(ref) and is_secret_ref("secret://x") and not is_secret_ref("hunter2")
    for bad in ["hunter2", "secret://", "secret://UPPER", "vault:x"]:
        with pytest.raises(pydantic.ValidationError):
            SecretRef(ref=bad)


@pytest.mark.parametrize(
    "key",
    [
        "password",
        "db_password",
        "adminPassword",
        "api_key",
        "apiKey",
        "AUTH_TOKEN",
        "wg_psk",
        "private_key",
        "PrivateKey",
        "client_secret",
        "credentials",
    ],
)
def test_secret_keys_detected(key: str) -> None:
    assert is_secret_key(key)


@pytest.mark.parametrize("key", ["listen_port", "keyboard", "monkey", "idempotency_key", "name"])
def test_ordinary_keys_not_flagged(key: str) -> None:
    assert not is_secret_key(key) and not is_command_key(key)


@pytest.mark.parametrize("key", ["command", "startup_script", "user_data", "cloudInit", "exec"])
def test_command_keys_detected(key: str) -> None:
    assert is_command_key(key)


def test_secret_values_detected() -> None:
    assert looks_like_secret_value("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA")
    assert looks_like_secret_value("yAnz5TF+lXXJte14tji3zlMNq+hd2rYUIgJBgB3fBmk=")
    assert not looks_like_secret_value("sha256:" + "a" * 64)
    assert not looks_like_secret_value("hello world")


def test_find_forbidden_content_reports_all_paths_in_order() -> None:
    data = {
        "z": {"password": "x"},
        "a": [{"cmd": "rm"}],
        "ok_ref": {"password": "secret://tenant/a"},
        "null_ok": {"token": None},
        "pem": "-----BEGIN RSA PRIVATE KEY-----",
    }
    assert find_forbidden_content(data) == [
        ("provider_command_forbidden", "a[0].cmd"),
        ("secret_value_forbidden", "pem"),
        ("secret_requires_ref", "z.password"),
    ]


# Values below are obvious fakes; they only exercise the pattern matching.
@pytest.mark.parametrize(
    "data,code",
    [
        # credential-named keys
        ({"pass": "x"}, "secret_requires_ref"),
        ({"pw": "x"}, "secret_requires_ref"),
        ({"admin_pw": "x"}, "secret_requires_ref"),
        ({"ssh_key": "x"}, "secret_requires_ref"),
        ({"sshKey": "x"}, "secret_requires_ref"),
        ({"wg_private": "x"}, "secret_requires_ref"),
        ({"community": "public"}, "secret_requires_ref"),
        ({"snmp_community": "public"}, "secret_requires_ref"),
        ({"connection_string": "x"}, "secret_requires_ref"),
        ({"dsn": "x"}, "secret_requires_ref"),
        ({"enable": "x"}, "secret_requires_ref"),
        ({"password": 123456}, "secret_requires_ref"),  # numbers only under measure keys
        ({"token_count": "3"}, "secret_requires_ref"),  # ... and only as numbers
        ({"credentials": {"user": "a"}}, "secret_requires_ref"),
        # credential-bearing values
        ({"endpoint": "https://admin:fake-pass@vc.local/sdk"}, "secret_value_forbidden"),
        ({"db": "Server=db1;User Id=sa;Password=fake"}, "secret_value_forbidden"),
        ({"url": "https://h/?token=abcdef"}, "secret_value_forbidden"),
        ({"cfg": "hostname r1\nenable secret 0 fake"}, "secret_value_forbidden"),
        ({"cfg": "username admin password 0 fake"}, "secret_value_forbidden"),
        ({"cfg": "snmp-server community fake RO"}, "secret_value_forbidden"),
        ({"id": "AKIA" + "ABCDEFGHIJKLMNOP"}, "secret_value_forbidden"),
        ({"t": "ghp_" + "a" * 36}, "secret_value_forbidden"),
        ({"j": "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.c2ln"}, "secret_value_forbidden"),
        ({"list": ["ok", "https://u:p@h"]}, "secret_value_forbidden"),
        (
            {"v": "https://administrator@vsphere.local:Secret1@vc.local/sdk"},
            "secret_value_forbidden",
        ),
        ({"v": "https://admin:pw@vc"}, "secret_value_forbidden"),
        ({"v": "postgres://u:p@db/x"}, "secret_value_forbidden"),
        ({"admin_pass": "x"}, "secret_requires_ref"),
        ({"session_cookie": "x"}, "secret_requires_ref"),
        ({"password_policy": 123456}, "secret_requires_ref"),
        ({"startup_shell": "x"}, "provider_command_forbidden"),
        ({"exec": "x"}, "provider_command_forbidden"),
        ({"hooks": ["x"]}, "provider_command_forbidden"),
        ({"provisioner_script": "x"}, "provider_command_forbidden"),
        ({"ssh_key": {"ref": "not-a-ref"}}, "secret_requires_ref"),
        # command-carrying keys
        ({"entrypoint": "/bin/x"}, "provider_command_forbidden"),
        ({"post_install": "x"}, "provider_command_forbidden"),
        ({"startup_script": "x"}, "provider_command_forbidden"),
        ({"playbook": "site.yml"}, "provider_command_forbidden"),
        ({"powershell": "x"}, "provider_command_forbidden"),
        ({"bash": "x"}, "provider_command_forbidden"),
        ({"run": "x"}, "provider_command_forbidden"),
        ({"guest_ops": "x"}, "provider_command_forbidden"),
        ({"commands": ["a", "b"]}, "provider_command_forbidden"),
        ({"cmd": {"argv": "x"}}, "provider_command_forbidden"),
    ],
)
def test_guard_rejects_common_credential_and_command_shapes(data: dict, code: str) -> None:
    problems = find_forbidden_content(data)
    assert problems and problems[0][0] == code, problems


@pytest.mark.parametrize(
    "data",
    [
        {"credentials_revoked": True},
        {"password_changed": False},
        {"token": None},
        {"token_count": 3},
        {"password_max_age_days": 90},
        {"commands_executed": 2},
        {"exec_time_ms": 5.5},
        {"run_id": "run_000001"},
        {"steps_total": 4},
        {"public_key": "fake-public-key"},
        {"idempotency_key": "req-1"},
        {"private_subnet": "10.0.0.0/24"},
        {"enable_ssh": True},
        {"keyboard": "us"},
        {"operation": "configure"},
        {"password": "secret://tenant-a/db/admin"},
        {"endpoint": "https://vc.local/sdk"},
        {"endpoint": "https://user@vc.local/sdk"},  # userinfo without a password
        {"note": "rotate the password weekly"},
        {"hash": "sha256:" + "a" * 64},
        # round 2: URLs without a password
        {"v": "https://user@host/x"},
        {"v": "ssh://git@github.com/x"},
        {"v": "http://[::1]:8080/x"},
        {"v": "https://host:443/a@b"},
        {"v": "https://x.com/?a=b:c@d"},
        # round 2: vocabulary later tasks need
        {"pass_rate": 0.95},
        {"pass_threshold": 0.9},
        {"pass_through": "enabled"},
        {"pass_criteria": "all"},
        {"token_bucket_rate": 100},
        {"community_name": "lab"},
        {"cookie_name": "sid"},
        {"session_cookie_name": "sid"},
        {"dsn_timeout": 5},
        {"password_policy": "strong"},
        {"password_index": 2},
        {"pw_len": 12},
        {"key": "node-1"},
        {"keys": ["node-1", "node-2"]},
        {"exec_mode": "parallel"},
        {"bash_version": "5.1"},
        {"shell_prompt": "$"},
        {"provisioner": "mock"},
        {"provisioner_name": "mock"},
        {"hooks": []},
        {"commands": {}},
        {"ssh_key": {"ref": "secret://tenant-a/ssh/key"}},
    ],
)
def test_guard_accepts_harmless_values(data: dict) -> None:
    assert find_forbidden_content(data) == []


def test_free_form_ints_are_javascript_safe() -> None:
    """Ints beyond +/-(2**53 - 1) would change value (and hash) in the TypeScript designer."""
    ok = Box(count=1, data={"n": MAX_SAFE_INTEGER, "m": -MAX_SAFE_INTEGER})
    assert ok.data["n"] == 2**53 - 1
    for bad in (2**53, -(2**53), 2**64):
        with pytest.raises(DomainValidationError):
            Box.parse({"count": 1, "data": {"n": bad}})
        with pytest.raises(DomainValidationError):
            Box.parse({"count": 1, "data": {"nested": [bad]}})


@pytest.mark.parametrize(
    "value",
    ["administrator@vsphere.local:Secret1@vc.lab", "svc@corp:pw@10.0.0.5"],
)
def test_schemeless_sso_login_is_secret(value: str) -> None:
    assert looks_like_secret_value(value)
    assert find_forbidden_content({"endpoint": value})


@pytest.mark.parametrize(
    "value",
    [
        "git@github.com:org/repo.git",
        "alice@example.com",
        "user@host:22",
        "ssh://git@github.com/x",
        "a@b.c:d",
    ],
)
def test_schemeless_lookalikes_are_not_secret(value: str) -> None:
    assert not looks_like_secret_value(value)
