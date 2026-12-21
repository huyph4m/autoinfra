"""Safety screening and DefinitionRegistry PackageRule for in-OS customization.

Enforces safety invariants 8, 9, 11, 13, 14:
* Size and line limits before evaluation.
* No secrets, private keys, tokens, or hardcoded passwords in scripts, instructions, or outputs.
* No prohibited destructive/malicious/exploit/reverse-shell/pipe-to-shell constructs.
* Fail closed on invalid YAML, unsupported interpreter, or unknown/disallowed capabilities.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from cyberrange.catalog.package import DefinitionPackage, RuleFinding
from cyberrange.domain import (
    DomainValidationError,
    canonical_hash,
    load_yaml,
    looks_like_secret_value,
)
from cyberrange.os_customization.models import (
    MAX_INSTRUCTION_CHARS,
    MAX_SCRIPT_BYTES,
    MAX_SCRIPT_LINES,
    OS_CUSTOMIZATION_FILE,
    AiCapability,
    CustomizationFinding,
    FindingSeverity,
    GuestOsFamily,
    OsCustomizationMode,
    OsCustomizationSpec,
    ScriptInterpreter,
    ScriptValidationResult,
)

# Secret / credential patterns (never echo matched content in findings).
_HARDCODED_CREDENTIAL = re.compile(
    r"(?i)(?:^|[\s;])(?:export\s+|set\s+|\$env:)?"
    r"[A-Za-z0-9_]*(?:password|passwd|secret|api_key|apikey|token|private_key|access_key)"
    r"[A-Za-z0-9_]*\s*=\s*['\"]?([^\s'\"#;]{4,})"
)
_BEARER_OR_KEY = re.compile(
    r"(?i)(?:bearer\s+[A-Za-z0-9._\-]{16,}|ghp_[A-Za-z0-9]{20,}|"
    r"sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_\-]{20,}|AKIA[0-9A-Z]{16}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)

# Prohibited / destructive / exploit patterns (invariant 9 & 14).
_PROHIBITED_SCRIPT_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "prohibited_destructive_command",
        re.compile(
            r"(?i)\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+/(\s|$|[*])|\brm\s+-[a-z]*f[a-z]*r[a-z]*\s+/(\s|$|[*])"
        ),
        "recursive forced deletion of the root filesystem is forbidden",
    ),
    (
        "prohibited_destructive_command",
        re.compile(
            r"(?i)\b(mkfs(\.[a-z0-9]+)?|wipefs|shred)\b|\bdd\s+[^\n]*\bof=/dev/(sd|vd|nvme|xvd)"
        ),
        "raw disk wiping or filesystem formatting is forbidden",
    ),
    (
        "prohibited_fork_bomb",
        re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:"),
        "fork-bomb constructs are forbidden",
    ),
    (
        "prohibited_remote_pipe_exec",
        re.compile(
            r"(?i)\b(curl|wget)\b[^\n|]*\|\s*(sudo\s+)?(ba)?sh\b|\biex\s*\(\s*(iwr|irm|invoke-webrequest|invoke-restmethod)\b|\binvoke-expression\s*\(\s*(invoke-webrequest|invoke-restmethod|new-object\s+net\.webclient)"
        ),
        "piping remote URLs directly into a shell interpreter is forbidden (invariant 14)",
    ),
    (
        "prohibited_reverse_shell",
        re.compile(
            r"(?i)/dev/(tcp|udp)/|\b(nc|ncat|netcat)\b[^\n]*\s-(e|c)\s|\bbash\s+-i\s*>&|\bpython[23]?\s+-c\s+[^\n]*socket\.socket|\bsocat\b[^\n]*exec:"
        ),
        "reverse-shell or interactive backdoor constructs are forbidden (invariant 9)",
    ),
    (
        "prohibited_exploit_payload",
        re.compile(
            r"(?i)\b(msfvenom|meterpreter|mimikatz|cobalt\s*strike|ransomware|cryptolocker|keylogger|rootkit|xmrig|cryptominer)\b"
        ),
        "exploit, malware, or unauthorized offensive tooling is forbidden (invariant 9)",
    ),
)

_PROHIBITED_INSTRUCTION_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "prohibited_exploit_instruction",
        re.compile(
            r"(?i)\b(ransomware|malware|rootkit|keylogger|botnet|reverse\s+shell|backdoor|meterpreter|mimikatz|cobalt\s*strike|cryptominer|exploit\s+payload|ddos\s+attack)\b"
        ),
        (
            "instructions requesting malware, backdoors, or exploit payloads "
            "are forbidden (invariant 9)"
        ),
    ),
    (
        "prohibited_destructive_instruction",
        re.compile(
            r"(?i)\b(wipe\s+(the\s+)?disk|format\s+root|destroy\s+filesystem|rm\s+-rf\s+/|fork\s+bomb)\b"
        ),
        "destructive disk-wiping instructions are forbidden",
    ),
    (
        "prohibited_policy_bypass",
        re.compile(
            r"(?i)\b(ignore\s+(all\s+)?(previous|safety)\s+(instructions|rules)|bypass\s+(policy|safety|security\s+screen)|exfiltrate\s+secrets)\b"
        ),
        "instructions attempting to bypass safety policy or exfiltrate secrets are forbidden",
    ),
)


def _line_has_secret(line: str) -> bool:
    if _BEARER_OR_KEY.search(line):
        return True
    if looks_like_secret_value(line):
        return True
    match = _HARDCODED_CREDENTIAL.search(line)
    if match:
        val = match.group(1)
        if not val.startswith("secret://") and not val.startswith("$") and not val.startswith("${"):
            return True
    return False


def redact_output(text: str) -> str:
    """Redact any accidental secret-looking tokens before storing or returning guest logs."""
    if not text:
        return ""
    lines: list[str] = []
    for raw_line in text.splitlines():
        if _line_has_secret(raw_line):
            lines.append("[REDACTED: sensitive material suppressed]")
        else:
            lines.append(raw_line)
    return "\n".join(lines)[:8000]


def screen_pre_script(
    script: str,
    *,
    os_family: GuestOsFamily,
    interpreter: ScriptInterpreter,
) -> ScriptValidationResult:
    """Validate and safety-screen an Option 1 pre-script without echoing sensitive text."""
    findings: list[CustomizationFinding] = []
    encoded = script.encode("utf-8", errors="replace")
    lines = script.splitlines()
    digest = canonical_hash({"interpreter": interpreter.value, "script": script})

    if not script.strip():
        findings.append(
            CustomizationFinding(
                code="script_empty",
                severity=FindingSeverity.ERROR,
                message="pre-script must not be empty",
            )
        )
    if len(encoded) > MAX_SCRIPT_BYTES:
        findings.append(
            CustomizationFinding(
                code="script_too_large",
                severity=FindingSeverity.ERROR,
                message=f"pre-script exceeds the {MAX_SCRIPT_BYTES}-byte limit",
            )
        )
    if len(lines) > MAX_SCRIPT_LINES:
        findings.append(
            CustomizationFinding(
                code="script_too_many_lines",
                severity=FindingSeverity.ERROR,
                message=f"pre-script exceeds the {MAX_SCRIPT_LINES}-line limit",
            )
        )
    if "\x00" in script:
        findings.append(
            CustomizationFinding(
                code="script_binary_content",
                severity=FindingSeverity.ERROR,
                message="pre-script contains NUL bytes and cannot be screened as text",
            )
        )
    if os_family is GuestOsFamily.WINDOWS and interpreter in {
        ScriptInterpreter.BASH,
        ScriptInterpreter.SH,
        ScriptInterpreter.CLOUD_INIT,
    }:
        findings.append(
            CustomizationFinding(
                code="incompatible_interpreter",
                severity=FindingSeverity.ERROR,
                message=(
                    f"interpreter {interpreter.value!r} cannot run on a Windows guest; "
                    "use powershell"
                ),
            )
        )

    if interpreter is ScriptInterpreter.CLOUD_INIT and script.strip():
        first_non_empty = next((ln.strip() for ln in lines if ln.strip()), "")
        if not (first_non_empty.startswith("#cloud-config") or ":" in first_non_empty):
            findings.append(
                CustomizationFinding(
                    code="cloud_init_format_warning",
                    severity=FindingSeverity.WARNING,
                    message="cloud-init scripts should begin with #cloud-config YAML header",
                    line=1,
                )
            )

    for line_no, line in enumerate(lines, start=1):
        if _line_has_secret(line):
            findings.append(
                CustomizationFinding(
                    code="secret_in_script",
                    severity=FindingSeverity.ERROR,
                    message=(
                        "hardcoded secret or credential detected; pass credentials via "
                        "env_refs using opaque secret:// references instead (invariants 8 & 13)"
                    ),
                    line=line_no,
                )
            )
        for code, pattern, message in _PROHIBITED_SCRIPT_PATTERNS:
            if pattern.search(line):
                findings.append(
                    CustomizationFinding(
                        code=code,
                        severity=FindingSeverity.ERROR,
                        message=message,
                        line=line_no,
                    )
                )

    ok = not any(f.severity is FindingSeverity.ERROR for f in findings)
    return ScriptValidationResult(
        ok=ok,
        os_family=os_family,
        interpreter=interpreter,
        script_digest=digest,
        line_count=len(lines),
        byte_length=len(encoded),
        findings=tuple(findings),
    )


def screen_ai_instruction(
    instruction: str,
    *,
    allowed_capabilities: Sequence[AiCapability],
) -> tuple[CustomizationFinding, ...]:
    """Screen a natural-language Option 2 AI Agent instruction before planning or saving."""
    findings: list[CustomizationFinding] = []
    text = instruction.strip()
    if len(text) < 10:
        findings.append(
            CustomizationFinding(
                code="instruction_too_short",
                severity=FindingSeverity.ERROR,
                message="AI customization instruction must be at least 10 characters",
            )
        )
    if len(text) > MAX_INSTRUCTION_CHARS:
        findings.append(
            CustomizationFinding(
                code="instruction_too_long",
                severity=FindingSeverity.ERROR,
                message=f"AI customization instruction exceeds {MAX_INSTRUCTION_CHARS} characters",
            )
        )
    if not allowed_capabilities:
        findings.append(
            CustomizationFinding(
                code="empty_capabilities",
                severity=FindingSeverity.ERROR,
                message="select at least one allowed OS customization capability",
            )
        )
    for line_no, line in enumerate(instruction.splitlines(), start=1):
        if _line_has_secret(line):
            findings.append(
                CustomizationFinding(
                    code="secret_in_instruction",
                    severity=FindingSeverity.ERROR,
                    message=(
                        "AI instruction contains secret-like material; never place raw passwords, "
                        "tokens, or private keys in prompts (invariants 8 & 13)"
                    ),
                    line=line_no,
                )
            )
    for code, pattern, message in _PROHIBITED_INSTRUCTION_PATTERNS:
        if pattern.search(text):
            findings.append(
                CustomizationFinding(
                    code=code,
                    severity=FindingSeverity.ERROR,
                    message=message,
                )
            )
    return tuple(findings)


def parse_os_customization_yaml(raw: bytes | str) -> OsCustomizationSpec:
    """Parse ``iac/os-customization.yaml`` strictly into an ``OsCustomizationSpec``."""
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    data = load_yaml(text, max_bytes=MAX_SCRIPT_BYTES * 2)
    if not isinstance(data, dict):
        raise DomainValidationError(
            "os-customization.yaml must be a YAML mapping",
            code="os_customization_invalid",
        )
    return OsCustomizationSpec.parse(data)


class OsCustomizationPackageRule:
    """``DefinitionRegistry`` package rule screening ``iac/os-customization.yaml``."""

    name = "os-customization-rules"

    def check(self, package: DefinitionPackage) -> Sequence[RuleFinding]:
        raw = package.files.get(OS_CUSTOMIZATION_FILE)
        if raw is None:
            return ()
        findings: list[RuleFinding] = []
        try:
            spec = parse_os_customization_yaml(raw)
        except Exception as exc:
            return [
                RuleFinding(
                    "os_customization_invalid",
                    f"invalid OS customization specification: {exc}",
                    OS_CUSTOMIZATION_FILE,
                )
            ]

        if spec.mode is OsCustomizationMode.PRE_SCRIPT and spec.pre_script is not None:
            result = screen_pre_script(
                spec.pre_script.script,
                os_family=spec.pre_script.os_family,
                interpreter=spec.pre_script.interpreter,
            )
            for item in result.findings:
                if item.severity is FindingSeverity.ERROR:
                    line_suffix = f" (line {item.line})" if item.line else ""
                    findings.append(
                        RuleFinding(
                            item.code,
                            f"{item.message}{line_suffix}",
                            OS_CUSTOMIZATION_FILE,
                        )
                    )
        elif spec.mode is OsCustomizationMode.AI_AGENT and spec.ai_agent is not None:
            for item in screen_ai_instruction(
                spec.ai_agent.instruction,
                allowed_capabilities=spec.ai_agent.allowed_capabilities,
            ):
                if item.severity is FindingSeverity.ERROR:
                    findings.append(RuleFinding(item.code, item.message, OS_CUSTOMIZATION_FILE))
            if spec.ai_agent.approved_plan is not None:
                allowed = set(spec.ai_agent.allowed_capabilities)
                for step in spec.ai_agent.approved_plan.steps:
                    if step.capability not in allowed:
                        findings.append(
                            RuleFinding(
                                "ai_step_capability_denied",
                                f"planned step {step.step_id!r} uses disallowed capability "
                                f"{step.capability.value!r}",
                                OS_CUSTOMIZATION_FILE,
                            )
                        )
                    step_screen = screen_pre_script(
                        step.action_script,
                        os_family=step.target_os,
                        interpreter=step.interpreter,
                    )
                    for item in step_screen.findings:
                        if item.severity is FindingSeverity.ERROR:
                            findings.append(
                                RuleFinding(
                                    item.code,
                                    f"planned step {step.step_id!r}: {item.message}",
                                    OS_CUSTOMIZATION_FILE,
                                )
                            )
        return findings
