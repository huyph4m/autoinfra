"""Live IaC engines: OpenTofu 1.8, ansible-core 2.17 and Docker Compose v2 (decision D7(b)(d)).

**Opt-in only.** This is the IaC runner's second real-infrastructure exception (CLAUDE.md,
exception 2). Nothing in the default gates constructs these engines: building them needs
:class:`LiveSettings`, and :meth:`LiveSettings.from_environment` refuses unless the owner set
``CYBERRANGE_LIVE_IAC=1`` and named every binary, mirror and connection (see
``docs/runbooks/iac.md``). The runner additionally refuses a live engine without a
:class:`~cyberrange.iac.engine.LiveGate` and a connection on the gate's list, and only for an
approved definition whose files re-hash to the pinned digest.

Each engine runs the **pinned binary** (absolute path, SHA-256 digest, version prefix checked
on every run) as an isolated worker process (:mod:`cyberrange.iac.worker`). The credential of the
connection reaches the process through its environment (and, for OpenTofu, ``TF_VAR_*``);
argv holds only fixed words and paths in the private working directory. Engine state is read back
after every run - also after a failure or a time-out, so the partial state is kept - and handed
to the runner, which stores it per tenant, instance and node. Error messages never quote engine
output; the (redacted) output goes to the step log only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cyberrange.domain import DomainValidationError, canonical_hash, load_json
from cyberrange.iac.engine import (
    ConnectionInfo,
    EngineJob,
    EngineOutcome,
    EngineResource,
    IacEngine,
    LiveGate,
    PlannedChange,
)
from cyberrange.iac.errors import (
    EngineCancelled,
    EngineFailure,
    EngineTimeout,
    IacError,
    LiveEngineDisabledError,
)
from cyberrange.iac.worker import WorkerResult, run_worker, worker_environment

LIVE_FLAG = "CYBERRANGE_LIVE_IAC"
"""Set to ``1`` to allow live engines at all."""
ENV_BINARY = {
    "opentofu": "CYBERRANGE_IAC_OPENTOFU_BIN",
    "ansible": "CYBERRANGE_IAC_ANSIBLE_BIN",
    "compose": "CYBERRANGE_IAC_COMPOSE_BIN",
}
ENV_SHA256 = {
    "opentofu": "CYBERRANGE_IAC_OPENTOFU_SHA256",
    "ansible": "CYBERRANGE_IAC_ANSIBLE_SHA256",
    "compose": "CYBERRANGE_IAC_COMPOSE_SHA256",
}
ENV_MIRROR = "CYBERRANGE_IAC_PROVIDER_MIRROR"
ENV_CONNECTIONS = "CYBERRANGE_IAC_CONNECTIONS"
ENV_WORKDIR_ROOT = "CYBERRANGE_IAC_WORKDIR_ROOT"
ENV_STATE_DIR = "CYBERRANGE_IAC_STATE_DIR"

VERSION_PREFIX = {"opentofu": "1.8.", "ansible": "2.17.", "compose": "v2."}
"""The pinned major.minor line of each engine (decision D7(b))."""

_CONNECTION_ID = re.compile(r"^con_[A-Za-z0-9]{1,64}$")
_SAFE_PATH = "/usr/local/bin:/usr/bin:/bin"

_MAX_JSON_BYTES = 64 * 1024 * 1024


def _loads(text: str | bytes) -> Any:
    return load_json(text, max_bytes=_MAX_JSON_BYTES)


@dataclass(frozen=True)
class EngineBinary:
    """One pinned binary: absolute path, expected version line and optional SHA-256."""

    path: Path
    version_prefix: str
    sha256: str | None = None


@dataclass(frozen=True)
class LiveSettings:
    """The owner's explicit configuration of live runs."""

    binaries: Mapping[str, EngineBinary]
    allowed_connections: frozenset[str]
    workdir_root: Path
    state_dir: Path
    provider_mirror: Path | None = None

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None) -> LiveSettings:
        """Read the configuration from ``env`` (default: the process environment). Raises
        :class:`LiveEngineDisabledError` unless ``CYBERRANGE_LIVE_IAC=1`` and everything the
        runbook lists is present and well-formed."""
        source = os.environ if env is None else env
        if source.get(LIVE_FLAG) != "1":
            raise LiveEngineDisabledError(
                f"live IaC engines are disabled; set {LIVE_FLAG}=1 and the configuration in "
                "docs/runbooks/iac.md",
                details={"flag": LIVE_FLAG},
            )
        binaries: dict[str, EngineBinary] = {}
        for engine, variable in sorted(ENV_BINARY.items()):
            value = source.get(variable)
            if not value:
                continue
            path = Path(value)
            if not path.is_absolute():
                raise LiveEngineDisabledError(
                    "an engine binary must be an absolute path", details={"variable": variable}
                )
            sha = source.get(ENV_SHA256[engine]) or None
            if sha is None:
                raise LiveEngineDisabledError(
                    "a live run requires the sha256 pin of every configured engine binary",
                    details={"variable": ENV_SHA256[engine]},
                )
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise LiveEngineDisabledError(
                    "a binary digest must be 64 lowercase hex characters",
                    details={"variable": ENV_SHA256[engine]},
                )
            binaries[engine] = EngineBinary(path, VERSION_PREFIX[engine], sha)
        if not binaries:
            raise LiveEngineDisabledError(
                "no engine binary is configured", details={"variables": sorted(ENV_BINARY.values())}
            )
        connections = frozenset(
            c.strip() for c in source.get(ENV_CONNECTIONS, "").split(",") if c.strip()
        )
        if not connections or not all(_CONNECTION_ID.match(c) for c in connections):
            raise LiveEngineDisabledError(
                "name the connection IDs live runs may use",
                details={"variable": ENV_CONNECTIONS},
            )
        workdir = source.get(ENV_WORKDIR_ROOT)
        state = source.get(ENV_STATE_DIR)
        if (
            not workdir
            or not state
            or not Path(workdir).is_absolute()
            or not Path(state).is_absolute()
        ):
            raise LiveEngineDisabledError(
                "a work directory root and a state directory (absolute paths) are required",
                details={"variables": [ENV_WORKDIR_ROOT, ENV_STATE_DIR]},
            )
        mirror = source.get(ENV_MIRROR)
        return cls(
            binaries=binaries,
            allowed_connections=connections,
            workdir_root=Path(workdir),
            state_dir=Path(state),
            provider_mirror=Path(mirror) if mirror else None,
        )

    @property
    def gate(self) -> LiveGate:
        return LiveGate(allowed_connections=self.allowed_connections)


