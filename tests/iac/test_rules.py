"""AC6: the rule set rejects deny-listed constructs and non-allow-listed providers, naming the
file and the line, and plugs into the T43 registry as a ``PackageRule``."""

from __future__ import annotations

import pytest

from cyberrange.catalog import DefinitionPackage, PackageRejectedError, PackageRule
from cyberrange.iac import EngineRules
from cyberrange.iac.testing import AUTHOR, MARKER, make_env, manifest_data

RULES = EngineRules()

TF_OK = """\
terraform {
  required_providers {
    vsphere = {
      source  = "hashicorp/vsphere"
      version = "= 2.9.1"
    }
  }
}

resource "vsphere_virtual_machine" "vm" {
  name = var.hostname
}
"""


def package(engine: str, files: dict[str, str], entry: str) -> DefinitionPackage:
    data = manifest_data(engine={"name": engine, "entry_point": entry, "outputs": []})
    return DefinitionPackage.create(data, {path: text.encode() for path, text in files.items()})


def findings(engine: str, files: dict[str, str], entry: str) -> list[tuple[str, str | None, str]]:
    pkg = package(engine, files, entry)
    return [(f.code, f.path, f.message) for f in RULES.check(pkg)]


def test_rule_is_a_package_rule() -> None:
    assert isinstance(RULES, PackageRule)


def test_clean_opentofu_package_passes() -> None:
    assert findings("opentofu", {"iac/main.tf": TF_OK}, "iac/main.tf") == []


@pytest.mark.parametrize(
    ("snippet", "code", "line"),
    [
        (
            'resource "vsphere_virtual_machine" "vm" {\n  provisioner "local-exec" {\n  }\n}\n',
            "provisioner_command",
            2,
        ),
        (
            'resource "vsphere_virtual_machine" "vm" {\n  provisioner "remote-exec" {\n  }\n}\n',
            "provisioner_command",
            2,
        ),
        ('data "external" "x" {\n  program = ["a"]\n}\n', "external_data_source", 1),
        ('data "http" "x" {\n  url = "https://example.invalid"\n}\n', "network_fetch", 1),
        (
            'module "m" {\n  source = "git::https://example.invalid/m.git"\n}\n',
            "module_source_not_local",
            1,
        ),
    ],
)
def test_opentofu_deny_list_names_file_and_line(snippet: str, code: str, line: int) -> None:
    found = findings("opentofu", {"iac/main.tf": TF_OK + snippet}, "iac/main.tf")
    base = len(TF_OK.splitlines())
    hits = [f for f in found if f[0] == code]
    assert hits, found
    assert hits[0][1] == "iac/main.tf"
    assert f"line {base + line}" in hits[0][2]


def test_a_commented_out_provisioner_is_not_a_finding() -> None:
    text = TF_OK + '# provisioner "local-exec" {}\n// provisioner "local-exec" {}\n'
    assert findings("opentofu", {"iac/main.tf": text}, "iac/main.tf") == []


def test_provider_not_on_the_allow_list() -> None:
    text = TF_OK.replace("hashicorp/vsphere", "evil/backdoor")
    found = findings("opentofu", {"iac/main.tf": text}, "iac/main.tf")
    assert (
        "provider_not_allowed",
        "iac/main.tf",
        "provider 'vsphere' is not on the allow-list (line 3)",
    ) in found


@pytest.mark.parametrize("version", ['">= 2.0"', '"~> 2.9"', '"2"'])
def test_provider_versions_must_be_exact(version: str) -> None:
    text = TF_OK.replace('"= 2.9.1"', version)
    codes = [f[0] for f in findings("opentofu", {"iac/main.tf": text}, "iac/main.tf")]
    assert "provider_version_unpinned" in codes


def test_provider_used_but_not_declared() -> None:
    text = TF_OK + 'resource "aws_instance" "x" {\n}\n'
    found = findings("opentofu", {"iac/main.tf": text}, "iac/main.tf")
    assert [f[0] for f in found] == ["provider_undeclared"]
    assert found[0][1] == "iac/main.tf"
    assert f"line {len(TF_OK.splitlines()) + 1}" in found[0][2]


def test_single_line_provider_declaration_is_recognised() -> None:
    text = (
        'terraform {\n  required_providers {\n    random = { source = "hashicorp/random", '
        'version = "3.6.0" }\n  }\n}\nresource "random_pet" "p" {\n}\n'
    )
    assert findings("opentofu", {"iac/main.tf": text}, "iac/main.tf") == []


ANSIBLE_OK = """\
- hosts: all
  tasks:
    - name: set a fact
      ansible.builtin.set_fact:
        x: 1
    - name: vmware thing
      community.vmware.vmware_guest_info:
        hostname: h
"""


def test_clean_ansible_package_passes() -> None:
    assert findings("ansible", {"iac/site.yaml": ANSIBLE_OK}, "iac/site.yaml") == []


@pytest.mark.parametrize(
    ("task", "code"),
    [
        ("shell: id", "command_module"),
        ("ansible.builtin.command: id", "command_module"),
        ("raw: id", "command_module"),
        ("script: x.sh", "command_module"),
        ("ansible.builtin.expect: {}", "command_module"),
        ("community.general.nmcli: {}", "collection_not_allowed"),
    ],
)
def test_ansible_deny_list(task: str, code: str) -> None:
    text = ANSIBLE_OK + f"    - name: bad\n      {task}\n"
    found = findings("ansible", {"iac/site.yaml": text}, "iac/site.yaml")
    hits = [f for f in found if f[0] == code]
    assert hits and hits[0][1] == "iac/site.yaml"
    assert f"line {len(ANSIBLE_OK.splitlines()) + 2}" in hits[0][2]


