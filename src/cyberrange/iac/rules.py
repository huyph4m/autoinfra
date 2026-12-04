"""Engine rule set for node definition screening (T43 ``PackageRule``; decision D7).

A definition's IaC is reviewed by a human *and* screened here at submit time. The rules keep
a package from smuggling arbitrary command execution or unpinned third-party code into an
engine run. Every finding names the file and the line; none quotes file content.

OpenTofu (``.tf``, ``.tfvars``, ``.hcl``)
    * provisioners ``local-exec`` and ``remote-exec`` (``provisioner_command``);
    * ``external`` data sources and ``external``/``null``-style command runners
      (``external_data_source``); the ``http`` data source (``network_fetch``);
    * a ``required_providers`` entry whose source is not allow-listed
      (``provider_not_allowed``) or whose version is not an exact pin
      (``provider_version_unpinned``); a resource/data type of a provider that is not
      declared (``provider_undeclared``);
    * a module whose ``source`` is not a relative path (``module_source_not_local``).

ansible-core (YAML playbooks, roles, tasks)
    * the command modules ``shell``, ``command``, ``raw``, ``script``, ``expect``,
      ``win_shell``, ``win_command`` in any spelling (``command_module``);
    * ``connection: local`` and ``delegate_to: localhost`` (``local_execution``);
    * a fully qualified module of a collection that is not allow-listed
      (``collection_not_allowed``); a ``requirements`` collection without an exact version
      (``collection_version_unpinned``).

Docker Compose (YAML with ``services:``)
    * ``privileged``, host ``network_mode`` / ``pid`` / ``ipc`` / ``userns_mode``, ``devices``,
      ``cap_add`` of ``SYS_ADMIN``/``ALL``, unconfined ``security_opt`` (``privileged_container``);
    * host mounts: bind volumes or short volumes naming a host path (``host_mount``);
    * an image without a tag or digest, or tagged ``latest`` (``image_unpinned``).

The simulated engine's files need no rules (they are metadata and nothing interprets them as
commands). An engine name this rule set does not know is itself a finding
(``engine_unknown``): fail closed.

The allow-lists are constructor arguments with the defaults below; the final lists are in
``docs/runbooks/iac.md``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from cyberrange.catalog.package import DefinitionPackage, RuleFinding

DEFAULT_ALLOWED_PROVIDERS: frozenset[str] = frozenset({"hashicorp/vsphere", "hashicorp/random"})
DEFAULT_ALLOWED_COLLECTIONS: frozenset[str] = frozenset(
    {"ansible.builtin", "community.vmware", "ansible.posix"}
)
ENGINES = ("simulated", "opentofu", "ansible", "compose")

_COMMAND_MODULES = frozenset(
    {"shell", "command", "raw", "script", "expect", "win_shell", "win_command", "telnet"}
)
_HCL_SUFFIXES = (".tf", ".tfvars", ".hcl")
_YAML_SUFFIXES = (".yaml", ".yml")
_EXACT_VERSION = re.compile(r"^=?\s*[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.]+)?$")
_FQCN = re.compile(r"^([a-z0-9_]+\.[a-z0-9_]+)\.[a-z0-9_]+$")
_KEY_LINE = re.compile(r"^\s*(?:-\s+)*([A-Za-z0-9_.]+)\s*:(.*)$")


def _strip_hcl_comments(text: str) -> list[str]:
    """Lines with ``#``/``//`` comments and ``/* */`` blocks blanked (line numbers kept)."""
    out: list[str] = []
    in_block = False
    for line in text.splitlines():
        result = []
        i = 0
        in_string = False
        while i < len(line):
            ch = line[i]
            if in_block:
                if line.startswith("*/", i):
                    in_block = False
                    i += 2
                    continue
                i += 1
                continue
            if in_string:
                result.append(ch)
                if ch == "\\" and i + 1 < len(line):
                    result.append(line[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    in_string = False
                i += 1
                continue
            if ch == '"':
                in_string = True
                result.append(ch)
            elif ch == "#" or line.startswith("//", i):
                break
            elif line.startswith("/*", i):
                in_block = True
                i += 2
                continue
            else:
                result.append(ch)
            i += 1
        out.append("".join(result))
    return out


class EngineRules:
    """The T43 :class:`~cyberrange.catalog.PackageRule` for the IaC engines."""

    name = "iac-engine-rules"

    def __init__(
        self,
        *,
        allowed_providers: Iterable[str] = DEFAULT_ALLOWED_PROVIDERS,
        allowed_collections: Iterable[str] = DEFAULT_ALLOWED_COLLECTIONS,
    ) -> None:
        self.allowed_providers = frozenset(allowed_providers)
        self.allowed_collections = frozenset(allowed_collections)

    def check(self, package: DefinitionPackage) -> Sequence[RuleFinding]:
        engine = package.manifest.engine.name
        findings: list[RuleFinding] = []
        if engine not in ENGINES:
            return [RuleFinding("engine_unknown", "the engine is not one the platform runs")]
        if engine == "simulated":
            return findings
        for path, data in sorted(package.iac_files().items()):
            text = data.decode("utf-8")
            if engine == "opentofu" and path.endswith(_HCL_SUFFIXES):
                findings += self._hcl(path, text)
            elif engine == "ansible" and path.endswith(_YAML_SUFFIXES):
                findings += self._ansible(path, text)
            elif engine == "compose" and path.endswith(_YAML_SUFFIXES):
                findings += self._compose(path, text)
        return findings

    # ------------------------------------------------------------------ OpenTofu

    def _hcl(self, path: str, text: str) -> list[RuleFinding]:
        lines = _strip_hcl_comments(text)
        findings: list[RuleFinding] = []

        def add(code: str, line: int, message: str) -> None:
            findings.append(RuleFinding(code, f"{message} (line {line})", path))

        declared: dict[str, int] = {}
        used: dict[str, int] = {}
        in_providers = False
        depth = 0
        for number, line in enumerate(lines, start=1):
            stripped = line.strip()
            if re.match(r'^provisioner\s+"(local-exec|remote-exec)"', stripped):
                add("provisioner_command", number, "a command-running provisioner is not allowed")
            elif re.match(r"^provisioner\b", stripped):
                add("provisioner_command", number, "provisioners are not allowed")
            if re.match(r'^data\s+"external"', stripped):
                add("external_data_source", number, "the external data source runs a program")
            if re.match(r'^data\s+"http"', stripped):
                add("network_fetch", number, "the http data source fetches from the network")
            m = re.match(r'^(?:resource|data)\s+"([a-z0-9]+)_[A-Za-z0-9_]*"', stripped)
            if m:
                used.setdefault(m.group(1), number)
            if re.match(r"^required_providers\s*\{", stripped):
                in_providers = True
                depth = 0
            if in_providers:
                before = depth
                depth += stripped.count("{") - stripped.count("}")
                entry = re.match(r"^([A-Za-z0-9_-]+)\s*=\s*\{(.*)$", stripped)
                if entry and before >= 1:
                    declared[entry.group(1)] = number
                if depth <= 0:
                    in_providers = False
        findings += self._providers(path, lines, declared, used)
        findings += self._modules(path, lines)
        return findings

    def _providers(
        self, path: str, lines: list[str], declared: dict[str, int], used: dict[str, int]
    ) -> list[RuleFinding]:
        findings: list[RuleFinding] = []
        text = "\n".join(lines)
        for local, number in sorted(declared.items(), key=lambda kv: kv[1]):
            block = self._block_after(lines, number)
            src = re.search(r'source\s*=\s*"([^"]+)"', block)
            ver = re.search(r'version\s*=\s*"([^"]+)"', block)
            source = src.group(1) if src else ""
            if source.count("/") == 1:
                source = source.lower()
            if source not in self.allowed_providers:
                findings.append(
                    RuleFinding(
                        "provider_not_allowed",
                        f"provider {local!r} is not on the allow-list (line {number})",
                        path,
                    )
                )
            if ver is None or not _EXACT_VERSION.match(ver.group(1)):
                findings.append(
                    RuleFinding(
                        "provider_version_unpinned",
                        f"provider {local!r} needs an exact version pin (line {number})",
                        path,
                    )
                )
        for local, number in sorted(used.items(), key=lambda kv: kv[1]):
            if local not in declared and re.search(r"required_providers", text):
                findings.append(
                    RuleFinding(
                        "provider_undeclared",
                        f"provider {local!r} is used but not declared (line {number})",
                        path,
                    )
                )
            elif local not in declared:
                findings.append(
                    RuleFinding(
                        "provider_undeclared",
                        f"provider {local!r} is used without a required_providers block "
                        f"(line {number})",
                        path,
                    )
                )
        return findings

    @staticmethod
    def _block_after(lines: list[str], number: int) -> str:
        """The text of the brace block that starts on 1-based line ``number``."""
        depth = 0
        out: list[str] = []
        for line in lines[number - 1 :]:
            out.append(line)
            depth += line.count("{") - line.count("}")
            if depth <= 0:
                break
        return "\n".join(out)

    def _modules(self, path: str, lines: list[str]) -> list[RuleFinding]:
        findings: list[RuleFinding] = []
        for number, line in enumerate(lines, start=1):
            if re.match(r'^\s*module\s+"', line):
                block = self._block_after(lines, number)
                src = re.search(r'source\s*=\s*"([^"]*)"', block)
                if src is None or not (
                    src.group(1).startswith("./") or src.group(1).startswith("../")
                ):
                    findings.append(
                        RuleFinding(
                            "module_source_not_local",
                            f"a module must come from a relative path inside the package "
                            f"(line {number})",
                            path,
                        )
                    )
        return findings

    # ------------------------------------------------------------------- ansible

    def _ansible(self, path: str, text: str) -> list[RuleFinding]:
        findings: list[RuleFinding] = []

        def add(code: str, line: int, message: str) -> None:
            findings.append(RuleFinding(code, f"{message} (line {line})", path))

        name = path.rsplit("/", 1)[-1]
        for number, raw in enumerate(text.splitlines(), start=1):
            m = _KEY_LINE.match(raw)
            if not m:
                continue
            key, rest = m.group(1), m.group(2).strip().strip("'\"").lower()
            short = key.rsplit(".", 1)[-1]
            if short in _COMMAND_MODULES and (key == short or _FQCN.match(key)):
                add("command_module", number, f"the {short} module runs arbitrary commands")
            if key == "connection" and rest == "local":
                add("local_execution", number, "connection: local runs on the worker host")
            if key == "delegate_to" and rest in {"localhost", "127.0.0.1", "::1"}:
                add("local_execution", number, "delegating to localhost runs on the worker host")
            fq = _FQCN.match(key)
            if fq and fq.group(1) not in self.allowed_collections and short not in _COMMAND_MODULES:
                add(
                    "collection_not_allowed",
                    number,
                    f"collection {fq.group(1)!r} is not on the allow-list",
                )
        if name.startswith("requirements") and name.endswith(_YAML_SUFFIXES):
            findings += self._requirements(path, text)
        return findings

    def _requirements(self, path: str, text: str) -> list[RuleFinding]:
        findings: list[RuleFinding] = []
        lines = text.splitlines()
        for number, raw in enumerate(lines, start=1):
            m = re.match(r"^\s*-\s+name:\s*['\"]?([A-Za-z0-9_.]+)['\"]?\s*$", raw)
            if not m:
                continue
            entry = [raw]
            for follow in lines[number:]:
                if re.match(r"^\s*-\s", follow) or not follow.strip():
                    break
                entry.append(follow)
            ver = re.search(r"version:\s*['\"]?([^'\"\s]+)['\"]?", "\n".join(entry))
            if ver is None or not _EXACT_VERSION.match(ver.group(1)):
                findings.append(
                    RuleFinding(
                        "collection_version_unpinned",
                        f"collection {m.group(1)!r} needs an exact version (line {number})",
                        path,
                    )
                )
            parts = m.group(1).split(".")
            if len(parts) >= 2 and ".".join(parts[:2]) not in self.allowed_collections:
                findings.append(
                    RuleFinding(
                        "collection_not_allowed",
                        f"collection {'.'.join(parts[:2])!r} is not on the allow-list "
                        f"(line {number})",
                        path,
                    )
                )
        return findings

    # ------------------------------------------------------------------- compose

    def _compose(self, path: str, text: str) -> list[RuleFinding]:
        if not re.search(r"^services\s*:", text, re.MULTILINE):
            return []
        findings: list[RuleFinding] = []
        lines = text.splitlines()

        def add(code: str, number: int, message: str) -> None:
            findings.append(RuleFinding(code, f"{message} (line {number})", path))

        in_volumes = False
        volumes_indent = -1
        for number, raw in enumerate(lines, start=1):
            code = raw.split("#", 1)[0].rstrip()
            if not code.strip():
                continue
            indent = len(code) - len(code.lstrip())
            body = code.strip()
            if "unconfined" in body.lower():
                add("privileged_container", number, "unconfined profiles are not allowed")
            key = re.match(r"^(?:-\s+)?([A-Za-z_]+)\s*:\s*(.*)$", body)
            if key:
                k, v = key.group(1), key.group(2).strip().strip("'\"")
                if k == "privileged" and v.lower() in {"true", "yes", "1", "on"}:
                    add("privileged_container", number, "privileged containers are not allowed")
                if k in {
                    "network_mode",
                    "pid",
                    "ipc",
                    "userns_mode",
                    "uts",
                } and v.lower().startswith("host"):
                    add("privileged_container", number, f"{k}: host is not allowed")
                if k == "devices":
                    add("privileged_container", number, "host devices are not allowed")
                if k == "cap_add" and re.search(r"SYS_ADMIN|\bALL\b", v):
                    add("privileged_container", number, "this capability is not allowed")
                if k == "type" and v == "bind":
                    add("host_mount", number, "bind mounts of host paths are not allowed")
                if k == "image":
                    self._image(v, number, add)
                if k == "volumes":
                    in_volumes = True
                    volumes_indent = indent
                    continue
            if in_volumes:
                if indent <= volumes_indent and not body.startswith("-"):
                    in_volumes = False
                elif body.startswith("-"):
                    item = body[1:].strip().strip("'\"")
                    if item and re.match(r"^(/|\.|~|\$\{|\$[A-Za-z])", item):
                        add("host_mount", number, "a host path volume is not allowed")
            if re.match(r"^-\s+(/|\.\.?/|~)[^:]*:", body) and not in_volumes:
                add("host_mount", number, "a host path volume is not allowed")
        return findings

    @staticmethod
    def _image(value: str, number: int, add) -> None:  # type: ignore[no-untyped-def]
        if not value or value.startswith("$"):
            add("image_unpinned", number, "the image must be a literal, pinned reference")
            return
        if "@sha256:" in value:
            return
        last = value.rsplit("/", 1)[-1]
        if ":" not in last or last.endswith(":latest"):
            add("image_unpinned", number, "the image needs a tag other than latest, or a digest")