def build_live_engines(settings: LiveSettings) -> dict[str, IacEngine]:
    """The live engines the settings configure, by definition engine name."""
    engines: dict[str, IacEngine] = {}
    if "opentofu" in settings.binaries:
        engines["opentofu"] = OpenTofuEngine(
            settings.binaries["opentofu"], settings.provider_mirror
        )
    if "ansible" in settings.binaries:
        engines["ansible"] = AnsibleEngine(settings.binaries["ansible"], settings.provider_mirror)
    if "compose" in settings.binaries:
        engines["compose"] = ComposeEngine(settings.binaries["compose"])
    return engines


# ---------------------------------------------------------------------- shared base


def _kind(resource_type: str) -> str:
    known = {
        "vsphere_virtual_machine": "vm",
        "vsphere_distributed_port_group": "segment",
        "vsphere_distributed_virtual_switch": "switch",
    }
    if resource_type in known:
        return known[resource_type]
    return re.sub(r"[^a-z0-9_]", "_", resource_type.lower())[:39] or "resource"


@dataclass
class _Run:
    """What one engine invocation produced, before it is judged."""

    result: WorkerResult
    label: str
    output: str = field(default="", repr=False)


class _ProcessEngine:
    name: str
    live = True
    connection_types: frozenset[str]

    def __init__(self, binary: EngineBinary) -> None:
        self._binary = binary

    # -- binary pinning -----------------------------------------------------------

    def _verify_binary(self, job: EngineJob) -> None:
        path = self._binary.path
        try:
            stat = path.stat()
        except OSError as exc:
            raise EngineFailure(
                "the configured engine binary is missing",
                code="engine_binary_missing",
                retryable=False,
            ) from exc
        if not path.is_file() or not os.access(path, os.X_OK) or stat.st_mode & 0o002:
            raise EngineFailure(
                "the engine binary is not an executable file closed to other writers",
                code="engine_binary_unsafe",
                retryable=False,
            )
        if self._binary.sha256 is not None:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != self._binary.sha256:
                raise EngineFailure(
                    "the engine binary does not match its pinned digest",
                    code="engine_binary_unpinned",
                    retryable=False,
                )
        version = self._version(job)
        if not version.startswith(self._binary.version_prefix):
            raise EngineFailure(
                "the engine binary is not the pinned version line",
                code="engine_binary_unpinned",
                details={"expected": self._binary.version_prefix + "x"},
                retryable=False,
            )

    def _version(self, job: EngineJob) -> str:
        raise NotImplementedError

    # -- process helpers ------------------------------------------------------------

    def _path(self) -> str:
        return f"{self._binary.path.parent}:{_SAFE_PATH}"

    def _run(
        self,
        job: EngineJob,
        argv: Sequence[str],
        *,
        cwd: Path,
        extra_env: Mapping[str, str],
        timeout: float | None = None,
        capture: bool = False,
    ) -> WorkerResult:
        env = worker_environment(job.workdir, self._path(), {**extra_env, **job.environment})
        return run_worker(
            [str(self._binary.path), *argv],
            cwd=cwd,
            env=env,
            timeout_seconds=job.timeout_seconds if timeout is None else timeout,
            cancel=job.cancel,
            on_line=job.on_line,
            secrets=job.secrets,
            capture=capture,
        )

    def _judge(
        self,
        result: WorkerResult,
        label: str,
        partial: EngineOutcome | None,
    ) -> None:
        if result.timed_out:
            raise EngineTimeout(f"{label} exceeded its time-out", partial=partial)
        if result.cancelled:
            raise EngineCancelled(f"{label} was cancelled", partial=partial)
        if result.returncode != 0:
            raise EngineFailure(
                f"{label} exited with status {result.returncode}",
                code="engine_error",
                partial=partial,
            )

    def environment_for(self, connection: ConnectionInfo, credential: str | None) -> dict[str, str]:
        env: dict[str, str] = {}
        if connection.endpoint:
            env["CR_IAC_ENDPOINT"] = connection.endpoint
        user = connection.settings.get("username")
        if isinstance(user, str):
            env["CR_IAC_USERNAME"] = user
        if credential is not None:
            env["CR_IAC_CREDENTIAL"] = credential
        env["CR_IAC_TLS_VERIFY"] = "1" if connection.tls_verify else "0"
        return env

    def _prior(self, job: EngineJob) -> EngineOutcome | None:
        """What exists when a run fails without changing anything: the state it started with."""
        if job.state is None:
            return None
        return EngineOutcome(job.state, self.inspect(job.state), {})

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        raise NotImplementedError

    @staticmethod
    def _entry_dir(job: EngineJob) -> Path:
        entry = (job.workdir / job.entry_point).resolve()
        if job.workdir.resolve() not in entry.parents or not entry.is_file():
            raise EngineFailure(
                "the entry point is not in the working directory",
                code="entry_missing",
                retryable=False,
            )
        return entry.parent


