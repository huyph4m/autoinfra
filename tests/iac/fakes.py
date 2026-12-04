"""A test-only fake engine binary (OpenTofu, ansible-playbook and docker in one script).

It lives under ``tmp_path``, behaves like just enough of each CLI for the live engines'
plumbing, records every call (argv, environment, working directory) next to itself and is
steered by ``control.json``. It never touches the network or any real tool.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

SCRIPT = r"""#!{python}
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
control = json.load(open(os.path.join(here, "control.json")))
argv = sys.argv[1:]
kind = control["kind"]
with open(os.path.join(here, "calls.jsonl"), "a") as log:
    log.write(json.dumps({{
        "argv": sys.argv, "env": dict(os.environ), "cwd": os.getcwd(),
        "state_present": os.path.exists("terraform.tfstate"),
    }}) + "\n")
mode = control.get("mode", {{}})
secret = os.environ.get("VSPHERE_PASSWORD") or os.environ.get("CR_IAC_CREDENTIAL") or ""

def hang():
    child = subprocess.Popen(["sleep", "60"])
    open(os.path.join(here, "pids.txt"), "w").write(f"{{os.getpid()}} {{child.pid}}")
    time.sleep(60)

def tofu_state(resources):
    doc = {{"version": 4, "serial": 1, "resources": resources, "note": secret}}
    json.dump(doc, open("terraform.tfstate", "w"))

VM = [{{"mode": "managed", "type": "vsphere_virtual_machine", "name": "vm",
        "instances": [{{"attributes": {{"id": "vm-123"}}}}]}}]

if kind == "opentofu":
    cmd = argv[0]
    if cmd == "version":
        print(json.dumps({{"terraform_version": control.get("version", "1.8.5")}}))
    elif cmd == "init":
        print("Initializing the backend...")
    elif cmd == "plan":
        open("cr.tfplan", "w").write("plan")
        print("Plan: 1 to add; using password " + secret)
    elif cmd == "show":
        print(json.dumps({{"resource_changes": [{{"address": "vsphere_virtual_machine.vm",
              "type": "vsphere_virtual_machine", "change": {{"actions": ["create"]}}}}]}}))
    elif cmd == "apply":
        tofu_state(VM)
        print("Apply complete; token " + secret)
        m = mode.get("apply", "ok")
        if m == "hang":
            hang()
        if m == "fail":
            print("Error: provider rejected " + secret, file=sys.stderr)
            sys.exit(1)
    elif cmd == "output":
        print(json.dumps({{
            "management_address": {{"value": "10.0.0.5"}},
            "console_reference": {{"value": "vsphere://vm-123"}},
            "credential_reference": {{"value": "secret://tenants/tenanta/nodes/abc"}},
        }}))
    elif cmd == "destroy":
        m = mode.get("destroy", "ok")
        if m == "fail":
            sys.exit(1)
        tofu_state([])
        print("Destroy complete")
elif kind == "ansible":
    if argv == ["--version"]:
        print("ansible-playbook [core %s]" % control.get("version", "2.17.3"))
    else:
        extra = [a for a in argv if a.startswith("@")][0][1:]
        workdir = os.path.dirname(extra)
        print("PLAY [all] with password " + secret)
        playbook = argv[-1]
        if playbook.endswith(".destroy.yaml"):
            print("destroyed")
        else:
            json.dump({{"management_address": "10.0.0.5", "console_reference": "ssh://x",
                       "credential_reference": "secret://tenants/tenanta/nodes/abc"}},
                      open(os.path.join(workdir, "cr-outputs.json"), "w"))
            if mode.get("apply") == "fail":
                sys.exit(2)
elif kind == "compose":
    if argv[:2] == ["compose", "version"]:
        print(control.get("version", "v2.29.1"))
    else:
        project = argv[argv.index("-p") + 1]
        store = os.path.join(here, "compose-" + project + ".json")
        action = argv[argv.index(project) + 1]
        if action == "up":
            row = {{"ID": "c0ffee" + project[-4:], "Service": "web", "Name": project + "-web-1"}}
            json.dump(row, open(store, "w"))
        elif action == "down":
            if os.path.exists(store):
                os.remove(store)
        elif action == "ps":
            if os.path.exists(store):
                print(open(store).read())
"""


def install(directory: Path, kind: str, *, name: str | None = None, **control: object) -> Path:
    """Write the fake as ``<directory>/<name>`` and its control file; return its path."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (
        name or {"opentofu": "tofu", "ansible": "ansible-playbook", "compose": "docker"}[kind]
    )
    path.write_text(SCRIPT.format(python=sys.executable), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    path.chmod(0o755)
    set_control(path, kind, **control)
    return path


def set_control(path: Path, kind: str, **control: object) -> None:
    (path.parent / "control.json").write_text(
        json.dumps({"kind": kind, **control}), encoding="utf-8"
    )


def calls(path: Path) -> list[dict]:
    log = path.parent / "calls.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]