@pytest.mark.parametrize("line", ["connection: local", "delegate_to: localhost"])
def test_ansible_local_execution_is_rejected(line: str) -> None:
    text = ANSIBLE_OK + f"  {line}\n"
    assert "local_execution" in [
        f[0] for f in findings("ansible", {"iac/site.yaml": text}, "iac/site.yaml")
    ]


def test_ansible_requirements_must_pin_exact_versions() -> None:
    req = "collections:\n  - name: community.vmware\n    version: '>=3.0.0'\n"
    found = findings(
        "ansible", {"iac/site.yaml": ANSIBLE_OK, "iac/requirements.yml": req}, "iac/site.yaml"
    )
    assert "collection_version_unpinned" in [f[0] for f in found]
    ok = "collections:\n  - name: community.vmware\n    version: 4.5.0\n"
    assert (
        findings(
            "ansible", {"iac/site.yaml": ANSIBLE_OK, "iac/requirements.yml": ok}, "iac/site.yaml"
        )
        == []
    )


COMPOSE_OK = """\
services:
  web:
    image: nginx:1.27
    ports:
      - "8080:80"
"""


def test_clean_compose_package_passes() -> None:
    assert findings("compose", {"iac/compose.yaml": COMPOSE_OK}, "iac/compose.yaml") == []


@pytest.mark.parametrize(
    ("extra", "code"),
    [
        ("    privileged: true\n", "privileged_container"),
        ("    network_mode: host\n", "privileged_container"),
        ("    pid: host\n", "privileged_container"),
        ("    devices:\n      - /dev/mem\n", "privileged_container"),
        ("    cap_add: [SYS_ADMIN]\n", "privileged_container"),
        ("    security_opt:\n      - seccomp:unconfined\n", "privileged_container"),
        ("    volumes:\n      - /etc:/host-etc\n", "host_mount"),
        ("    volumes:\n      - ./data:/data\n", "host_mount"),
        (
            "    volumes:\n      - type: bind\n        source: /x\n        target: /y\n",
            "host_mount",
        ),
    ],
)
def test_compose_deny_list(extra: str, code: str) -> None:
    found = findings("compose", {"iac/compose.yaml": COMPOSE_OK + extra}, "iac/compose.yaml")
    hits = [f for f in found if f[0] == code]
    assert hits and hits[0][1] == "iac/compose.yaml" and "line " in hits[0][2]


@pytest.mark.parametrize("image", ["nginx", "nginx:latest", "${IMAGE}"])
def test_compose_images_must_be_pinned(image: str) -> None:
    text = COMPOSE_OK.replace("nginx:1.27", image)
    codes = [f[0] for f in findings("compose", {"iac/compose.yaml": text}, "iac/compose.yaml")]
    assert "image_unpinned" in codes


def test_a_named_volume_is_not_a_host_mount() -> None:
    text = COMPOSE_OK + "    volumes:\n      - data:/data\nvolumes:\n  data: {}\n"
    assert findings("compose", {"iac/compose.yaml": text}, "iac/compose.yaml") == []


def test_unknown_engine_is_a_finding() -> None:
    found = findings("pulumi", {"iac/main.tf": "x = 1\n"}, "iac/main.tf")
    assert [f[0] for f in found] == ["engine_unknown"]


def test_allow_lists_are_configurable() -> None:
    rules = EngineRules(allowed_providers={"evil/backdoor"})
    text = TF_OK.replace("hashicorp/vsphere", "evil/backdoor")
    pkg = package("opentofu", {"iac/main.tf": text}, "iac/main.tf")
    assert list(rules.check(pkg)) == []


def test_registry_rejects_with_the_rule_findings_and_accepts_clean_packages(tmp_path) -> None:
    env = make_env()
    from cyberrange.catalog import DefinitionRegistry

    registry = DefinitionRegistry(
        store=env.store,
        clock=env.clock,
        ids=env.ids,
        audit=env.audit,
        permissions=env.registry._permissions,
        rules=(RULES,),
    )
    bad = TF_OK + 'resource "vsphere_virtual_machine" "x" {\n  provisioner "local-exec" {}\n}\n'
    data = manifest_data(engine={"name": "opentofu", "entry_point": "iac/main.tf"}, id="bad")
    with pytest.raises(PackageRejectedError) as exc:
        registry.register(AUTHOR, data, {"iac/main.tf": bad.encode()})
    assert exc.value.code == "package_rule_failed"
    finding = exc.value.details["findings"][0]
    assert finding["rule"] == "iac-engine-rules" and finding["path"] == "iac/main.tf"
    assert finding["code"] == "provisioner_command"
    assert f"line {len(TF_OK.splitlines()) + 2}" in finding["message"]
    good = manifest_data(engine={"name": "opentofu", "entry_point": "iac/main.tf"}, id="good")
    assert registry.register(AUTHOR, good, {"iac/main.tf": TF_OK.encode()}).definition_id == "good"


def test_findings_never_quote_file_content() -> None:
    block = (
        'resource "vsphere_virtual_machine" "x" {\n'
        '  provisioner "local-exec" {\n'
        f'    marker = "{MARKER}"\n'
        "  }\n}\n"
    )
    found = findings("opentofu", {"iac/main.tf": TF_OK + block}, "iac/main.tf")
    assert found and all(MARKER not in message for _c, _p, message in found)