# ----------------------------------------------------------------------- OpenTofu


class OpenTofuEngine(_ProcessEngine):
    """OpenTofu 1.8: ``init`` against a filesystem mirror only, ``plan -out``, ``apply`` of that
    plan, ``destroy`` from the restored state. The vSphere provider reads its credentials from
    ``VSPHERE_*``; a definition can also take ``TF_VAR_cr_username`` / ``TF_VAR_cr_credential``."""

    name = "opentofu"
    connection_types = frozenset({"vcenter"})

    def __init__(self, binary: EngineBinary, provider_mirror: Path | None = None) -> None:
        super().__init__(binary)
        self._mirror = provider_mirror

    def _version(self, job: EngineJob) -> str:
        result = self._run(
            job, ["version", "-json"], cwd=job.workdir, extra_env={}, timeout=30, capture=True
        )
        try:
            return str(_loads(result.output)["terraform_version"])
        except (DomainValidationError, ValueError, KeyError, TypeError):
            return ""

    def environment_for(self, connection: ConnectionInfo, credential: str | None) -> dict[str, str]:
        env = super().environment_for(connection, credential)
        if connection.endpoint:
            env["VSPHERE_SERVER"] = connection.endpoint
        user = env.get("CR_IAC_USERNAME")
        if user:
            env["VSPHERE_USER"] = user
            env["TF_VAR_cr_username"] = user
        if credential is not None:
            env["VSPHERE_PASSWORD"] = credential
            env["TF_VAR_cr_credential"] = credential
        env["VSPHERE_ALLOW_UNVERIFIED_SSL"] = "false" if connection.tls_verify else "true"
        return env

    def _prepare(self, job: EngineJob) -> tuple[Path, dict[str, str]]:
        module = self._entry_dir(job)
        rc = job.workdir / ".tofurc"
        if self._mirror is not None:
            body = (
                "provider_installation {\n"
                f'  filesystem_mirror {{\n    path = "{self._mirror}"\n  }}\n'
                '  direct {\n    exclude = ["*/*/*"]\n  }\n}\n'
            )
        else:  # no mirror configured: init cannot fetch anything
            body = 'provider_installation {\n  direct {\n    exclude = ["*/*/*"]\n  }\n}\n'
        rc.write_text(body, encoding="utf-8")
        rc.chmod(0o600)
        variables = dict(job.variables.get("parameters", {}))
        variables["cr_context"] = job.variables.get("context", {})
        tfvars = module / "cr.auto.tfvars.json"
        tfvars.write_text(json.dumps(variables, sort_keys=True), encoding="utf-8")
        tfvars.chmod(0o600)
        # The instance's recorded state is the only state there is: a file already in the
        # workdir (shipped in a package, or left by an earlier job) is never kept.
        statefile = module / "terraform.tfstate"
        (module / "terraform.tfstate.backup").unlink(missing_ok=True)
        statefile.unlink(missing_ok=True)
        if job.state is not None:
            statefile.write_bytes(job.state)
            statefile.chmod(0o600)
        env = {
            "TF_CLI_CONFIG_FILE": str(rc),
            "TF_DATA_DIR": str(job.workdir / ".tofu-data"),
            "TF_IN_AUTOMATION": "1",
            "TF_INPUT": "0",
        }
        return module, env

    def _init(self, job: EngineJob, module: Path, env: Mapping[str, str]) -> None:
        if (job.workdir / ".initialised").exists():
            return
        self._verify_binary(job)
        result = self._run(job, ["init", "-input=false", "-no-color"], cwd=module, extra_env=env)
        self._judge(result, "init", self._read_state(job, module))
        (job.workdir / ".initialised").write_text("1", encoding="utf-8")

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]:
        module, env = self._prepare(job)
        self._init(job, module, env)
        result = self._run(
            job,
            ["plan", "-input=false", "-no-color", "-out=cr.tfplan"],
            cwd=module,
            extra_env=env,
        )
        self._judge(result, "plan", self._read_state(job, module))
        shown = self._run(
            job,
            ["show", "-json", "-no-color", "cr.tfplan"],
            cwd=module,
            extra_env=env,
            capture=True,
        )
        self._judge(shown, "plan", self._read_state(job, module))
        try:
            doc = _loads(shown.output)
            if not isinstance(doc, Mapping):
                raise TypeError("plan document must be a mapping")
            return self._changes(doc)
        except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
            raise EngineFailure(
                "plan summary is not valid OpenTofu plan JSON",
                code="plan_unreadable",
                partial=self._read_state(job, module),
                retryable=False,
            ) from exc

    @staticmethod
    def _changes(plan_doc: Mapping[str, Any]) -> tuple[PlannedChange, ...]:
        network_meta = _plan_network_metadata(plan_doc)
        changes: list[PlannedChange] = []
        for change in plan_doc.get("resource_changes", []):
            if change.get("mode", "managed") != "managed":
                continue
            actions = change["change"]["actions"]
            action = (
                "create"
                if "create" in actions and "delete" not in actions
                else "delete"
                if "delete" in actions and "create" not in actions
                else "update"
                if "update" in actions or "create" in actions
                else "keep"
            )
            after = change["change"].get("after")
            address = change["address"]
            changes.append(
                PlannedChange(
                    action,
                    _kind(change["type"]),
                    address,
                    _plan_attributes(after, network_meta=network_meta),
                )
            )
            if action != "delete":
                changes.extend(
                    _nested_nic_and_route_changes(action, address, after, network_meta=network_meta)
                )
        return tuple(sorted(changes, key=lambda c: (c.name, c.action)))

    def apply(self, job: EngineJob) -> EngineOutcome:
        module, env = self._prepare(job)
        self._init(job, module, env)
        plan_file = module / "cr.tfplan"
        argv = ["apply", "-input=false", "-no-color"]
        argv += ["cr.tfplan"] if plan_file.exists() else ["-auto-approve"]
        result = self._run(job, argv, cwd=module, extra_env=env)
        outcome = self._read_state(job, module)
        self._judge(result, "apply", outcome)
        outputs = self._outputs(job, module, env)
        return EngineOutcome(outcome.state, outcome.resources, outputs)

    def destroy(self, job: EngineJob) -> EngineOutcome:
        module, env = self._prepare(job)
        self._init(job, module, env)
        result = self._run(
            job,
            ["destroy", "-auto-approve", "-input=false", "-no-color"],
            cwd=module,
            extra_env=env,
        )
        outcome = self._read_state(job, module)
        self._judge(result, "destroy", outcome)
        if outcome.resources:
            raise EngineFailure(
                "destroy finished but resources remain in the state",
                code="destroy_failed",
                partial=outcome,
            )
        return EngineOutcome(None, (), {})

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        try:
            return _tofu_resources(_loads(state))
        except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
            raise IacError(
                "the recorded state is not OpenTofu state", code="state_invalid"
            ) from exc

    def _read_state(self, job: EngineJob, module: Path) -> EngineOutcome:
        path = module / "terraform.tfstate"
        if not path.exists():
            return EngineOutcome(job.state, self._inspect_or_empty(job.state), {})
        data = path.read_bytes()
        resources = self._inspect_or_empty(data)
        return EngineOutcome(data if resources else None, resources, {})

    def _inspect_or_empty(self, data: bytes | None) -> tuple[EngineResource, ...]:
        if data is None:
            return ()
        try:
            return _tofu_resources(_loads(data))
        except (DomainValidationError, ValueError, KeyError, TypeError):
            return ()

    def _outputs(self, job: EngineJob, module: Path, env: Mapping[str, str]) -> dict[str, Any]:
        result = self._run(
            job, ["output", "-json", "-no-color"], cwd=module, extra_env=env, capture=True
        )
        if result.returncode != 0:
            return {}
        try:
            raw = _loads(result.output)
            return {str(k): v["value"] for k, v in raw.items() if isinstance(v, dict)}
        except (DomainValidationError, ValueError, KeyError, TypeError):
            return {}


