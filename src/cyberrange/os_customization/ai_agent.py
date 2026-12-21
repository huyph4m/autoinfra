"""Mechanism 2 — AI Agent OS Customization by User Instruction.

Two-phase safe AI customization mechanism:
1. **Plan / Synthesize (`plan`)**: Screens the natural-language user instruction, checks
   allowed OS capabilities, synthesizes a structured, human-reviewable
   :class:`AiCustomizationPlan` (ordered steps with OS-specific scripts, rationale,
   risk ratings, and declarative verification checks), and re-screens every synthesized
   script through :func:`screen_pre_script` (defense in depth).
2. **Execute (`execute`)**: When a VM is created from the approved custom node, executes
   a bounded **Observe → Plan/Reconcile → Apply → Verify** closed loop against the
   :class:`GuestTransport`, recording every agent turn and step execution in a secret-free
   :class:`CustomizationExecutionReport`.

Providers:
* :class:`DeterministicAiAgentProvider` (default): 100% offline, deterministic, zero
  external dependencies or network calls.
* :class:`LiveLlmAiAgentProvider` (explicit opt-in): gated by ``CYBERRANGE_LIVE_AI_AGENT=1``
  and a ``secret://`` API key resolver; validates and safety-screens every returned step
  before acceptance (fail closed).
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any, Protocol, runtime_checkable

from cyberrange.domain import Clock, CyberRangeError, IdFactory, IdPrefix, canonical_hash
from cyberrange.os_customization.models import (
    AiAgentSpec,
    AiAgentTurn,
    AiCapability,
    AiCustomizationPlan,
    AiPlanStep,
    AiProviderMode,
    CustomizationExecutionReport,
    FindingSeverity,
    GuestOsFamily,
    GuestStepExecution,
    OsCustomizationMode,
    RiskLevel,
    ScriptInterpreter,
    VerifyCheck,
)
from cyberrange.os_customization.screening import (
    redact_output,
    screen_ai_instruction,
    screen_pre_script,
)
from cyberrange.os_customization.transport import (
    GuestExecutionContext,
    GuestObservation,
    GuestTransport,
    GuestTransportError,
)


class AiAgentCustomizationError(CyberRangeError):
    """Raised when AI customization planning or execution is refused (fail closed)."""

    default_code = "ai_agent_customization_error"


@runtime_checkable
class AiAgentProvider(Protocol):
    """Pluggable backend that turns a screened user instruction into an ``AiCustomizationPlan``."""

    @property
    def mode(self) -> AiProviderMode: ...

    def synthesize_plan(self, spec: AiAgentSpec) -> AiCustomizationPlan: ...


# Catalog of recognized benign software / lab services for deterministic offline planning.
_LINUX_PACKAGES: dict[str, tuple[str, str | None]] = {
    "nginx": ("nginx", "nginx"),
    "apache": ("apache2", "apache2"),
    "apache2": ("apache2", "apache2"),
    "caddy": ("caddy", "caddy"),
    "haproxy": ("haproxy", "haproxy"),
    "docker": ("docker.io", "docker"),
    "podman": ("podman", None),
    "python": ("python3", None),
    "python3": ("python3", None),
    "nodejs": ("nodejs", None),
    "node.js": ("nodejs", None),
    "postgresql": ("postgresql", "postgresql"),
    "postgres": ("postgresql", "postgresql"),
    "mysql": ("mysql-server", "mysql"),
    "mariadb": ("mariadb-server", "mariadb"),
    "redis": ("redis-server", "redis-server"),
    "fail2ban": ("fail2ban", "fail2ban"),
    "auditd": ("auditd", "auditd"),
    "rsyslog": ("rsyslog", "rsyslog"),
    "ufw": ("ufw", None),
    "suricata": ("suricata", "suricata"),
    "zeek": ("zeek", None),
    "git": ("git", None),
    "jq": ("jq", None),
    "htop": ("htop", None),
    "tmux": ("tmux", None),
    "curl": ("curl", None),
    "openssh": ("openssh-server", "sshd"),
    "grafana": ("grafana", "grafana-server"),
    "prometheus": ("prometheus", "prometheus"),
}

_WINDOWS_FEATURES: dict[str, tuple[str, str | None]] = {
    "iis": ("Web-Server", "W3SVC"),
    "web server": ("Web-Server", "W3SVC"),
    "dns": ("DNS", "DNS"),
    "ad": ("AD-Domain-Services", "NTDS"),
    "active directory": ("AD-Domain-Services", "NTDS"),
    "openssh": ("OpenSSH.Server", "sshd"),
    "sysmon": ("Sysmon", "Sysmon64"),
    "winrm": ("WinRM", "WinRM"),
    "docker": ("Containers", "docker"),
}

_PORT_PATTERN = re.compile(r"(?i)\b(?:port|ports|tcp|udp)\s*(?:#|:)?\s*(\d{1,5})\b")
_USER_CREATE_PATTERN = re.compile(
    r"(?i)\b(?:create|add)\s+(?:a\s+)?"
    r"(?:read-only\s+|readonly\s+|admin\s+|local\s+|analyst\s+|service\s+)?"
    r"(?:user|account)\s+(?:named\s+|called\s+)?['\"]?([a-z][a-z0-9_-]{1,28})['\"]?"
)
_BANNER_PATTERN = re.compile(r"(?i)\b(motd|banner|welcome\s+message|login\s+banner)\b")
_HEALTH_PATTERN = re.compile(r"(?i)\b(health\s*endpoint|/health|health\s*check|status\s*page)\b")
_SSH_HARDEN_PATTERN = re.compile(
    r"(?i)\b(harden\s+ssh|ssh\s+hardening|disable\s+root\s+login|"
    r"key-only\s+ssh|key\s+only\s+auth|disable\s+password\s+auth)\b"
)
_SYSCTL_HARDEN_PATTERN = re.compile(
    r"(?i)\b(harden|hardening|cis\s+benchmark|sysctl|kernel\s+hardening|security\s+baseline)\b"
)
_FIREWALL_PATTERN = re.compile(
    r"(?i)\b(firewall|ufw|iptables|nftables|allow\s+port|open\s+port|"
    r"block\s+inbound|default[- ]deny)\b"
)
_LOGGING_PATTERN = re.compile(
    r"(?i)\b(auditd|syslog|rsyslog|logging|telemetry|sysmon|"
    r"event\s+log|journald|log\s+forwarding)\b"
)
_TIMEZONE_PATTERN = re.compile(r"(?i)\btimezone\s+(?:to\s+)?([A-Za-z]+/[A-Za-z_]+|UTC)\b")


def _build_plan_digest(
    steps: list[AiPlanStep], instruction_digest: str, os_family: GuestOsFamily
) -> str:
    return canonical_hash(
        {
            "os_family": os_family.value,
            "instruction_digest": instruction_digest,
            "steps": [s.to_data() for s in steps],
        }
    )


def _validate_and_screen_steps(
    steps: list[AiPlanStep],
    *,
    allowed_capabilities: set[AiCapability],
    os_family: GuestOsFamily,
) -> None:
    """Fail-closed gate ensuring every AI-generated step obeys capability & safety screens."""
    if not steps:
        raise AiAgentCustomizationError(
            "AI agent produced an empty customization plan",
            code="ai_plan_empty",
        )
    for step in steps:
        if step.capability not in allowed_capabilities:
            raise AiAgentCustomizationError(
                f"AI plan step {step.step_id!r} requires capability "
                f"{step.capability.value!r} which is not allowed for this custom node",
                code="ai_capability_denied",
                details={"step_id": step.step_id, "capability": step.capability.value},
            )
        if step.target_os is not os_family:
            raise AiAgentCustomizationError(
                f"AI plan step {step.step_id!r} targets {step.target_os.value!r}, "
                f"expected {os_family.value!r}",
                code="ai_os_mismatch",
            )
        screen = screen_pre_script(
            step.action_script,
            os_family=step.target_os,
            interpreter=step.interpreter,
        )
        if not screen.ok:
            first = next(f for f in screen.findings if f.severity is FindingSeverity.ERROR)
            raise AiAgentCustomizationError(
                f"AI-synthesized step {step.step_id!r} failed safety screening: {first.message}",
                code=first.code,
                details={"step_id": step.step_id},
            )


class DeterministicAiAgentProvider:
    """Offline, deterministic AI customization planner (default, zero external calls).

    Parses user instructions into structured, OS-tailored Linux (bash) or Windows
    (PowerShell) customization steps with declarative verification checks while strictly
    enforcing the node's ``allowed_capabilities`` and safety screening rules.
    """

    @property
    def mode(self) -> AiProviderMode:
        return AiProviderMode.DETERMINISTIC

    def synthesize_plan(self, spec: AiAgentSpec) -> AiCustomizationPlan:
        findings = screen_ai_instruction(
            spec.instruction,
            allowed_capabilities=spec.allowed_capabilities,
        )
        errors = [f for f in findings if f.severity is FindingSeverity.ERROR]
        if errors:
            raise AiAgentCustomizationError(
                errors[0].message,
                code=errors[0].code,
                details={"findings": [e.to_data() for e in errors]},
            )

        text = spec.instruction.strip()
        lower = text.lower()
        allowed = set(spec.allowed_capabilities)
        warnings: list[str] = []
        steps: list[AiPlanStep] = []
        interpreter = (
            ScriptInterpreter.BASH
            if spec.os_family is GuestOsFamily.LINUX
            else ScriptInterpreter.POWERSHELL
        )

        def add_step(
            *,
            step_id: str,
            title: str,
            capability: AiCapability,
            rationale: str,
            action_script: str,
            verify_check: VerifyCheck,
            risk_level: RiskLevel = RiskLevel.LOW,
        ) -> None:
            if capability not in allowed:
                warnings.append(
                    f"Skipped {title!r} because capability '{capability.value}' is not enabled."
                )
                return
            steps.append(
                AiPlanStep(
                    step_id=step_id,
                    order=len(steps) + 1,
                    title=title,
                    capability=capability,
                    rationale=rationale,
                    target_os=spec.os_family,
                    interpreter=interpreter,
                    action_script=action_script,
                    verify_check=verify_check,
                    risk_level=risk_level,
                )
            )

        if spec.os_family is GuestOsFamily.LINUX:
            self._plan_linux(text, lower, add_step)
        else:
            self._plan_windows(text, lower, add_step)

        # If the user gave a valid general customization instruction that did not match a
        # specific catalog token, synthesize a safe baseline configuration marker step using
        # the first permitted low-risk capability so the plan is always concrete & auditable.
        if not steps:
            if AiCapability.FILES in allowed:
                if spec.os_family is GuestOsFamily.LINUX:
                    add_step(
                        step_id="apply_baseline_profile",
                        title="Apply custom OS profile metadata",
                        capability=AiCapability.FILES,
                        rationale=(
                            "Record declarative custom-node profile and initialize guest state."
                        ),
                        action_script=(
                            "mkdir -p /etc/cyberrange\n"
                            "cat <<'EOF' > /etc/cyberrange/node-profile.conf\n"
                            "profile=custom-ai-managed\n"
                            f"instruction_digest={spec.instruction_digest}\n"
                            "EOF"
                        ),
                        verify_check=VerifyCheck(
                            kind="file_exists",
                            target="/etc/cyberrange/node-profile.conf",
                            description="Confirm custom OS profile configuration exists",
                        ),
                    )
                else:
                    add_step(
                        step_id="apply_baseline_profile",
                        title="Apply Windows custom OS profile metadata",
                        capability=AiCapability.FILES,
                        rationale=(
                            "Record declarative custom-node profile inside "
                            "C:\\ProgramData\\CyberRange."
                        ),
                        action_script=(
                            "New-Item -ItemType Directory -Force "
                            "-Path C:\\ProgramData\\CyberRange | Out-Null\n"
                            "Set-Content -Path C:\\ProgramData\\CyberRange\\node-profile.conf "
                            f"-Value 'instruction_digest={spec.instruction_digest}'"
                        ),
                        verify_check=VerifyCheck(
                            kind="file_exists",
                            target="C:\\ProgramData\\CyberRange\\node-profile.conf",
                            description="Confirm Windows custom OS profile file exists",
                        ),
                    )
            else:
                raise AiAgentCustomizationError(
                    "none of the requested OS actions matched the node's allowed capabilities",
                    code="ai_capability_denied",
                    details={"warnings": warnings},
                )

        _validate_and_screen_steps(steps, allowed_capabilities=allowed, os_family=spec.os_family)
        plan_digest = _build_plan_digest(steps, spec.instruction_digest, spec.os_family)
        summary = (
            f"Synthesized {len(steps)} {spec.os_family.value} OS customization step(s) "
            f"covering {', '.join(sorted({s.capability.value for s in steps}))}."
        )
        return AiCustomizationPlan(
            os_family=spec.os_family,
            provider_mode=AiProviderMode.DETERMINISTIC,
            model_used=spec.model_hint or "cyberrange-os-agent-v1",
            instruction_digest=spec.instruction_digest,
            summary=summary,
            allowed_capabilities=spec.allowed_capabilities,
            steps=tuple(steps),
            warnings=tuple(warnings),
            plan_digest=plan_digest,
        )

    def _plan_linux(self, text: str, lower: str, add_step: Callable[..., None]) -> None:
        # 1. Detect requested packages & associated services
        pkgs: list[str] = []
        services: list[str] = []
        for keyword, (pkg, svc) in sorted(_LINUX_PACKAGES.items()):
            if re.search(rf"(?i)\b{re.escape(keyword)}\b", lower):
                if pkg not in pkgs:
                    pkgs.append(pkg)
                if svc and svc not in services:
                    services.append(svc)

        if pkgs:
            cap = (
                AiCapability.CONTAINERS
                if set(pkgs) <= {"docker.io", "podman"}
                else AiCapability.PACKAGES
            )
            pkg_list = " ".join(pkgs)
            add_step(
                step_id="install_packages",
                title=f"Install Linux packages ({', '.join(pkgs[:4])})",
                capability=cap,
                rationale=f"User instruction requests installing {pkg_list}.",
                action_script=(
                    f"apt-get update -qq\napt-get install -y --no-install-recommends {pkg_list}"
                ),
                verify_check=VerifyCheck(
                    kind="package_installed",
                    target=pkgs[0],
                    description=f"Verify package {pkgs[0]} is installed",
                ),
                risk_level=RiskLevel.LOW,
            )

        # 2. User / account creation
        user_matches = _USER_CREATE_PATTERN.findall(text)
        for idx, username in enumerate(dict.fromkeys(user_matches), start=1):
            uname = username.lower()
            if uname in {"root", "admin", "administrator"}:
                continue
            add_step(
                step_id=f"create_user_{idx}",
                title=f"Provision local account '{uname}'",
                capability=AiCapability.USERS,
                rationale=(
                    f"Create non-privileged local account '{uname}' requested by instruction."
                ),
                action_script=f"id -u {uname} >/dev/null 2>&1 || useradd -m -s /bin/bash {uname}",
                verify_check=VerifyCheck(
                    kind="user_exists",
                    target=uname,
                    description=f"Verify user {uname} exists on guest",
                ),
                risk_level=RiskLevel.MEDIUM,
            )

        # 3. SSH / OS hardening
        if _SSH_HARDEN_PATTERN.search(text):
            add_step(
                step_id="harden_sshd",
                title="Harden OpenSSH daemon (key-only, no root login)",
                capability=AiCapability.HARDENING,
                rationale="Enforce key-based authentication and disable direct root SSH login.",
                action_script=(
                    "mkdir -p /etc/ssh/sshd_config.d\n"
                    "cat <<'EOF' > /etc/ssh/sshd_config.d/99-cyberrange-hardening.conf\n"
                    "PermitRootLogin no\n"
                    "PasswordAuthentication no\n"
                    "X11Forwarding no\n"
                    "EOF\n"
                    "systemctl restart sshd"
                ),
                verify_check=VerifyCheck(
                    kind="file_exists",
                    target="/etc/ssh/sshd_config.d/99-cyberrange-hardening.conf",
                    description="Confirm SSH hardening drop-in file is present",
                ),
                risk_level=RiskLevel.MEDIUM,
            )
        elif _SYSCTL_HARDEN_PATTERN.search(text):
            add_step(
                step_id="harden_sysctl",
                title="Apply Linux kernel network hardening baseline",
                capability=AiCapability.HARDENING,
                rationale="Apply CIS-aligned sysctl network security settings.",
                action_script=(
                    "cat <<'EOF' > /etc/sysctl.d/99-cyberrange-hardening.conf\n"
                    "net.ipv4.conf.all.rp_filter = 1\n"
                    "net.ipv4.tcp_syncookies = 1\n"
                    "net.ipv4.conf.all.accept_redirects = 0\n"
                    "EOF\n"
                    "sysctl --system"
                ),
                verify_check=VerifyCheck(
                    kind="file_exists",
                    target="/etc/sysctl.d/99-cyberrange-hardening.conf",
                    description="Confirm kernel hardening drop-in is present",
                ),
                risk_level=RiskLevel.MEDIUM,
            )

        # 4. Health endpoint / Web app config
        ports = [int(p) for p in dict.fromkeys(_PORT_PATTERN.findall(text)) if 1 <= int(p) <= 65535]
        if _HEALTH_PATTERN.search(text) or ("nginx" in pkgs and ports):
            web_port = ports[0] if ports else 8080
            add_step(
                step_id="configure_web_health",
                title=f"Configure HTTP health endpoint on port {web_port}",
                capability=AiCapability.WEB_APP,
                rationale=f"Expose a lightweight /health endpoint on port {web_port}.",
                action_script=(
                    "mkdir -p /etc/nginx/conf.d /var/www/health\n"
                    'echo \'{"status":"ok"}\' > /var/www/health/index.json\n'
                    f"cat <<'EOF' > /etc/nginx/conf.d/health.conf\n"
                    f"server {{ listen {web_port}; location /health {{ "
                    'default_type application/json; return 200 \'{"status":"ok"}\'; } }\n'
                    "EOF"
                ),
                verify_check=VerifyCheck(
                    kind="file_exists",
                    target="/etc/nginx/conf.d/health.conf",
                    description="Confirm health endpoint configuration exists",
                ),
                risk_level=RiskLevel.LOW,
            )

        # 5. Banner / MOTD or Timezone
        if _BANNER_PATTERN.search(text):
            add_step(
                step_id="configure_motd",
                title="Configure authorized-access login banner",
                capability=AiCapability.FILES,
                rationale="Write a non-interactive login banner to /etc/motd.",
                action_script="echo 'Authorized Cyber Range Lab Node' > /etc/motd",
                verify_check=VerifyCheck(
                    kind="file_exists",
                    target="/etc/motd",
                    description="Verify /etc/motd exists",
                ),
            )
        tz_match = _TIMEZONE_PATTERN.search(text)
        if tz_match:
            tz = tz_match.group(1)
            add_step(
                step_id="configure_timezone",
                title=f"Set guest timezone to {tz}",
                capability=AiCapability.FILES,
                rationale=f"Align guest system clock timezone to {tz}.",
                action_script=f"timedatectl set-timezone {tz}\necho '{tz}' > /etc/timezone",
                verify_check=VerifyCheck(
                    kind="file_exists",
                    target="/etc/timezone",
                    description="Verify timezone configuration file exists",
                ),
            )

        # 6. Enable & start detected services
        for svc in services:
            clean = re.sub(r"[^a-z0-9_-]", "_", svc.lower())
            add_step(
                step_id=f"enable_service_{clean}",
                title=f"Enable and start {svc} service",
                capability=AiCapability.SERVICES,
                rationale=f"Ensure {svc} starts automatically after VM boot.",
                action_script=f"systemctl enable --now {svc}",
                verify_check=VerifyCheck(
                    kind="service_active",
                    target=svc,
                    description=f"Verify {svc} service is active",
                ),
                risk_level=RiskLevel.LOW,
            )

        # 7. Observability / auditd / syslog
        if _LOGGING_PATTERN.search(text) and "auditd" not in services and "rsyslog" not in services:
            add_step(
                step_id="configure_observability",
                title="Enable Linux audit logging rules",
                capability=AiCapability.OBSERVABILITY,
                rationale="Configure persistent audit logging for range telemetry.",
                action_script=(
                    "mkdir -p /etc/audit/rules.d\n"
                    "echo '-w /etc/passwd -p wa -k identity' "
                    "> /etc/audit/rules.d/99-cyberrange.rules\n"
                    "systemctl enable --now auditd"
                ),
                verify_check=VerifyCheck(
                    kind="service_active",
                    target="auditd",
                    description="Verify auditd logging service is active",
                ),
                risk_level=RiskLevel.LOW,
            )

        # 8. Firewall rules
        if _FIREWALL_PATTERN.search(text) or ports:
            allow_ports = ports or [22]
            if 22 not in allow_ports:
                allow_ports = [22, *allow_ports]
            rules_lines = ["ufw default deny incoming", "ufw default allow outgoing"]
            for port in allow_ports:
                rules_lines.append(f"ufw allow {port}/tcp")
            rules_lines.append("ufw --force enable")
            ports_csv = ", ".join(str(p) for p in allow_ports)
            add_step(
                step_id="configure_firewall",
                title=f"Configure host firewall (allow ports {ports_csv})",
                capability=AiCapability.FIREWALL,
                rationale="Apply default-deny inbound firewall with explicit allow-listed ports.",
                action_script="\n".join(rules_lines),
                verify_check=VerifyCheck(
                    kind="port_listening",
                    target=str(allow_ports[-1]),
                    description=f"Verify port {allow_ports[-1]} is permitted in firewall",
                ),
                risk_level=RiskLevel.MEDIUM,
            )

    def _plan_windows(self, text: str, lower: str, add_step: Callable[..., None]) -> None:
        features: list[str] = []
        services: list[str] = []
        for keyword, (feat, svc) in sorted(_WINDOWS_FEATURES.items()):
            if re.search(rf"(?i)\b{re.escape(keyword)}\b", lower):
                if feat not in features:
                    features.append(feat)
                if svc and svc not in services:
                    services.append(svc)

        if features:
            feat_csv = ",".join(features)
            add_step(
                step_id="install_windows_features",
                title=f"Install Windows features ({feat_csv})",
                capability=AiCapability.PACKAGES,
                rationale=f"Install requested Windows server roles/features: {feat_csv}.",
                action_script=f"Install-WindowsFeature -Name {feat_csv} -IncludeManagementTools",
                verify_check=VerifyCheck(
                    kind="package_installed",
                    target=features[0].lower(),
                    description=f"Verify Windows feature {features[0]} is installed",
                ),
            )

        user_matches = _USER_CREATE_PATTERN.findall(text)
        for idx, username in enumerate(dict.fromkeys(user_matches), start=1):
            uname = username.lower()
            if uname in {"administrator", "root", "guest"}:
                continue
            add_step(
                step_id=f"create_windows_user_{idx}",
                title=f"Provision Windows local account '{uname}'",
                capability=AiCapability.USERS,
                rationale=f"Create local Windows account '{uname}' without hardcoded password.",
                action_script=(
                    f"New-LocalUser -Name '{uname}' -NoPassword "
                    "-AccountNeverExpires -Description 'CyberRange Lab User'"
                ),
                verify_check=VerifyCheck(
                    kind="user_exists",
                    target=uname,
                    description=f"Verify local user {uname} exists",
                ),
                risk_level=RiskLevel.MEDIUM,
            )

        for svc in services:
            clean = re.sub(r"[^a-z0-9_-]", "_", svc.lower())
            add_step(
                step_id=f"start_windows_service_{clean}",
                title=f"Start and enable Windows service {svc}",
                capability=AiCapability.SERVICES,
                rationale=f"Ensure Windows service {svc} is set to Automatic and running.",
                action_script=(
                    f"Set-Service -Name '{svc}' -StartupType Automatic\nStart-Service -Name '{svc}'"
                ),
                verify_check=VerifyCheck(
                    kind="service_active",
                    target=svc,
                    description=f"Verify Windows service {svc} is running",
                ),
            )

        ports = [int(p) for p in dict.fromkeys(_PORT_PATTERN.findall(text)) if 1 <= int(p) <= 65535]
        if _FIREWALL_PATTERN.search(text) or ports:
            allow_ports = ports or [5985]
            lines = [
                "Set-NetFirewallProfile -Profile Domain,Public,Private "
                "-Enabled True -DefaultInboundAction Block"
            ]
            for port in allow_ports:
                lines.append(
                    f"New-NetFirewallRule -DisplayName 'CyberRange-Allow-{port}' "
                    f"-Direction Inbound -Protocol TCP -LocalPort {port} -Action Allow"
                )
            win_ports_csv = ", ".join(str(p) for p in allow_ports)
            add_step(
                step_id="configure_windows_firewall",
                title=f"Configure Windows Firewall (allow ports {win_ports_csv})",
                capability=AiCapability.FIREWALL,
                rationale="Enable Windows Firewall profiles with explicit port allow rules.",
                action_script="\n".join(lines),
                verify_check=VerifyCheck(
                    kind="port_listening",
                    target=str(allow_ports[-1]),
                    description=f"Verify port {allow_ports[-1]} is permitted in Windows Firewall",
                ),
                risk_level=RiskLevel.MEDIUM,
            )

        if _SYSCTL_HARDEN_PATTERN.search(text):
            add_step(
                step_id="harden_windows_baseline",
                title="Apply Windows security baseline policy",
                capability=AiCapability.HARDENING,
                rationale="Apply hardened Windows baseline markers and enforce firewall profiles.",
                action_script=(
                    "New-Item -ItemType Directory -Force "
                    "-Path C:\\ProgramData\\CyberRange | Out-Null\n"
                    "Set-NetFirewallProfile -Profile Domain,Public,Private -Enabled True\n"
                    "Set-Content -Path C:\\ProgramData\\CyberRange\\hardening.applied "
                    "-Value 'baseline=cis'"
                ),
                verify_check=VerifyCheck(
                    kind="file_exists",
                    target="C:\\ProgramData\\CyberRange\\hardening.applied",
                    description="Confirm Windows hardening baseline marker exists",
                ),
                risk_level=RiskLevel.MEDIUM,
            )


class LiveLlmAiAgentProvider:
    """Explicit opt-in live LLM provider (Gemini / OpenAI-compatible JSON endpoint).

    Never invoked unless ``CYBERRANGE_LIVE_AI_AGENT=1`` AND an API key is provided via
    environment/secret resolver. Every step returned by the external model is strictly
    validated against ``allowed_capabilities`` and :func:`screen_pre_script` (fail closed).
    """

    ENV_FLAG = "CYBERRANGE_LIVE_AI_AGENT"
    ENV_ENDPOINT = "CYBERRANGE_AI_AGENT_ENDPOINT"
    ENV_API_KEY = "CYBERRANGE_AI_AGENT_API_KEY"

    def __init__(self, *, environ: Mapping[str, str] | None = None) -> None:
        self._env = environ if environ is not None else os.environ

    @property
    def mode(self) -> AiProviderMode:
        return AiProviderMode.LIVE_LLM

    def synthesize_plan(self, spec: AiAgentSpec) -> AiCustomizationPlan:
        findings = screen_ai_instruction(
            spec.instruction,
            allowed_capabilities=spec.allowed_capabilities,
        )
        errors = [f for f in findings if f.severity is FindingSeverity.ERROR]
        if errors:
            raise AiAgentCustomizationError(errors[0].message, code=errors[0].code)

        if self._env.get(self.ENV_FLAG) != "1":
            raise AiAgentCustomizationError(
                f"live LLM AI agent is disabled; set {self.ENV_FLAG}=1 or use deterministic mode",
                code="live_ai_agent_disabled",
            )
        endpoint = self._env.get(self.ENV_ENDPOINT, "").strip()
        api_key = self._env.get(self.ENV_API_KEY, "").strip()
        if not endpoint or not api_key:
            raise AiAgentCustomizationError(
                f"live LLM AI agent requires {self.ENV_ENDPOINT} and {self.ENV_API_KEY}",
                code="live_ai_agent_unconfigured",
            )

        payload = {
            "model": spec.model_hint,
            "os_family": spec.os_family.value,
            "allowed_capabilities": [c.value for c in spec.allowed_capabilities],
            "instruction": spec.instruction,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw_data = json.loads(resp.read(256 * 1024).decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise AiAgentCustomizationError(
                f"live LLM provider call failed: {type(exc).__name__}",
                code="live_ai_agent_unavailable",
            ) from None

        raw_steps = raw_data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise AiAgentCustomizationError(
                "live LLM provider returned no valid customization steps",
                code="ai_plan_invalid",
            )
        steps = [AiPlanStep.parse(item) for item in raw_steps]
        allowed = set(spec.allowed_capabilities)
        _validate_and_screen_steps(steps, allowed_capabilities=allowed, os_family=spec.os_family)
        plan_digest = _build_plan_digest(steps, spec.instruction_digest, spec.os_family)
        return AiCustomizationPlan(
            os_family=spec.os_family,
            provider_mode=AiProviderMode.LIVE_LLM,
            model_used=str(raw_data.get("model") or spec.model_hint),
            instruction_digest=spec.instruction_digest,
            summary=str(
                raw_data.get("summary") or f"Synthesized {len(steps)} OS steps via live LLM."
            ),
            allowed_capabilities=spec.allowed_capabilities,
            steps=tuple(steps),
            warnings=tuple(str(w) for w in raw_data.get("warnings", [])[:10]),
            plan_digest=plan_digest,
        )


class AiAgentCustomizer:
    """Orchestrates Option 2 (AI Agent) planning and VM-creation closed-loop execution."""

    def __init__(
        self,
        *,
        deterministic_provider: AiAgentProvider | None = None,
        live_provider: AiAgentProvider | None = None,
    ) -> None:
        self._deterministic: AiAgentProvider = (
            deterministic_provider or DeterministicAiAgentProvider()
        )
        self._live: AiAgentProvider = live_provider or LiveLlmAiAgentProvider()

    def _provider(self, mode: AiProviderMode) -> AiAgentProvider:
        if mode is AiProviderMode.LIVE_LLM:
            return self._live
        return self._deterministic

    def plan(self, spec: AiAgentSpec) -> AiCustomizationPlan:
        """Synthesize and safety-screen an ``AiCustomizationPlan`` from user instruction."""
        return self._provider(spec.provider_mode).synthesize_plan(spec)

    def execute(
        self,
        spec: AiAgentSpec,
        ctx: GuestExecutionContext,
        transport: GuestTransport,
        *,
        clock: Clock,
        ids: IdFactory,
    ) -> CustomizationExecutionReport:
        """Execute Option 2 AI Agent closed-loop customization inside a created VM."""
        started_at = clock.now()
        exec_id = ids.new_id(IdPrefix.RUN)
        turns: list[AiAgentTurn] = []
        step_records: list[GuestStepExecution] = []
        total_ms = 0

        # Iteration 1: Observe guest OS baseline
        try:
            obs: GuestObservation = transport.observe(ctx)
        except GuestTransportError as exc:
            return self._failed_report(
                exec_id=exec_id,
                ctx=ctx,
                spec=spec,
                transport=transport,
                started_at=started_at,
                total_ms=total_ms,
                steps=step_records,
                turns=turns,
                error_code=exc.code,
                error_message=str(exc),
                plan=None,
            )

        turns.append(
            AiAgentTurn(
                iteration=1,
                phase="observe",
                summary=f"Observed guest baseline: {obs.summary_text()}",
                status="succeeded",
            )
        )

        # Plan / Reconcile: use the human-reviewed approved_plan if present (Invariant 11),
        # re-screening every step, or synthesize a fresh plan if none was pinned yet.
        try:
            if spec.approved_plan is not None:
                plan = spec.approved_plan
                _validate_and_screen_steps(
                    list(plan.steps),
                    allowed_capabilities=set(spec.allowed_capabilities),
                    os_family=spec.os_family,
                )
            else:
                plan = self.plan(spec)
        except AiAgentCustomizationError as exc:
            turns.append(
                AiAgentTurn(
                    iteration=min(2, spec.max_iterations),
                    phase="plan",
                    summary=f"AI plan refused by safety policy: {exc}",
                    status="failed",
                )
            )
            return self._failed_report(
                exec_id=exec_id,
                ctx=ctx,
                spec=spec,
                transport=transport,
                started_at=started_at,
                total_ms=total_ms,
                steps=step_records,
                turns=turns,
                error_code=exc.code,
                error_message=str(exc),
                plan=None,
            )

        plan_iter = min(2, spec.max_iterations)
        turns.append(
            AiAgentTurn(
                iteration=plan_iter,
                phase="plan",
                summary=plan.summary,
                planned_step_ids=tuple(s.step_id for s in plan.steps),
                status="succeeded",
            )
        )

        # Apply + Verify loop bounded by max_iterations
        applied_ids: list[str] = []
        verified_ids: list[str] = []
        error_code: str | None = None
        error_message: str | None = None

        for step in plan.steps:
            # Skip idempotently if verify check is already satisfied
            already_ok, already_detail = transport.verify(ctx, step.verify_check)
            if already_ok and step.verify_check.kind != "command_exit_zero":
                step_records.append(
                    GuestStepExecution(
                        step_id=step.step_id,
                        title=step.title,
                        phase="apply",
                        status="skipped",
                        exit_code=0,
                        stdout=redact_output(f"already satisfied: {already_detail}"),
                        verified=True,
                        duration_ms=5,
                    )
                )
                total_ms += 5
                verified_ids.append(step.step_id)
                continue

            try:
                outcome = transport.execute_script(
                    ctx,
                    interpreter=step.interpreter,
                    script=step.action_script,
                    timeout_seconds=spec.timeout_seconds,
                )
            except GuestTransportError as exc:
                step_records.append(
                    GuestStepExecution(
                        step_id=step.step_id,
                        title=step.title,
                        phase="apply",
                        status="failed",
                        exit_code=1,
                        stderr=redact_output(str(exc)),
                        verified=False,
                    )
                )
                error_code = exc.code
                error_message = str(exc)
                break

            total_ms += outcome.duration_ms
            ok_exec = outcome.exit_code == 0
            verified = False
            verify_detail = ""
            if ok_exec:
                applied_ids.append(step.step_id)
                verified, verify_detail = transport.verify(ctx, step.verify_check)
                total_ms += 10
                if verified:
                    verified_ids.append(step.step_id)

            stdout = outcome.stdout
            if verify_detail and verified:
                stdout = f"{stdout}\n[verify] {verify_detail}".strip()
            stderr = outcome.stderr
            if ok_exec and not verified:
                stderr = f"{stderr}\n[verify] {verify_detail}".strip()

            step_records.append(
                GuestStepExecution(
                    step_id=step.step_id,
                    title=step.title,
                    phase="apply",
                    status="succeeded" if (ok_exec and verified) else "failed",
                    exit_code=outcome.exit_code if not ok_exec else (0 if verified else 1),
                    stdout=redact_output(stdout),
                    stderr=redact_output(stderr),
                    verified=verified,
                    duration_ms=outcome.duration_ms + (10 if ok_exec else 0),
                    changes=outcome.changes,
                )
            )
            if not ok_exec:
                error_code = "ai_step_execution_failed"
                error_message = f"step {step.step_id!r} exited with code {outcome.exit_code}"
                break
            if not verified:
                error_code = "ai_step_verify_failed"
                error_message = f"step {step.step_id!r} verification failed: {verify_detail}"
                break

        apply_iter = min(3, spec.max_iterations)
        turns.append(
            AiAgentTurn(
                iteration=apply_iter,
                phase="apply",
                summary=(
                    f"Applied {len(applied_ids)} step(s) and verified "
                    f"{len(verified_ids)}/{len(plan.steps)} check(s)."
                    if error_code is None
                    else f"Stopped during apply/verify: {error_message}"
                ),
                planned_step_ids=tuple(s.step_id for s in plan.steps),
                applied_step_ids=tuple(applied_ids),
                verified_step_ids=tuple(verified_ids),
                status="succeeded" if error_code is None else "failed",
            )
        )

        if error_code is not None:
            return self._failed_report(
                exec_id=exec_id,
                ctx=ctx,
                spec=spec,
                transport=transport,
                started_at=started_at,
                total_ms=total_ms,
                steps=step_records,
                turns=turns,
                error_code=error_code,
                error_message=error_message or error_code,
                plan=plan,
            )

        final_obs = transport.observe(ctx)
        verify_iter = min(4, spec.max_iterations)
        turns.append(
            AiAgentTurn(
                iteration=verify_iter,
                phase="verify",
                summary=f"Post-customization guest state verified: {final_obs.summary_text()}",
                verified_step_ids=tuple(verified_ids),
                status="succeeded",
            )
        )
        finished_at = started_at + timedelta(milliseconds=total_ms)
        return CustomizationExecutionReport(
            execution_id=exec_id,
            reservation_id=ctx.reservation_id,
            instance_id=ctx.instance_id,
            tenant=ctx.tenant,
            node_id=ctx.node_id,
            definition_id=ctx.definition_id,
            definition_version=ctx.definition_version,
            definition_digest=ctx.definition_digest,
            mode=OsCustomizationMode.AI_AGENT,
            os_family=spec.os_family,
            transport=transport.name,
            status="succeeded",
            started_at=started_at,
            finished_at=finished_at,
            duration_ms=total_ms,
            ai_provider=plan.provider_mode,
            ai_model=plan.model_used,
            plan_digest=plan.plan_digest,
            steps=tuple(step_records),
            ai_turns=tuple(turns),
            summary=(
                f"AI Agent ({plan.model_used}) customized {ctx.node_id} "
                f"({spec.os_family.value}): {len(verified_ids)}/{len(plan.steps)} step(s) verified."
            ),
        )

    @staticmethod
    def _failed_report(
        *,
        exec_id: str,
        ctx: GuestExecutionContext,
        spec: AiAgentSpec,
        transport: GuestTransport,
        started_at: Any,
        total_ms: int,
        steps: list[GuestStepExecution],
        turns: list[AiAgentTurn],
        error_code: str,
        error_message: str,
        plan: AiCustomizationPlan | None,
    ) -> CustomizationExecutionReport:
        return CustomizationExecutionReport(
            execution_id=exec_id,
            reservation_id=ctx.reservation_id,
            instance_id=ctx.instance_id,
            tenant=ctx.tenant,
            node_id=ctx.node_id,
            definition_id=ctx.definition_id,
            definition_version=ctx.definition_version,
            definition_digest=ctx.definition_digest,
            mode=OsCustomizationMode.AI_AGENT,
            os_family=spec.os_family,
            transport=transport.name,
            status="failed",
            started_at=started_at,
            finished_at=started_at + timedelta(milliseconds=total_ms),
            duration_ms=total_ms,
            ai_provider=plan.provider_mode if plan else spec.provider_mode,
            ai_model=plan.model_used if plan else spec.model_hint,
            plan_digest=plan.plan_digest if plan else None,
            steps=tuple(steps),
            ai_turns=tuple(turns),
            summary=f"AI Agent OS customization failed: {error_message}",
            error_code=error_code,
            error_message=error_message,
        )
