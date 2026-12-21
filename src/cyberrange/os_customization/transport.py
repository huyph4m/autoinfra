"""Pluggable guest-OS transport for executing in-OS customization inside created VMs.

* :class:`SimulatedGuestTransport` (default): deterministic in-memory guest OS simulator
  tracking packages, services, users, firewall rules, files, and hardening state so every
  pre-script and AI agent step executes and verifies deterministically with zero external tools.
* :class:`LiveGuestTransport` (opt-in only): explicit opt-in boundary for VMware Tools Guest
  Operations / Ansible / SSH-WinRM dispatch. Fails closed unless
  ``CYBERRANGE_LIVE_GUEST_CUSTOMIZATION=1`` is explicitly configured.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from cyberrange.domain import CyberRangeError
from cyberrange.os_customization.models import (
    GuestOsFamily,
    ScriptInterpreter,
    VerifyCheck,
)
from cyberrange.os_customization.screening import redact_output


class GuestTransportError(CyberRangeError):
    """Raised when a guest transport cannot execute a customization step."""

    default_code = "guest_transport_error"


@dataclass(frozen=True)
class GuestExecutionContext:
    """Identity and scope of the created VM being customized."""

    reservation_id: str
    tenant: str
    node_id: str
    vm_name: str
    os_family: GuestOsFamily
    definition_id: str
    definition_version: str
    definition_digest: str
    instance_id: str | None = None
    connection_ref: str | None = None


@dataclass
class GuestObservation:
    """Observed guest-OS state before/after customization steps."""

    hostname: str
    os_family: GuestOsFamily
    installed_packages: set[str] = field(default_factory=set)
    active_services: set[str] = field(default_factory=set)
    open_ports: set[int] = field(default_factory=set)
    users: set[str] = field(default_factory=set)
    files: set[str] = field(default_factory=set)
    hardening_flags: set[str] = field(default_factory=set)

    def summary_text(self) -> str:
        return (
            f"host={self.hostname} os={self.os_family.value} "
            f"packages={len(self.installed_packages)} services={len(self.active_services)} "
            f"ports={sorted(self.open_ports)} users={len(self.users)}"
        )


@dataclass(frozen=True)
class GuestCommandOutcome:
    """Result of executing one script/step inside the guest OS."""

    exit_code: int
    stdout: str
    stderr: str = ""
    duration_ms: int = 25
    changes: tuple[str, ...] = ()


@runtime_checkable
class GuestTransport(Protocol):
    """Contract between OS customization executors and the VM guest execution backend."""

    @property
    def name(self) -> str: ...

    def observe(self, ctx: GuestExecutionContext) -> GuestObservation: ...

    def execute_script(
        self,
        ctx: GuestExecutionContext,
        *,
        interpreter: ScriptInterpreter,
        script: str,
        timeout_seconds: int,
        run_as: str | None = None,
        working_dir: str | None = None,
    ) -> GuestCommandOutcome: ...

    def verify(self, ctx: GuestExecutionContext, check: VerifyCheck) -> tuple[bool, str]: ...


_APT_YUM_INSTALL = re.compile(
    r"(?i)\b(?:apt-get|apt|dnf|yum|apk|choco|winget)\s+(?:install|add)\b(?P<rest>[^\n;]*)"
)
_WIN_FEATURE = re.compile(r"(?i)\bInstall-WindowsFeature\b[^\n;]*?-Name\s+([A-Za-z0-9_,-]+)")
_SYSTEMCTL = re.compile(
    r"(?i)\bsystemctl\s+(?:enable\s+--now|enable|start|restart|reload)\s+([a-z0-9_@.-]+)"
)
_WIN_SERVICE = re.compile(
    r"(?i)\b(?:Start-Service|Restart-Service|Set-Service)\b[^\n;]*?-Name\s+['\"]?([A-Za-z0-9_.-]+)['\"]?"
)
_USERADD = re.compile(r"(?i)\b(?:useradd|adduser)\b[^\n;]*?\s([a-z_][a-z0-9_-]{1,31})\s*$")
_WIN_USER = re.compile(r"(?i)\bNew-LocalUser\b[^\n;]*?-Name\s+['\"]?([A-Za-z0-9_.-]+)['\"]?")
_PORT_ALLOW = re.compile(
    r"(?i)(?:\bufw\s+allow\s+|\bfirewall-cmd[^\n]*--add-port=|-LocalPort\s+)(\d{1,5})"
)
_FILE_WRITE = re.compile(
    r"(?:(?:>>?\s*|tee\s+(?:-a\s+)?|touch\s+|mkdir\s+-p\s+)['\"]?(/[A-Za-z0-9_./-]+)['\"]?|-Path\s+['\"]?([A-Za-z]:\\[A-Za-z0-9_.\\-]+)['\"]?)"
)
_PKG_FLAGS = frozenset({"-y", "--yes", "-q", "-qq", "--no-install-recommends", "--quiet"})


class SimulatedGuestTransport:
    """Deterministic guest OS simulator for tests, dry-runs, and default simulated sites."""

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], GuestObservation] = {}

    @property
    def name(self) -> str:
        return "simulated-guest-ops"

    def _state(self, ctx: GuestExecutionContext) -> GuestObservation:
        key = (ctx.reservation_id, ctx.node_id)
        obs = self._states.get(key)
        if obs is None:
            default_users = (
                {"root", "ubuntu"} if ctx.os_family is GuestOsFamily.LINUX else {"Administrator"}
            )
            default_services = (
                {"sshd", "systemd-journald"}
                if ctx.os_family is GuestOsFamily.LINUX
                else {"WinRM", "MpsSvc"}
            )
            default_pkgs = {"coreutils"} if ctx.os_family is GuestOsFamily.LINUX else {"powershell"}
            default_files = (
                {"/etc/hostname"}
                if ctx.os_family is GuestOsFamily.LINUX
                else {"C:\\Windows\\System32"}
            )
            obs = GuestObservation(
                hostname=ctx.vm_name,
                os_family=ctx.os_family,
                installed_packages=default_pkgs,
                active_services=default_services,
                open_ports={22} if ctx.os_family is GuestOsFamily.LINUX else {5985},
                users=default_users,
                files=default_files,
            )
            self._states[key] = obs
        return obs

    def observe(self, ctx: GuestExecutionContext) -> GuestObservation:
        return self._state(ctx)

    def execute_script(
        self,
        ctx: GuestExecutionContext,
        *,
        interpreter: ScriptInterpreter,
        script: str,
        timeout_seconds: int,
        run_as: str | None = None,
        working_dir: str | None = None,
    ) -> GuestCommandOutcome:
        state = self._state(ctx)
        changes: list[str] = []
        default_user = "root" if ctx.os_family is GuestOsFamily.LINUX else "Administrator"
        output_lines: list[str] = [
            f"[guest:{ctx.node_id}] interpreter={interpreter.value} os={ctx.os_family.value} "
            f"user={run_as or default_user}"
        ]
        if working_dir:
            output_lines.append(f"[guest:{ctx.node_id}] cwd={working_dir}")

        for raw_line in script.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue

            for m in _APT_YUM_INSTALL.finditer(line):
                for tok in m.group("rest").split():
                    cleaned = tok.strip().rstrip(";,")
                    if not cleaned or cleaned.startswith("-") or cleaned in _PKG_FLAGS:
                        continue
                    state.installed_packages.add(cleaned)
                    changes.append(f"package:installed:{cleaned}")
                    output_lines.append(f"installed package {cleaned}")

            for m in _WIN_FEATURE.finditer(line):
                for feat in m.group(1).split(","):
                    cleaned = feat.strip()
                    if cleaned:
                        state.installed_packages.add(cleaned.lower())
                        changes.append(f"feature:installed:{cleaned}")
                        output_lines.append(f"installed Windows feature {cleaned}")

            for m in _SYSTEMCTL.finditer(line):
                svc = m.group(1).removesuffix(".service")
                state.active_services.add(svc)
                changes.append(f"service:active:{svc}")
                output_lines.append(f"service {svc} active (running)")

            for m in _WIN_SERVICE.finditer(line):
                svc = m.group(1)
                state.active_services.add(svc)
                changes.append(f"service:active:{svc}")
                output_lines.append(f"Windows service {svc} running")

            m_user = _USERADD.search(line)
            if m_user:
                uname = m_user.group(1)
                state.users.add(uname)
                changes.append(f"user:created:{uname}")
                output_lines.append(f"created user {uname}")

            m_wuser = _WIN_USER.search(line)
            if m_wuser:
                uname = m_wuser.group(1)
                state.users.add(uname)
                changes.append(f"user:created:{uname}")
                output_lines.append(f"created local user {uname}")

            for m in _PORT_ALLOW.finditer(line):
                port = int(m.group(1))
                if 1 <= port <= 65535:
                    state.open_ports.add(port)
                    changes.append(f"firewall:allow:{port}")
                    output_lines.append(f"firewall rule added for port {port}")

            for m in _FILE_WRITE.finditer(line):
                path = m.group(1) or m.group(2)
                if path:
                    state.files.add(path)
                    changes.append(f"file:written:{path}")
                    output_lines.append(f"wrote {path}")

            if "PermitRootLogin no" in line or "PasswordAuthentication no" in line:
                state.hardening_flags.add("ssh_hardened")
                changes.append("hardening:ssh_hardened")
            if "sysctl" in line.lower():
                state.hardening_flags.add("sysctl_hardened")
                changes.append("hardening:sysctl_hardened")
            if "Set-NetFirewallProfile" in line:
                state.hardening_flags.add("windows_firewall_enabled")
                changes.append("hardening:windows_firewall_enabled")

        if not changes:
            changes.append("script:executed")
            output_lines.append("customization script completed with exit code 0")

        # Deterministic synthetic duration proportional to work (no wall-clock jitter).
        duration_ms = min(2000, 20 + len(changes) * 15)
        return GuestCommandOutcome(
            exit_code=0,
            stdout=redact_output("\n".join(output_lines)),
            stderr="",
            duration_ms=duration_ms,
            changes=tuple(dict.fromkeys(changes)),
        )

    def verify(self, ctx: GuestExecutionContext, check: VerifyCheck) -> tuple[bool, str]:
        state = self._state(ctx)
        target = check.target.strip()
        if check.kind == "package_installed":
            found = target.lower() in {p.lower() for p in state.installed_packages}
            return (
                found,
                f"package {target!r} {'installed' if found else 'not installed'}",
            )
        if check.kind == "service_active":
            clean = target.removesuffix(".service").lower()
            found = clean in {s.lower() for s in state.active_services}
            return (
                found,
                f"service {target!r} {'active' if found else 'not active'}",
            )
        if check.kind == "port_listening":
            try:
                port = int(target)
            except ValueError:
                return False, f"invalid port target {target!r}"
            found = port in state.open_ports
            return found, f"port {port} {'open/listening' if found else 'closed'}"
        if check.kind == "user_exists":
            found = target in state.users
            return found, f"user {target!r} {'present' if found else 'absent'}"
        if check.kind == "file_exists":
            found = target in state.files
            return found, f"file {target!r} {'present' if found else 'absent'}"
        # command_exit_zero in simulated mode succeeds once customization ran
        return True, f"verification check {target!r} exited 0"


class LiveGuestTransport:
    """Explicit opt-in guest execution boundary for live VMs (vSphere GuestOps / Ansible).

    Fail-closed by default: refuses any execution unless ``CYBERRANGE_LIVE_GUEST_CUSTOMIZATION=1``
    is explicitly set in the process environment. Never shells out during default tests.
    """

    ENV_FLAG = "CYBERRANGE_LIVE_GUEST_CUSTOMIZATION"

    def __init__(self, *, environ: Mapping[str, str] | None = None) -> None:
        self._env = environ if environ is not None else os.environ

    @property
    def name(self) -> str:
        return "live-guest-ops"

    def _require_enabled(self) -> None:
        if self._env.get(self.ENV_FLAG) != "1":
            raise GuestTransportError(
                "live guest OS customization is disabled; set "
                f"{self.ENV_FLAG}=1 and attach an approved connection to opt in",
                code="live_guest_customization_disabled",
            )

    def observe(self, ctx: GuestExecutionContext) -> GuestObservation:
        self._require_enabled()
        raise GuestTransportError(
            f"live guest observation for {ctx.vm_name!r} requires a configured guest driver",
            code="live_guest_driver_unconfigured",
        )

    def execute_script(
        self,
        ctx: GuestExecutionContext,
        *,
        interpreter: ScriptInterpreter,
        script: str,
        timeout_seconds: int,
        run_as: str | None = None,
        working_dir: str | None = None,
    ) -> GuestCommandOutcome:
        self._require_enabled()
        raise GuestTransportError(
            f"live guest execution for {ctx.vm_name!r} requires a configured guest driver",
            code="live_guest_driver_unconfigured",
        )

    def verify(self, ctx: GuestExecutionContext, check: VerifyCheck) -> tuple[bool, str]:
        self._require_enabled()
        raise GuestTransportError(
            f"live guest verification for {ctx.vm_name!r} requires a configured guest driver",
            code="live_guest_driver_unconfigured",
        )