_PLAN_ATTRIBUTES = {
    "name": "name",
    "vlan_id": "vlan",
    "uplink": "uplink",
    "destination": "destination",
    "plane": "plane",
    "network_adapter_uplink": "uplink",
    "network_id": "network_id",
    "portgroup": "portgroup",
    "port_group": "portgroup",
}
"""Planned-resource attributes surfaced to a provider adapter's plan-time checks (scalars
only; everything else in a plan, including anything sensitive, stays in the plan file)."""

_UPLINK_NAME_RE = re.compile(r"(?:^|[-_.:/])(?:dvuplinks?|uplink)(?:$|[-_.:/0-9])", re.IGNORECASE)


def _scalar_str(value: Any) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 200:
        return value
    return None


def _looks_like_uplink_network(name_or_id: str) -> bool:
    return bool(_UPLINK_NAME_RE.search(name_or_id))


def _plan_network_metadata(plan_doc: Mapping[str, Any]) -> dict[str, tuple[str, bool]]:
    """Map planned or read network/port-group IDs and names in ``plan_doc`` to
    ``(display_name, is_uplink)`` so NIC-to-port-group attachments inside VM resources can
    be checked against uplink rules at plan time (task T66, carried from T57 Finding 3)."""
    meta: dict[str, tuple[str, bool]] = {}
    network_types = {
        "vsphere_network",
        "vsphere_distributed_port_group",
        "vsphere_host_port_group",
    }
    for change in plan_doc.get("resource_changes", []):
        if not isinstance(change, Mapping) or change.get("type") not in network_types:
            continue
        after = change.get("change", {}).get("after")
        if not isinstance(after, Mapping):
            continue
        net_id = _scalar_str(after.get("id"))
        net_name = _scalar_str(after.get("name")) or net_id or ""
        explicit_uplink = after.get("uplink") not in (None, False) or (
            after.get("network_adapter_uplink") not in (None, False)
        )
        is_uplink = bool(
            explicit_uplink
            or _looks_like_uplink_network(net_name)
            or (net_id is not None and _looks_like_uplink_network(net_id))
        )
        if net_id:
            meta[net_id] = (net_name or net_id, is_uplink)
        if net_name:
            meta[net_name] = (net_name, is_uplink)
    return meta


