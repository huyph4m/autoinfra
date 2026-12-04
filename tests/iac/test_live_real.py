"""OPT-IN smoke tests of the real engines (decision D7(d)).

Skipped unless ``CYBERRANGE_LIVE_IAC=1``.

They are the only tests that run a real IaC binary. CI sets none of the variables, so they never run
there. See ``docs/runbooks/iac.md`` for the whole configuration:

    export CYBERRANGE_LIVE_IAC=1
    export CYBERRANGE_IAC_OPENTOFU_BIN=/opt/engines/tofu          # absolute path, 1.8.x
    export CYBERRANGE_IAC_CONNECTIONS=con_live                   # IDs live runs may use
    export CYBERRANGE_IAC_WORKDIR_ROOT=/var/lib/cyberrange/iac/work
    export CYBERRANGE_IAC_STATE_DIR=/var/lib/cyberrange/iac/state
    python -m pytest tests/iac/test_live_real.py -m live_iac -rs -v

* ``test_configured_binaries_match_their_pins`` only asks each binary for its version.
* ``test_node_definition_roundtrip`` provisions and destroys the package the owner names in
  ``CYBERRANGE_IAC_LIVE_PACKAGE`` (a directory with ``manifest.yaml`` and ``iac/``) on the
  connection ``CYBERRANGE_IAC_LIVE_CONNECTION`` (one of the allowed IDs), with
  ``CYBERRANGE_IAC_LIVE_ENDPOINT``, ``CYBERRANGE_IAC_LIVE_CONNECTION_TYPE`` (default ``vcenter``),
  ``CYBERRANGE_IAC_LIVE_USERNAME``, the credential read from the variable named by
  ``CYBERRANGE_IAC_LIVE_CREDENTIAL_VAR`` and JSON parameters in ``CYBERRANGE_IAC_LIVE_PARAMETERS``.
  A ``finally`` destroys from the recorded state and asserts that none is left.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cyberrange.adapters import ProbeTarget
from cyberrange.adapters.connection import ConnectionRef
from cyberrange.catalog import DefinitionPackage
from cyberrange.iac import (
    CancelToken,
    EngineRules,
    IacStatus,
    LiveEngineDisabledError,
    StateKey,
)
from cyberrange.iac.engine import EngineJob
from cyberrange.iac.live import LIVE_FLAG, LiveSettings, build_live_engines
from cyberrange.iac.model import IacOperation
from cyberrange.iac.testing import TENANT, make_env

pytestmark = [
    pytest.mark.live_iac,
    pytest.mark.skipif(
        os.environ.get(LIVE_FLAG) != "1",
        reason=f"live IaC tests are opt-in: set {LIVE_FLAG}=1 and see docs/runbooks/iac.md",
    ),
]


def settings_or_skip() -> LiveSettings:
    try:
        return LiveSettings.from_environment()
    except LiveEngineDisabledError as exc:
        pytest.skip(f"live configuration incomplete: {exc.message}")


def test_configured_binaries_match_their_pins(tmp_path: Path) -> None:
    settings = settings_or_skip()
    for name, engine in build_live_engines(settings).items():
        job = EngineJob(
            operation=IacOperation.APPLY,
            key=StateKey(TENANT, "res_000001", "probe"),
            idempotency_key="probe",
            engine=name,
            workdir=tmp_path,
            entry_point="iac/main",
            variables={},
            expected_outputs=(),
            state=None,
            timeout_seconds=60,
            on_line=lambda _line: None,
            cancel=CancelToken(),
        )
        engine._verify_binary(job)  # type: ignore[attr-defined]  # raises if not the pinned line


def test_node_definition_roundtrip(tmp_path: Path) -> None:
    settings = settings_or_skip()
    package_dir = os.environ.get("CYBERRANGE_IAC_LIVE_PACKAGE")
    connection_id = os.environ.get("CYBERRANGE_IAC_LIVE_CONNECTION")
    credential_var = os.environ.get("CYBERRANGE_IAC_LIVE_CREDENTIAL_VAR")
    endpoint = os.environ.get("CYBERRANGE_IAC_LIVE_ENDPOINT")
    if not (package_dir and connection_id and credential_var and endpoint):
        pytest.skip("name the package, connection, endpoint and credential variable (see header)")
    if connection_id not in settings.allowed_connections:
        pytest.skip("the connection is not in CYBERRANGE_IAC_CONNECTIONS")
    credential = os.environ.get(credential_var)
    if not credential:
        pytest.skip("the credential variable is empty")

    package = DefinitionPackage.from_directory(package_dir, rules=(EngineRules(),))
    env = make_env(
        workdir_root=settings.workdir_root,
        engines=build_live_engines(settings),
        live_gate=settings.gate,
        rules=(EngineRules(),),
    )
    from cyberrange.iac.testing import APPROVER, AUTHOR

    record = env.registry.register(AUTHOR, package.manifest, dict(package.files))
    env.registry.submit(AUTHOR, record.id)
    record = env.registry.approve(APPROVER, record.id)
    parameters = json.loads(os.environ.get("CYBERRANGE_IAC_LIVE_PARAMETERS", "{}"))
    binding = env.binding(record, "live-node", parameters=parameters)
    target = ProbeTarget(
        ref=ConnectionRef(
            connection_id=connection_id,
            connection_type=os.environ.get("CYBERRANGE_IAC_LIVE_CONNECTION_TYPE", "vcenter"),
        ),
        endpoint=endpoint,
        settings={"username": os.environ.get("CYBERRANGE_IAC_LIVE_USERNAME", "")},
        credential=lambda: credential,
    )
    key = StateKey(TENANT, "res_000001", "live-node")
    try:
        applied = env.runner.apply(
            env.request(binding, "live-apply", timeout_seconds=3600), connection=target
        )
        assert applied.status is IacStatus.SUCCEEDED, applied.error
        assert env.states.get(key) is not None
    finally:
        destroyed = env.runner.destroy(env.request(binding, "live-destroy"), connection=target)
        assert destroyed.ok, destroyed.error
        assert env.states.get(key) is None and env.states.keys(TENANT) == ()
        assert credential not in "\n".join(env.logs.lines())
