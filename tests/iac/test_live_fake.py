"""The live engines' plumbing, exercised against a test-only fake binary (never a real tool).

These tests run in the default gate: they start only ``fakes.SCRIPT`` from ``tmp_path`` (marked
``fake_binary``, which lifts the no-process guard of ``conftest.py``). They show that a live
engine runs the pinned binary in an isolated process, that the credential reaches the process
only through its environment, that nothing sensitive reaches a receipt, log, event or error, that
a time-out kills the process group and is compensated, and that every gate is checked before a
process starts.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from cyberrange.adapters import ProbeTarget
from cyberrange.adapters.connection import ConnectionRef
from cyberrange.iac import (
    DefinitionRefusedError,
    EngineUnavailableError,
    IacConnectionError,
    IacStatus,
    LiveGate,
    StateKey,
)
from cyberrange.iac.live import (
    AnsibleEngine,
    ComposeEngine,
    EngineBinary,
    LiveSettings,
    OpenTofuEngine,
    build_live_engines,
)
from cyberrange.iac.testing import MARKER, TENANT, IacEnv, make_env

from . import fakes

pytestmark = pytest.mark.fake_binary

TF = (
    'terraform {\n  required_providers {\n    vsphere = {\n      source = "hashicorp/vsphere"\n'
    '      version = "= 2.9.1"\n    }\n  }\n}\n'
)
OUTPUTS = ["console_reference", "credential_reference", "management_address"]
CONTEXT = {"names": {"node": "web"}, "addresses": [{"port": "eth0", "address": "10.0.0.5"}]}


def target(kind: str = "vcenter", connection_id: str = "con_000001") -> ProbeTarget:
    return ProbeTarget(
        ref=ConnectionRef(connection_id=connection_id, connection_type=kind),
        endpoint="vc.invalid",
        settings={"username": "svc-range"},
        credential=lambda: MARKER,
    )


def live_env(
    tmp_path: Path, kind: str = "opentofu", *, gate: bool = True, **control: Any
) -> tuple[IacEnv, Path]:
    binary = fakes.install(tmp_path / "bin", kind, **control)
    version_prefix = {"opentofu": "1.8.", "ansible": "2.17.", "compose": "v2."}[kind]
    engine = {
        "opentofu": lambda: OpenTofuEngine(EngineBinary(binary, version_prefix)),
        "ansible": lambda: AnsibleEngine(EngineBinary(binary, version_prefix)),
        "compose": lambda: ComposeEngine(EngineBinary(binary, version_prefix)),
    }[kind]()
    env = make_env(
        workdir_root=tmp_path / "work",
        engines={kind: engine},
        live_gate=LiveGate(frozenset({"con_000001"})) if gate else None,
    )
    return env, binary


def publish(env: IacEnv, kind: str = "opentofu", **kw: Any) -> Any:
    entry = {"opentofu": "iac/main.tf", "ansible": "iac/site.yaml", "compose": "iac/compose.yaml"}[
        kind
    ]
    body = {
        "opentofu": TF,
        "ansible": "- hosts: all\n  tasks: []\n",
        "compose": "services:\n  web:\n    image: nginx:1.27\n",
    }[kind].encode()
    files = {"iac/site.destroy.yaml": b"- hosts: all\n  tasks: []\n"} if kind == "ansible" else {}
    kw.setdefault("id", f"acme-{kind}")
    return env.publish(
        body=body,
        files=files,
        engine={"name": kind, "entry_point": entry, "outputs": OUTPUTS},
        **kw,
    )


def haystack(env: IacEnv, *receipts: Any) -> str:
    return "\n".join(
        [r.to_json() for r in receipts]
        + [e.to_json() for e in env.audit.events]
        + list(env.logs.lines())
        + [repr(env.states.keys(TENANT))]
        + [repr(env.runner.recorded(StateKey(TENANT, "res_000001", "web")))]
    )


def alive(pid: int) -> bool:
    """Running (a zombie that nobody reaped yet counts as dead)."""
    if Path("/proc").is_dir():
        try:
            status = Path(f"/proc/{pid}/stat").read_text()
        except OSError:
            return False
        return status.rsplit(")", 1)[1].split()[0] != "Z"
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def workdirs(env: IacEnv) -> list[Path]:
    root = env.workdir_root
    return sorted(root.iterdir()) if root and root.exists() else []


# ----------------------------------------------------------------------- OpenTofu


def test_opentofu_apply_and_destroy_in_an_isolated_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLATFORM_SECRET_TOKEN", "platform-token-not-for-workers")
    env, binary = live_env(tmp_path)
    binding = env.binding(publish(env), "web", context=CONTEXT)

    applied = env.runner.apply(env.request(binding, "a1"), connection=target())
    assert applied.status is IacStatus.SUCCEEDED, applied.error
    assert [(r.id, r.kind) for r in applied.existing] == [("vm-123", "vm")]
    assert applied.outputs["management_address"] == "10.0.0.5"
    assert workdirs(env) == []

    recorded = fakes.calls(binary)
    verbs = [c["argv"][1] for c in recorded]
    assert verbs[:2] == ["version", "init"] and "plan" in verbs and "apply" in verbs
    apply_call = next(c for c in recorded if c["argv"][1] == "apply")
    assert apply_call["argv"][2:] == ["-input=false", "-no-color", "cr.tfplan"]  # the saved plan
    # the credential reached the process through its environment ...
    assert apply_call["env"]["VSPHERE_PASSWORD"] == MARKER
    assert apply_call["env"]["TF_VAR_cr_credential"] == MARKER
    # ... and nowhere else: not argv, and nothing of the platform's environment came along
    assert all(MARKER not in " ".join(c["argv"]) for c in recorded)
    assert "PLATFORM_SECRET_TOKEN" not in apply_call["env"]
    allowed_env = {
        "PATH",
        "HOME",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "NO_COLOR",
        "CHECKPOINT_DISABLE",
        "TF_CLI_CONFIG_FILE",
        "TF_DATA_DIR",
        "TF_IN_AUTOMATION",
        "TF_INPUT",
        "CR_IAC_ENDPOINT",
        "CR_IAC_USERNAME",
        "CR_IAC_CREDENTIAL",
        "CR_IAC_TLS_VERIFY",
        "VSPHERE_SERVER",
        "VSPHERE_USER",
        "VSPHERE_PASSWORD",
        "VSPHERE_ALLOW_UNVERIFIED_SSL",
        "TF_VAR_cr_username",
        "TF_VAR_cr_credential",
    }
    if sys.platform == "darwin":
        # macOS CoreFoundation injects __CF_USER_TEXT_ENCODING into child Python
        # processes at C startup even when Popen passes a scrubbed environment.
        allowed_env.add("__CF_USER_TEXT_ENCODING")
    assert set(apply_call["env"]) <= allowed_env
    assert apply_call["env"]["VSPHERE_ALLOW_UNVERIFIED_SSL"] == "false"
    assert apply_call["cwd"].startswith(str(tmp_path / "work"))
    # the state is secret material kept in the store - it holds the marker - yet no output has it
    key = StateKey(TENANT, "res_000001", "web")
    state = env.states.get(key)
    assert state is not None and MARKER.encode() in state
    assert MARKER not in haystack(env, applied)
    assert any("[redacted]" in line for line in env.logs.lines())

    destroyed = env.runner.destroy(env.request(binding, "d1"), connection=target())
    assert destroyed.status is IacStatus.SUCCEEDED
    assert [r.id for r in destroyed.removed] == ["vm-123"]
    destroy_call = next(c for c in fakes.calls(binary) if c["argv"][1] == "destroy")
    assert destroy_call["state_present"] is True  # destroy ran from the restored state
    assert env.states.get(key) is None and env.states.keys(TENANT) == ()
    assert workdirs(env) == []
    assert MARKER not in haystack(env, applied, destroyed)


def test_failure_keeps_the_partial_state_and_never_quotes_engine_output(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, mode={"apply": "fail"})
    binding = env.binding(publish(env), "web", context=CONTEXT)
    receipt = env.runner.apply(env.request(binding, "a1"), connection=target())
    assert receipt.status is IacStatus.FAILED
    assert receipt.error is not None and receipt.error.code == "engine_error"
    assert receipt.error.message == "apply exited with status 1"
    assert [r.id for r in receipt.existing] == ["vm-123"]  # what the state says exists
    assert env.states.get(StateKey(TENANT, "res_000001", "web")) is not None
    assert MARKER not in haystack(env, receipt)
    assert workdirs(env) == []
    _ = binary


def test_timeout_kills_the_process_group_and_is_compensated(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, mode={"apply": "hang"})
    binding = env.binding(publish(env), "web", context=CONTEXT)
    receipt = env.runner.apply(env.request(binding, "a1", timeout_seconds=1), connection=target())
    assert receipt.status is IacStatus.TIMED_OUT
    assert receipt.error is not None and receipt.error.code == "engine_timeout"
    assert receipt.compensation == "destroyed" and receipt.existing == ()
    assert env.states.get(StateKey(TENANT, "res_000001", "web")) is None
    assert workdirs(env) == []
    for pid in map(int, (binary.parent / "pids.txt").read_text().split()):
        assert not alive(pid)  # the binary and the child it spawned are gone
    verbs = [c["argv"][1] for c in fakes.calls(binary)]
    assert "destroy" in verbs  # compensation ran the engine's own destroy
    assert MARKER not in haystack(env, receipt)


def test_a_wrong_version_line_is_refused_before_anything_runs(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, version="1.7.9")
    binding = env.binding(publish(env), "web", context=CONTEXT)
    receipt = env.runner.apply(env.request(binding, "a1"), connection=target())
    assert receipt.status is IacStatus.FAILED
    assert receipt.error is not None and receipt.error.code == "engine_binary_unpinned"
    assert [c["argv"][1] for c in fakes.calls(binary)] == ["version"]  # nothing else ran
    assert env.states.keys(TENANT) == ()


def test_a_binary_that_does_not_match_its_pinned_digest_is_refused(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path)
    engine = OpenTofuEngine(EngineBinary(binary, "1.8.", sha256="0" * 64))
    env.runner._engines["opentofu"] = engine
    binding = env.binding(publish(env), "web", context=CONTEXT)
    receipt = env.runner.apply(env.request(binding, "a1"), connection=target())
    assert receipt.error is not None and receipt.error.code == "engine_binary_unpinned"
    assert fakes.calls(binary) == []


def test_a_world_writable_binary_is_refused(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path)
    binary.chmod(0o777)
    binding = env.binding(publish(env), "web", context=CONTEXT)
    receipt = env.runner.apply(env.request(binding, "a1"), connection=target())
    assert receipt.error is not None and receipt.error.code == "engine_binary_unsafe"
    assert fakes.calls(binary) == []


def test_repeating_a_live_apply_with_the_same_key_runs_nothing_again(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path)
    request = env.request(env.binding(publish(env), "web", context=CONTEXT), "a1")
    first = env.runner.apply(request, connection=target())
    calls_after_first = len(fakes.calls(binary))
    assert env.runner.apply(request, connection=target()) == first
    assert len(fakes.calls(binary)) == calls_after_first


# ----------------------------------------------------------- gates before any process


def test_every_live_gate_is_checked_before_a_process_starts(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path)
    binding = env.binding(publish(env), "web", context=CONTEXT)

    with pytest.raises(IacConnectionError) as no_connection:
        env.runner.apply(env.request(binding, "k1"))
    assert no_connection.value.code == "connection_required"

    with pytest.raises(IacConnectionError) as not_listed:
        env.runner.apply(env.request(binding, "k2"), connection=target(connection_id="con_000009"))
    assert not_listed.value.code == "connection_not_enabled"

    with pytest.raises(IacConnectionError) as wrong_type:
        env.runner.apply(env.request(binding, "k3"), connection=target(kind="container_host"))
    assert wrong_type.value.code == "connection_type_not_allowed"

    draft = publish(env, approve_it=False, id="acme-draft")
    with pytest.raises(DefinitionRefusedError) as unapproved:
        env.runner.apply(
            env.request(env.binding(draft, "web2", context=CONTEXT), "k4"), connection=target()
        )
    assert unapproved.value.code == "definition_unapproved"

    assert fakes.calls(binary) == []  # no process was ever started
    assert env.states.keys(TENANT) == () and workdirs(env) == []


def test_a_live_engine_without_a_gate_is_unavailable(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, gate=False)
    binding = env.binding(publish(env), "web", context=CONTEXT)
    with pytest.raises(EngineUnavailableError) as exc:
        env.runner.apply(env.request(binding, "a1"), connection=target())
    assert exc.value.code == "live_engine_disabled"
    assert fakes.calls(binary) == []


# ----------------------------------------------------------------- ansible, compose


def test_ansible_engine_runs_the_playbook_and_a_destroy_playbook(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, "ansible")
    binding = env.binding(publish(env, "ansible"), "web", context=CONTEXT)
    conn = target("container_host")
    applied = env.runner.apply(env.request(binding, "a1"), connection=conn)
    assert applied.status is IacStatus.SUCCEEDED, applied.error
    assert applied.outputs["management_address"] == "10.0.0.5"
    assert [r.kind for r in applied.existing] == ["configuration"]
    run = next(c for c in fakes.calls(binary) if c["argv"][-1].endswith("site.yaml"))
    assert run["env"]["CR_IAC_CREDENTIAL"] == MARKER
    assert all(MARKER not in " ".join(c["argv"]) for c in fakes.calls(binary))
    destroyed = env.runner.destroy(env.request(binding, "d1"), connection=conn)
    assert destroyed.status is IacStatus.SUCCEEDED and env.states.keys(TENANT) == ()
    assert any(c["argv"][-1].endswith("site.destroy.yaml") for c in fakes.calls(binary))
    assert MARKER not in haystack(env, applied, destroyed)
    assert workdirs(env) == []


def test_ansible_failure_is_a_structured_receipt(tmp_path: Path) -> None:
    env, _binary = live_env(tmp_path, "ansible", mode={"apply": "fail"})
    binding = env.binding(publish(env, "ansible"), "web", context=CONTEXT)
    receipt = env.runner.apply(env.request(binding, "a1"), connection=target("container_host"))
    assert receipt.status is IacStatus.FAILED
    assert receipt.error is not None and receipt.error.message == "playbook exited with status 2"
    assert env.states.keys(TENANT) == ()  # nothing recorded for a run that changed nothing


def test_compose_destroy_uses_only_the_recorded_project(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, "compose")
    record = publish(env, "compose")
    conn = target("container_host")
    one = env.binding(record, "web", context=CONTEXT)
    env.runner.apply(env.request(one, "a1", instance="res_000001"), connection=conn)
    env.runner.apply(env.request(one, "a2", instance="res_000002"), connection=conn)
    stores = sorted(p.name for p in binary.parent.glob("compose-*.json"))
    assert len(stores) == 2  # one project per instance
    env.runner.destroy(env.request(one, "d1", instance="res_000001"), connection=conn)
    left = sorted(p.name for p in binary.parent.glob("compose-*.json"))
    assert len(left) == 1  # the other instance's project is untouched
    down = [c for c in fakes.calls(binary) if "down" in c["argv"]]
    assert len(down) >= 1
    project = down[0]["argv"][down[0]["argv"].index("-p") + 1]
    assert f"compose-{project}.json" not in left
    assert env.states.keys(TENANT) == (StateKey(TENANT, "res_000002", "web"),)
    assert down[0]["env"]["DOCKER_HOST"] == "tcp://vc.invalid"
    assert down[0]["env"]["DOCKER_TLS_VERIFY"] == "1"


# --------------------------------------------------------------------- settings


def test_build_live_engines_names_each_configured_engine(tmp_path: Path) -> None:
    settings = LiveSettings(
        binaries={
            "opentofu": EngineBinary(tmp_path / "tofu", "1.8."),
            "compose": EngineBinary(tmp_path / "docker", "v2."),
        },
        allowed_connections=frozenset({"con_000001"}),
        workdir_root=tmp_path / "w",
        state_dir=tmp_path / "s",
    )
    engines = build_live_engines(settings)
    assert sorted(engines) == ["compose", "opentofu"]
    assert all(e.live for e in engines.values())
    assert settings.gate.allowed_connections == frozenset({"con_000001"})


# ------------------------------------------------------------- T52 review carries (T57)


def _job(workdir: Path, state: bytes | None, entry: str = "iac/main.tf") -> Any:
    from cyberrange.iac.engine import CancelToken, EngineJob
    from cyberrange.iac.model import IacOperation

    return EngineJob(
        operation=IacOperation.APPLY,
        key=StateKey(TENANT, "res_000001", "web"),
        idempotency_key="k1",
        engine="opentofu",
        workdir=workdir,
        entry_point=entry,
        variables={},
        expected_outputs=(),
        state=state,
        timeout_seconds=5,
        on_line=lambda _line: None,
        cancel=CancelToken(),
    )


@pytest.mark.parametrize("recorded", [None, b'{"recorded": true}'])
def test_opentofu_prepare_never_keeps_a_state_file_already_in_the_workdir(
    tmp_path: Path, recorded: bytes | None
) -> None:
    (tmp_path / "iac").mkdir()
    (tmp_path / "iac" / "main.tf").write_text(TF)
    (tmp_path / "iac" / "terraform.tfstate").write_text('{"shipped": true}')
    (tmp_path / "iac" / "terraform.tfstate.backup").write_text('{"shipped": true}')
    engine = OpenTofuEngine(EngineBinary(tmp_path / "tofu", "1.8."))
    module, _env = engine._prepare(_job(tmp_path, recorded))
    statefile = module / "terraform.tfstate"
    if recorded is None:
        assert not statefile.exists()
    else:
        assert statefile.read_bytes() == recorded
    assert not (module / "terraform.tfstate.backup").exists()


def test_ansible_destroy_without_a_destroy_playbook_fails_closed(tmp_path: Path) -> None:
    env, binary = live_env(tmp_path, "ansible")
    record = env.publish(
        body=b"- hosts: all\n  tasks: []\n",
        files={},  # no site.destroy.yaml
        engine={"name": "ansible", "entry_point": "iac/site.yaml", "outputs": OUTPUTS},
        id="acme-ansible-nodestroy",
    )
    binding = env.binding(record, "web", context=CONTEXT)
    conn = target("container_host")
    applied = env.runner.apply(env.request(binding, "a1"), connection=conn)
    assert applied.status is IacStatus.SUCCEEDED, applied.error
    destroyed = env.runner.destroy(env.request(binding, "d1"), connection=conn)
    assert destroyed.status is not IacStatus.SUCCEEDED
    assert destroyed.removed == ()
    assert destroyed.error is not None and destroyed.error.code == "destroy_unsupported"
    assert env.states.get(StateKey(TENANT, "res_000001", "web")) is not None  # still recorded
    _ = binary