def _extract_nics(
    after: Mapping[str, Any], network_meta: Mapping[str, tuple[str, bool]] | None = None
) -> list[dict[str, Any]]:
    meta = network_meta or {}
    raw_nics = after.get("network_interface")
    if raw_nics is None:
        raw_nics = after.get("network_interfaces")
    blocks: Sequence[Any]
    if isinstance(raw_nics, Mapping):
        blocks = (raw_nics,)
    elif isinstance(raw_nics, Sequence) and not isinstance(raw_nics, str | bytes):
        blocks = raw_nics
    else:
        return []
    nics: list[dict[str, Any]] = []
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        target = (
            _scalar_str(block.get("network_id"))
            or _scalar_str(block.get("portgroup"))
            or _scalar_str(block.get("port_group"))
        )
        nic: dict[str, Any] = {}
        if target is not None:
            nic["network_id"] = target
            resolved_name, is_uplink = meta.get(
                target, (target, _looks_like_uplink_network(target))
            )
            nic["portgroup"] = resolved_name
            if is_uplink:
                nic["uplink"] = resolved_name
        explicit_uplink = block.get("uplink")
        if explicit_uplink is None:
            explicit_uplink = block.get("network_adapter_uplink")
        if (
            isinstance(explicit_uplink, bool | str)
            and explicit_uplink not in (False, "")
            and not (isinstance(explicit_uplink, str) and len(explicit_uplink) > 200)
        ):
            nic["uplink"] = explicit_uplink
        if nic:
            nics.append(nic)
    return nics


def _extract_routes(after: Mapping[str, Any]) -> list[str]:
    destinations: list[str] = []
    for key in ("route", "routes"):
        raw = after.get(key)
        blocks = (
            (raw,)
            if isinstance(raw, Mapping)
            else raw
            if isinstance(raw, Sequence) and not isinstance(raw, str | bytes)
            else ()
        )
        for block in blocks:
            if isinstance(block, Mapping):
                dest = _scalar_str(block.get("destination"))
                if dest is not None:
                    destinations.append(dest)
            elif isinstance(block, str):
                dest = _scalar_str(block)
                if dest is not None:
                    destinations.append(dest)
    clone_blocks = after.get("clone")
    if isinstance(clone_blocks, Sequence) and not isinstance(clone_blocks, str | bytes):
        for clone in clone_blocks:
            if not isinstance(clone, Mapping):
                continue
            cust_blocks = clone.get("customize")
            if not isinstance(cust_blocks, Sequence) or isinstance(cust_blocks, str | bytes):
                continue
            for cust in cust_blocks:
                if not isinstance(cust, Mapping):
                    continue
                if _scalar_str(cust.get("ipv4_gateway")):
                    destinations.append("0.0.0.0/0")
                if _scalar_str(cust.get("ipv6_gateway")):
                    destinations.append("::/0")
    return destinations


def _nested_nic_and_route_changes(
    action: str,
    address: str,
    after: Any,
    *,
    network_meta: Mapping[str, tuple[str, bool]] | None = None,
) -> list[PlannedChange]:
    if not isinstance(after, Mapping):
        return []
    extra: list[PlannedChange] = []
    for idx, nic in enumerate(_extract_nics(after, network_meta)):
        extra.append(PlannedChange(action, "port_binding", f"{address}:nic[{idx}]", nic))
    for idx, dest in enumerate(_extract_routes(after)):
        extra.append(
            PlannedChange(action, "route", f"{address}:route[{idx}]", {"destination": dest})
        )
    return extra


def _description_plane(description: Any) -> str | None:
    """Extract a single ``plane=<name>`` token from a planned resource's ``description``
    (matching ``catalog.vsphere_starters`` and ``providers.esxi.pyvmomi_client._plane_of``).
    Empty or repeated ``plane=`` tokens return ``None`` so plan-time checks fail closed."""
    if not isinstance(description, str) or len(description) > 200:
        return None
    planes = [t.removeprefix("plane=") for t in description.split() if t.startswith("plane=")]
    if len(planes) != 1 or not planes[0] or len(planes[0]) > 64:
        return None
    return planes[0]


def _plan_attributes(
    after: Any, *, network_meta: Mapping[str, tuple[str, bool]] | None = None
) -> dict[str, Any]:
    if not isinstance(after, dict):
        return {}
    found: dict[str, Any] = {}
    for source, target in _PLAN_ATTRIBUTES.items():
        value = after.get(source)
        if isinstance(value, bool | int | str) and not (
            isinstance(value, str) and len(value) > 200
        ):
            found[target] = value
    nics = _extract_nics(after, network_meta)
    if nics:
        portgroups = tuple(nic["portgroup"] for nic in nics if "portgroup" in nic)
        if portgroups:
            found["network_interfaces"] = portgroups
            found.setdefault("portgroup", portgroups[0])
        for nic in nics:
            if "uplink" in nic and "uplink" not in found:
                found["uplink"] = nic["uplink"]
    if "portgroup" in found and "uplink" not in found:
        pg_val = found["portgroup"]
        if isinstance(pg_val, str):
            resolved_name, is_uplink = (network_meta or {}).get(
                pg_val, (pg_val, _looks_like_uplink_network(pg_val))
            )
            if is_uplink:
                found["uplink"] = resolved_name
    routes = _extract_routes(after)
    if routes and "destination" not in found:
        found["destination"] = routes[0]
    description = after.get("description")
    derived = _description_plane(description)
    if "plane" not in found:
        if derived is not None:
            found["plane"] = derived
    elif (
        isinstance(description, str)
        and any(t.startswith("plane=") for t in description.split())
        and derived != found["plane"]
    ):
        found.pop("plane", None)
    return found


def _tofu_resources(state: Mapping[str, Any]) -> tuple[EngineResource, ...]:
    found: list[EngineResource] = []
    for resource in state.get("resources", []):
        if resource.get("mode") != "managed":
            continue
        for index, instance in enumerate(resource.get("instances", [])):
            address = f"{resource['type']}.{resource['name']}"
            if "index_key" in instance:
                address += f"[{instance['index_key']}]"
            elif index:
                address += f"[{index}]"
            attrs = instance.get("attributes", {})
            ident = attrs.get("id") if isinstance(attrs, dict) else None
            found.append(
                EngineResource(
                    id=str(ident) if isinstance(ident, str | int) and ident != "" else address,
                    kind=_kind(resource["type"]),
                    name=address,
                )
            )
    return tuple(sorted(found, key=lambda r: (r.name, r.id)))


# ----------------------------------------------------------------------- ansible


class AnsibleEngine(_ProcessEngine):
    """ansible-core 2.17, executed as an external binary and never imported (GPL-3.0).

    ``apply`` runs the entry-point playbook against one host (the node's first management
    address from the compiler context); ``destroy`` runs ``<entry>.destroy.yaml`` beside it when
    the definition has one, otherwise only forgets the recorded run. The playbook may write
    ``cr-outputs.json`` into ``{{ cr_workdir }}`` to return declared outputs. Collections come
    only from the offline mirror (``<mirror>/ansible_collections``)."""

    name = "ansible"
    connection_types = frozenset({"vcenter", "container_host"})

    def __init__(self, binary: EngineBinary, collections_mirror: Path | None = None) -> None:
        super().__init__(binary)
        self._mirror = collections_mirror

    def _version(self, job: EngineJob) -> str:
        result = self._run(
            job, ["--version"], cwd=job.workdir, extra_env={}, timeout=30, capture=True
        )
        match = re.search(r"\[core ([0-9][0-9.]*)", result.output)
        return match.group(1) if match else ""

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        try:
            parsed = _loads(state)
            if parsed["engine"] != "ansible":
                raise ValueError
            return tuple(EngineResource(r["id"], r["kind"], r["name"]) for r in parsed["resources"])
        except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
            raise IacError("the recorded state is not ansible state", code="state_invalid") from exc

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]:
        action = "keep" if job.state is not None else "create"
        return (PlannedChange(action, "configuration", job.key.node),)

    def _run_playbook(self, job: EngineJob, playbook: Path) -> WorkerResult:
        addresses = job.variables.get("context", {}).get("addresses", [])
        host = addresses[0].get("address") if addresses and isinstance(addresses[0], dict) else None
        if not host:
            raise EngineFailure(
                "the node has no management address to configure",
                code="target_missing",
                retryable=False,
            )
        inventory = job.workdir / "inventory.yaml"
        inventory.write_text(
            json.dumps({"all": {"hosts": {job.key.node: {"ansible_host": str(host)}}}}),
            encoding="utf-8",
        )
        extra = job.workdir / "vars.json"
        values = dict(job.variables.get("parameters", {}))
        values["cr_workdir"] = str(job.workdir)
        values["cr_node"] = job.key.node
        extra.write_text(json.dumps(values, sort_keys=True), encoding="utf-8")
        for path in (inventory, extra):
            path.chmod(0o600)
        env = {
            "ANSIBLE_HOME": str(job.workdir / "home" / ".ansible"),
            "ANSIBLE_LOCAL_TEMP": str(job.workdir / "tmp"),
            "ANSIBLE_REMOTE_TEMP": "/tmp/.cr-ansible",
            "ANSIBLE_HOST_KEY_CHECKING": "True",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_RETRY_FILES_ENABLED": "0",
            "ANSIBLE_COLLECTIONS_PATH": str(self._mirror / "ansible_collections")
            if self._mirror
            else str(job.workdir / "no-collections"),
        }
        return self._run(
            job,
            ["-i", str(inventory), "-e", f"@{extra}", str(playbook)],
            cwd=playbook.parent,
            extra_env=env,
        )

    @staticmethod
    def _resource(job: EngineJob) -> EngineResource:
        digest = canonical_hash([job.key.instance, job.key.node]).removeprefix("sha256:")[:16]
        return EngineResource("cfg-" + digest, "configuration", job.key.node)

    def _outcome(self, job: EngineJob, outputs: Mapping[str, Any]) -> EngineOutcome:
        resource = self._resource(job)
        state = json.dumps(
            {
                "engine": "ansible",
                "resources": [{"id": resource.id, "kind": resource.kind, "name": resource.name}],
                "outputs": dict(outputs),
            },
            sort_keys=True,
        ).encode("utf-8")
        return EngineOutcome(state, (resource,), dict(outputs))

    def apply(self, job: EngineJob) -> EngineOutcome:
        self._verify_binary(job)
        self._entry_dir(job)
        result = self._run_playbook(job, job.workdir / job.entry_point)
        outputs = self._read_outputs(job)
        outcome = self._outcome(job, outputs)
        interrupted = result.timed_out or result.cancelled
        self._judge(result, "playbook", outcome if interrupted else self._prior(job))
        return outcome

    def destroy(self, job: EngineJob) -> EngineOutcome:
        self._verify_binary(job)
        entry = job.workdir / job.entry_point
        destroy_playbook = entry.with_name(entry.stem + ".destroy" + entry.suffix)
        if destroy_playbook.is_file():
            result = self._run_playbook(job, destroy_playbook)
            self._judge(result, "destroy playbook", self._prior(job))
        else:
            # Forgetting the record would report resources removed that were never touched.
            raise EngineFailure(
                "the definition has no destroy playbook, so nothing can be removed safely",
                code="destroy_unsupported",
                retryable=False,
                partial=self._prior(job),
            )
        return EngineOutcome(None, (), {})

    @staticmethod
    def _read_outputs(job: EngineJob) -> dict[str, Any]:
        path = job.workdir / "cr-outputs.json"
        if not path.is_file() or path.stat().st_size > 64 * 1024:
            return {}
        try:
            data = _loads(path.read_text("utf-8"))
        except (DomainValidationError, ValueError, UnicodeDecodeError):
            return {}
        return {str(k): v for k, v in data.items()} if isinstance(data, dict) else {}


# ----------------------------------------------------------------------- compose


class ComposeEngine(_ProcessEngine):
    """Docker Compose v2 (``docker compose``). The project name is derived from the state key and
    recorded in the state; ``destroy`` uses the *recorded* project name only, so it can only
    remove the containers, networks and volumes of that node's project. Declared outputs come from
    an optional literal ``iac/outputs.json`` in the definition, plus ``management_address`` from
    the compiler context."""

    name = "compose"
    connection_types = frozenset({"container_host"})

    def _version(self, job: EngineJob) -> str:
        result = self._run(
            job,
            ["compose", "version", "--short"],
            cwd=job.workdir,
            extra_env={},
            timeout=30,
            capture=True,
        )
        return result.output.strip().splitlines()[0] if result.output.strip() else ""

    def environment_for(self, connection: ConnectionInfo, credential: str | None) -> dict[str, str]:
        env = super().environment_for(connection, credential)
        if connection.endpoint:
            env["DOCKER_HOST"] = f"tcp://{connection.endpoint}"
            if connection.tls_verify:
                env["DOCKER_TLS_VERIFY"] = "1"
        return env

    @staticmethod
    def _project(job: EngineJob, state: Mapping[str, Any] | None) -> str:
        if state is not None:
            return str(state["project"])
        digest = canonical_hash([job.key.tenant, job.key.instance, job.key.node])
        return "cr" + digest.removeprefix("sha256:")[:16]

    def inspect(self, state: bytes) -> tuple[EngineResource, ...]:
        try:
            parsed = _loads(state)
            if parsed["engine"] != "compose":
                raise ValueError
            return tuple(EngineResource(r["id"], r["kind"], r["name"]) for r in parsed["resources"])
        except (DomainValidationError, ValueError, KeyError, TypeError) as exc:
            raise IacError("the recorded state is not compose state", code="state_invalid") from exc

    def plan(self, job: EngineJob) -> tuple[PlannedChange, ...]:
        action = "keep" if job.state is not None else "create"
        return (PlannedChange(action, "container", job.key.node),)

    def _compose(
        self, job: EngineJob, project: str, argv: Sequence[str], *, capture: bool = False
    ) -> WorkerResult:
        entry = (job.workdir / job.entry_point).resolve()
        env = {
            "COMPOSE_PROJECT_NAME": project,
            "DOCKER_CONFIG": str(job.workdir / "home" / ".docker"),
        }
        return self._run(
            job,
            ["compose", "-f", str(entry), "-p", project, *argv],
            cwd=entry.parent,
            extra_env=env,
            capture=capture,
        )

    def _containers(self, job: EngineJob, project: str) -> tuple[EngineResource, ...]:
        result = self._compose(job, project, ["ps", "--all", "--format", "json"], capture=True)
        found: list[EngineResource] = []
        text = result.output.strip()
        try:
            items = (
                _loads(text)
                if text.startswith("[")
                else [_loads(line) for line in text.splitlines() if line.strip()]
            )
            for item in items:
                found.append(
                    EngineResource(
                        id=str(item["ID"]),
                        kind="container",
                        name=str(item.get("Service") or item["Name"]),
                    )
                )
        except (DomainValidationError, ValueError, KeyError, TypeError):
            pass
        return tuple(sorted(found, key=lambda r: (r.name, r.id)))

    def _state(self, project: str, resources: Sequence[EngineResource]) -> bytes:
        return json.dumps(
            {
                "engine": "compose",
                "project": project,
                "resources": [{"id": r.id, "kind": r.kind, "name": r.name} for r in resources],
            },
            sort_keys=True,
        ).encode("utf-8")

    def apply(self, job: EngineJob) -> EngineOutcome:
        self._verify_binary(job)
        self._entry_dir(job)
        prior = _loads(job.state) if job.state is not None else None
        project = self._project(job, prior)
        result = self._compose(job, project, ["up", "--detach", "--no-build", "--remove-orphans"])
        resources = self._containers(job, project)
        outcome = EngineOutcome(self._state(project, resources), resources, {})
        self._judge(result, "compose up", outcome)
        return EngineOutcome(outcome.state, resources, self._outputs(job))

    def destroy(self, job: EngineJob) -> EngineOutcome:
        self._verify_binary(job)
        self._entry_dir(job)
        prior = _loads(job.state) if job.state is not None else None
        project = self._project(job, prior)
        result = self._compose(job, project, ["down", "--remove-orphans", "--volumes"])
        remaining = self._containers(job, project)
        partial = EngineOutcome(self._state(project, remaining), remaining, {})
        self._judge(result, "compose down", partial)
        if remaining:
            raise EngineFailure(
                "compose down finished but containers remain",
                code="destroy_failed",
                partial=partial,
            )
        return EngineOutcome(None, (), {})

    @staticmethod
    def _outputs(job: EngineJob) -> dict[str, Any]:
        outputs: dict[str, Any] = {}
        static = (job.workdir / job.entry_point).parent / "outputs.json"
        if static.is_file() and static.stat().st_size <= 64 * 1024:
            try:
                data = _loads(static.read_text("utf-8"))
                if isinstance(data, dict):
                    outputs.update({str(k): v for k, v in data.items()})
            except (DomainValidationError, ValueError, UnicodeDecodeError):
                pass
        addresses = job.variables.get("context", {}).get("addresses", [])
        first = addresses[0] if addresses and isinstance(addresses[0], dict) else {}
        if "management_address" not in outputs and first.get("address"):
            outputs["management_address"] = str(first["address"])
        return outputs
